/**
 * Chat WebSocket client. The JWT is sent as the FIRST frame (`{"token": ...}`), never in the URL, so no proxy or
 * server log can record it; it lives only in memory and is never logged or stored.
 *
 * The chat is "open" only after the server's `ready` event (its auth verdict): `onopen` fires even for connections
 * the server is about to refuse, so Send stays disabled until then. `reauth(token)` sends a newer token on the open
 * socket (the server answers with a new `ready`) and is used for every later reconnect.
 * The server accepts, then closes with a code:
 * - 4401 (bad or expired token) and 4403 (token for another session / session owned by another customer) are final:
 *   a clear message, no reconnect; the user starts a new session.
 * - Anything else unexpected (1006, 1011 ...) reconnects with exponential backoff and jitter, up to `maxAttempts`.
 *   The backoff resets only after a connection stayed open for `stableAfterMs`, not on open or on a message: a server
 *   that sends `error` then closes 1011 would otherwise be hammered.
 */
import { parseEvent, type ChatEvent } from "./events";

export type SocketStatus = "idle" | "connecting" | "open" | "reconnecting" | "failed" | "closed";

export interface SocketLike {
  readyState: number;
  onopen: (() => void) | null;
  onmessage: ((e: { data: unknown }) => void) | null;
  onclose: ((e: { code: number; reason: string }) => void) | null;
  onerror: (() => void) | null;
  send(data: string): void;
  close(code?: number): void;
}

export type ChatSocketOptions = {
  url: string;
  token: string;
  onEvent: (event: ChatEvent) => void;
  onReady?: (expiresAt: number) => void;
  onStatus: (status: SocketStatus, message?: string) => void;
  onConnectionLost?: () => void;
  createSocket?: (url: string) => SocketLike;
  baseDelayMs?: number;
  maxDelayMs?: number;
  maxAttempts?: number;
  stableAfterMs?: number;
  random?: () => number;
};

const OPEN = 1;
export const CLOSE_UNAUTHORIZED = 4401;
export const CLOSE_FORBIDDEN = 4403;

export const CLOSE_MESSAGES: Record<number, string> = {
  [CLOSE_UNAUTHORIZED]: "Your session token is invalid or expired. Start a new session.",
  [CLOSE_FORBIDDEN]: "This token is not valid for this session (it belongs to another customer). Start a new session.",
};
const GAVE_UP = "Connection lost. The server did not come back; start a new session to try again.";

export function chatUrl(location: { protocol: string; host: string }, sessionId: string): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/ws/v1/chat/${encodeURIComponent(sessionId)}`;
}

/** The server's auth verdict: `{"type": "ready", "payload": {"expires_at": <unix seconds>}}`, or null. */
function readyAt(raw: unknown): number | null {
  if (typeof raw !== "string") return null;
  try {
    const data: unknown = JSON.parse(raw);
    if (typeof data !== "object" || data === null || (data as { type?: unknown }).type !== "ready") return null;
    const at = ((data as { payload?: { expires_at?: unknown } }).payload ?? {}).expires_at;
    return typeof at === "number" && Number.isFinite(at) ? at : null;
  } catch {
    return null;
  }
}

const browserSocket = (url: string): SocketLike => new WebSocket(url) as unknown as SocketLike;

export class ChatSocket {
  private socket: SocketLike | null = null;
  private attempts = 0;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private stableTimer: ReturnType<typeof setTimeout> | null = null;
  private stopped = false;
  private ready = false;
  private token: string;
  private readonly opts: Required<Omit<ChatSocketOptions, "onConnectionLost" | "onReady">> &
    Pick<ChatSocketOptions, "onConnectionLost" | "onReady">;

  constructor(options: ChatSocketOptions) {
    // `??` rather than spread defaults: an option passed as `undefined` must not erase its default.
    this.opts = {
      ...options,
      createSocket: options.createSocket ?? browserSocket,
      baseDelayMs: options.baseDelayMs ?? 500,
      maxDelayMs: options.maxDelayMs ?? 15_000,
      maxAttempts: options.maxAttempts ?? 6,
      stableAfterMs: options.stableAfterMs ?? 5_000,
      random: options.random ?? Math.random,
    };
    this.token = options.token;
  }

  connect(): void {
    this.stopped = false;
    this.open("connecting");
  }

  send(text: string): boolean {
    if (!this.ready || !this.socket || this.socket.readyState !== OPEN) return false;
    this.socket.send(JSON.stringify({ text }));
    return true;
  }

  /** A newer token for the same session: sent now if the chat is open, and used for every later reconnect. */
  reauth(token: string): void {
    this.token = token;
    if (this.ready && this.socket && this.socket.readyState === OPEN) this.socket.send(JSON.stringify({ token }));
  }

  close(): void {
    this.stopped = true;
    this.ready = false;
    this.clearTimers();
    if (this.socket) {
      this.detach(this.socket);
      this.socket.close(1000);
      this.socket = null;
    }
    this.opts.onStatus("closed");
  }

  private open(status: "connecting" | "reconnecting"): void {
    this.opts.onStatus(status);
    const socket = this.opts.createSocket(this.opts.url);
    this.socket = socket;
    socket.onopen = () => socket.send(JSON.stringify({ token: this.token }));
    socket.onmessage = (e) => {
      const expiresAt = readyAt(e.data);
      if (expiresAt !== null) return this.onReady(expiresAt);
      const event = typeof e.data === "string" ? parseEvent(e.data) : null;
      if (event) this.opts.onEvent(event);
    };
    socket.onclose = (e) => this.onClose(e.code);
    socket.onerror = () => undefined; // a close event always follows; handled there
  }

  private onReady(expiresAt: number): void {
    if (!this.ready) {
      this.ready = true;
      this.opts.onStatus("open");
      this.stableTimer = setTimeout(() => (this.attempts = 0), this.opts.stableAfterMs);
    }
    this.opts.onReady?.(expiresAt);
  }

  private onClose(code: number): void {
    this.ready = false;
    this.clearTimers();
    if (this.socket) this.detach(this.socket);
    this.socket = null;
    if (this.stopped) return;
    this.opts.onConnectionLost?.();
    const final = CLOSE_MESSAGES[code];
    if (final) return this.fail(final);
    if (this.attempts >= this.opts.maxAttempts) return this.fail(GAVE_UP);
    const delay = Math.min(this.opts.maxDelayMs, this.opts.baseDelayMs * 2 ** this.attempts);
    this.attempts += 1;
    this.opts.onStatus("reconnecting");
    this.retryTimer = setTimeout(() => this.open("reconnecting"), Math.round(delay * (0.5 + this.opts.random())));
  }

  private fail(message: string): void {
    this.stopped = true;
    this.opts.onStatus("failed", message);
  }

  private detach(socket: SocketLike): void {
    socket.onopen = socket.onmessage = socket.onerror = null;
    socket.onclose = null;
  }

  private clearTimers(): void {
    if (this.retryTimer) clearTimeout(this.retryTimer);
    if (this.stableTimer) clearTimeout(this.stableTimer);
    this.retryTimer = this.stableTimer = null;
  }
}
