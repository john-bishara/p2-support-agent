/**
 * Chat WebSocket client. The JWT goes ONLY into the query string the server requires (browsers cannot set headers on
 * a WebSocket); it is never logged, stored or put anywhere else.
 *
 * The server accepts, then closes with a code, so `onopen` fires even for refused connections:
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
  onEvent: (event: ChatEvent) => void;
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

export function chatUrl(location: { protocol: string; host: string }, sessionId: string, jwt: string): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/ws/v1/chat/${encodeURIComponent(sessionId)}?token=${encodeURIComponent(jwt)}`;
}

const browserSocket = (url: string): SocketLike => new WebSocket(url) as unknown as SocketLike;

export class ChatSocket {
  private socket: SocketLike | null = null;
  private attempts = 0;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private stableTimer: ReturnType<typeof setTimeout> | null = null;
  private stopped = false;
  private readonly opts: Required<Omit<ChatSocketOptions, "onConnectionLost">> & Pick<ChatSocketOptions, "onConnectionLost">;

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
  }

  connect(): void {
    this.stopped = false;
    this.open("connecting");
  }

  send(text: string): boolean {
    if (!this.socket || this.socket.readyState !== OPEN) return false;
    this.socket.send(JSON.stringify({ text }));
    return true;
  }

  close(): void {
    this.stopped = true;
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
    socket.onopen = () => {
      this.opts.onStatus("open");
      this.stableTimer = setTimeout(() => (this.attempts = 0), this.opts.stableAfterMs);
    };
    socket.onmessage = (e) => {
      const event = typeof e.data === "string" ? parseEvent(e.data) : null;
      if (event) this.opts.onEvent(event);
    };
    socket.onclose = (e) => this.onClose(e.code);
    socket.onerror = () => undefined; // a close event always follows; handled there
  }

  private onClose(code: number): void {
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
