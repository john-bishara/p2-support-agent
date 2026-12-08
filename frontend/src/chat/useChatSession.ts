import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import type { Api } from "../lib/api";
import { initialState, reduce } from "../lib/reducer";
import { ChatSocket, chatUrl, type SocketLike, type SocketStatus } from "../lib/wsClient";

export type SessionDeps = {
  api: Api;
  createSocket?: (url: string) => SocketLike;
  location: { protocol: string; host: string };
};

/** Demo login -> WebSocket -> reducer. The JWT lives only in this closure and the socket URL. */
export function useChatSession({ api, createSocket, location }: SessionDeps) {
  const [chat, dispatch] = useReducer(reduce, initialState);
  const [status, setStatus] = useState<SocketStatus>("idle");
  const [statusMessage, setStatusMessage] = useState<string | undefined>();
  const socket = useRef<ChatSocket | null>(null);
  const generation = useRef(0); // bumped by every start/stop; a login that finishes late opens nothing

  const stop = useCallback(() => {
    generation.current += 1;
    socket.current?.close();
    socket.current = null;
  }, []);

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
          url: chatUrl(location, session.session_id, session.jwt),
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
      } catch (err) {
        if (mine !== generation.current) return;
        setStatus("failed");
        setStatusMessage(err instanceof Error ? err.message : "Could not start a session.");
      }
    },
    [api, createSocket, location, stop],
  );

  const send = useCallback((text: string) => {
    if (socket.current?.send(text)) dispatch({ kind: "user_sent", text });
  }, []);

  useEffect(() => stop, [stop]);

  return { chat, status, statusMessage, start, send, stop };
}
