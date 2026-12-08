import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import type { Api } from "../lib/api";
import { initialState, reduce } from "../lib/reducer";
import { ChatSocket, chatUrl, type SocketLike, type SocketStatus } from "../lib/wsClient";

export type SessionDeps = {
  api: Api;
  createSocket?: (url: string) => SocketLike;
  location: { protocol: string; host: string };
};

/** Refresh when 80 % of the token's life has passed (never sooner than MIN_REFRESH_MS). */
export const REFRESH_AT = 0.8;
export const MIN_REFRESH_MS = 5_000;

/**
 * Demo login -> WebSocket -> reducer. The JWT lives only in memory (this hook and the socket), never in a URL or storage.
 * Before it expires the hook asks the server for a newer one ONCE per token and hands it to the open socket; if that
 * refresh fails, nothing retries: the server closes at expiry with 4401 and the chat shows "start a new session".
 */
export function useChatSession({ api, createSocket, location }: SessionDeps) {
  const [chat, dispatch] = useReducer(reduce, initialState);
  const [status, setStatus] = useState<SocketStatus>("idle");
  const [statusMessage, setStatusMessage] = useState<string | undefined>();
  const socket = useRef<ChatSocket | null>(null);
  const generation = useRef(0); // bumped by every start/stop; a login that finishes late opens nothing
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearRefresh = () => {
    if (refreshTimer.current) clearTimeout(refreshTimer.current);
    refreshTimer.current = null;
  };

  const stop = useCallback(() => {
    generation.current += 1;
    clearRefresh();
    socket.current?.close();
    socket.current = null;
  }, []);

  const scheduleRefresh = useCallback(
    (jwt: string, expiresInS: number, mine: number) => {
      const arm = (token: string, seconds: number) => {
        clearRefresh();
        const delay = Math.max(MIN_REFRESH_MS, seconds * 1000 * REFRESH_AT);
        refreshTimer.current = setTimeout(() => {
          void api.refresh(token).then(
            (next) => {
              if (mine !== generation.current) return;
              socket.current?.reauth(next.jwt);
              arm(next.jwt, next.expires_in);
            },
            () => undefined, // one attempt per token, no loop: the server's 4401 at expiry ends the chat with a message
          );
        }, delay);
      };
      arm(jwt, expiresInS);
    },
    [api],
  );

  const start = useCallback(
    async (customerId: string) => {
      stop();
      const mine = generation.current;
      dispatch({ kind: "reset" });
      setStatus("connecting");
      setStatusMessage(undefined);
      try {
        const session = await api.login(customerId);
        if (mine !== generation.current) return; // a newer start() or stop() took over
        const next = new ChatSocket({
          url: chatUrl(location, session.session_id),
          token: session.jwt,
          createSocket,
          onEvent: (event) => dispatch({ kind: "event", event }),
          onStatus: (s, message) => {
            setStatus(s);
            setStatusMessage(message);
          },
          onConnectionLost: () => dispatch({ kind: "connection_lost" }),
        });
        socket.current = next;
        next.connect();
        scheduleRefresh(session.jwt, session.expires_in, mine);
      } catch (err) {
        if (mine !== generation.current) return;
        setStatus("failed");
        setStatusMessage(err instanceof Error ? err.message : "Could not start a session.");
      }
    },
    [api, createSocket, location, stop, scheduleRefresh],
  );

  const send = useCallback((text: string) => {
    if (socket.current?.send(text)) dispatch({ kind: "user_sent", text });
  }, []);

  useEffect(() => stop, [stop]);

  return { chat, status, statusMessage, start, send, stop };
}
