/**
 * HTTP calls to the v2 api (same origin; nginx or the Vite dev server proxies /api).
 * Every call has a timeout. GETs retry network errors and 5xx with exponential backoff; POSTs never retry
 * (a simulated WhatsApp message runs a whole agent turn, so a retry could answer twice).
 */

export type DemoCustomer = { customer_id: string; tier: string; order_ids: string[] };
export type DemoSession = { session_id: string; jwt: string; expires_in: number };
export type SimulatedReply = { simulated: true; event_id: number; status: string; reply: string | null };

export const DEMO_OFF_MESSAGE =
  "Demo login is off on the server. Set P2V2_DEMO_LOGIN=1 in .env (a copy of .env.example sets 0) and restart the api.";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null,
    options?: ErrorOptions,
  ) {
    super(message, options);
    this.name = "ApiError";
  }
}

type Deps = {
  fetchImpl?: typeof fetch;
  sleep?: (ms: number) => Promise<void>;
  getRetries?: number;
};

const GET_TIMEOUT_MS = 8_000;
const LOGIN_TIMEOUT_MS = 10_000;
const SIMULATE_TIMEOUT_MS = 90_000; // a whole turn; the server's own turn deadline is 60 s
const BACKOFF_MS = 300;

/** `notFoundMeansDemoOff`: only the customer list's 404 means P2V2_DEMO_LOGIN is off (login and simulate also 404
 * for an unknown customer). */
type Request = { method: "GET" | "POST"; body?: unknown; timeoutMs: number; notFoundMeansDemoOff?: boolean; bearer?: string };

const MAX_DETAIL = 200;

function parseJson(path: string, text: string): unknown {
  try {
    return JSON.parse(text);
  } catch (err) {
    throw new ApiError(`${path} answered with a body that is not JSON.`, null, { cause: err });
  }
}

/** FastAPI errors carry `{"detail": "..."}`; show it (as text, shortened) so the reason is visible. */
function httpError(path: string, status: number, text: string, demoOff = false): ApiError {
  if (status === 404 && demoOff) return new ApiError(DEMO_OFF_MESSAGE, 404);
  let detail = "";
  try {
    const data: unknown = JSON.parse(text);
    if (isObj(data) && typeof data.detail === "string") detail = `: ${data.detail.slice(0, MAX_DETAIL)}`;
  } catch {
    // not JSON: the status alone
  }
  return new ApiError(`${path} answered ${status}${detail}.`, status);
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

function isCustomer(v: unknown): v is DemoCustomer {
  return isObj(v) && typeof v.customer_id === "string" && typeof v.tier === "string" && Array.isArray(v.order_ids) && v.order_ids.every((o) => typeof o === "string");
}
const isSession = (v: unknown): v is DemoSession =>
  isObj(v) && typeof v.session_id === "string" && typeof v.jwt === "string" && typeof v.expires_in === "number";
const isReply = (v: unknown): v is SimulatedReply =>
  isObj(v) && v.simulated === true && typeof v.event_id === "number" && typeof v.status === "string" && (v.reply === null || typeof v.reply === "string");

function expect<T>(value: unknown, guard: (v: unknown) => v is T, what: string): T {
  if (!guard(value)) throw new ApiError(`Unexpected response from ${what}.`, null);
  return value;
}

export function makeApi({ fetchImpl = (...a) => fetch(...a), sleep = (ms) => new Promise((r) => setTimeout(r, ms)), getRetries = 2 }: Deps = {}) {
  async function once(path: string, req: Request): Promise<unknown> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), req.timeoutMs);
    const transport = (err: unknown) =>
      new ApiError(controller.signal.aborted ? `${path} timed out after ${req.timeoutMs / 1000} s.` : `${path}: the api is unreachable.`, null, { cause: err });
    try {
      let res: Response;
      let text: string;
      try {
        const headers: Record<string, string> = {};
        if (req.body !== undefined) headers["content-type"] = "application/json";
        if (req.bearer !== undefined) headers.authorization = `Bearer ${req.bearer}`;
        res = await fetchImpl(path, {
          method: req.method,
          signal: controller.signal,
          headers: Object.keys(headers).length ? headers : undefined,
          body: req.body === undefined ? undefined : JSON.stringify(req.body),
        });
        text = await res.text(); // still inside the timeout: a stalled body is aborted too
      } catch (err) {
        throw transport(err);
      }
      if (!res.ok) throw httpError(path, res.status, text, req.notFoundMeansDemoOff);
      return parseJson(path, text);
    } finally {
      clearTimeout(timer);
    }
  }

  async function call(path: string, req: Request): Promise<unknown> {
    const retries = req.method === "GET" ? getRetries : 0;
    for (let attempt = 0; ; attempt++) {
      try {
        return await once(path, req);
      } catch (err) {
        const retryable = err instanceof ApiError && (err.status === null || err.status >= 500);
        if (!retryable || attempt >= retries) throw err;
        await sleep(BACKOFF_MS * 2 ** attempt);
      }
    }
  }

  return {
    async health(): Promise<unknown> {
      return call("/api/health", { method: "GET", timeoutMs: GET_TIMEOUT_MS });
    },
    async customers(): Promise<DemoCustomer[]> {
      const data = await call("/api/v1/sessions/demo/customers", { method: "GET", timeoutMs: GET_TIMEOUT_MS, notFoundMeansDemoOff: true });
      return expect(data, (v): v is DemoCustomer[] => Array.isArray(v) && v.every(isCustomer), "the customer list");
    },
    async login(customerId: string): Promise<DemoSession> {
      const body = { customer_id: customerId };
      const data = await call("/api/v1/sessions/demo", { method: "POST", body, timeoutMs: LOGIN_TIMEOUT_MS });
      return expect(data, isSession, "the demo login");
    },
    /** A new JWT for the SAME session (the current one must still be valid). The token goes in a header only. */
    async refresh(jwt: string): Promise<DemoSession> {
      const data = await call("/api/v1/sessions/refresh", { method: "POST", timeoutMs: LOGIN_TIMEOUT_MS, bearer: jwt });
      return expect(data, isSession, "the session refresh");
    },
    async simulateWhatsApp(customerId: string, text: string): Promise<SimulatedReply> {
      const body = { customer_id: customerId, text };
      const data = await call("/api/v1/webhooks/whatsapp/simulate", { method: "POST", body, timeoutMs: SIMULATE_TIMEOUT_MS });
      return expect(data, isReply, "the WhatsApp simulator");
    },
  };
}

export type Api = ReturnType<typeof makeApi>;
