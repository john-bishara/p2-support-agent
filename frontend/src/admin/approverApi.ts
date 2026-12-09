/**
 * The approver page's calls to the api's approver routes (SA-03): the approver's own token as a bearer, the
 * single-use approval code (from the approver's mailbox) in the body only. Same origin: the admin dev server proxies
 * /api to the api's port 8022; the public nginx on 5182 never serves this page.
 * Every call has a timeout; GETs retry network errors and 5xx with exponential backoff; POSTs never retry.
 */

export type Pending = {
  id: number;
  order_id: string;
  amount_cents: number;
  created_at: string;
  expires_at: string | null;
  prior_rejected_refund_ids: number[];
};
export type ToReview = { id: number; order_id: string; amount_cents: number; created_at: string };
export type Decided = { status: string; refund_id: number };

export type ApproverApi = {
  listPending: (token: string) => Promise<Pending[]>;
  listReview: (token: string) => Promise<ToReview[]>;
  redeem: (token: string, code: string) => Promise<Decided>;
  reject: (token: string, refundId: number) => Promise<Decided>;
  markReviewed: (token: string, refundId: number) => Promise<Decided>;
};

export class ApproverApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null,
  ) {
    super(message);
    this.name = "ApproverApiError";
  }
}

type Deps = { fetchImpl?: typeof fetch; sleep?: (ms: number) => Promise<void> };

const TIMEOUT_MS = 10_000;
const GET_RETRIES = 2;
const BACKOFF_MS = 300;

const MESSAGES: Record<number, string> = {
  401: "Approver token refused: issue a new one (python -m support_v2.core.approver_auth issue <id>).",
  404: "Not found: the refund or the approval code does not exist.",
  409: "Already used or already decided: reload the list.",
  410: "The approval code expired: reissue it from the admin API.",
  429: "Too many failed attempts: wait and retry.",
  503: "The api is unavailable (approver key unset, or the database or Redis is down).",
};

export function makeApproverApi({ fetchImpl = fetch, sleep = (ms) => new Promise((r) => setTimeout(r, ms)) }: Deps = {}): ApproverApi {
  async function call<T>(method: "GET" | "POST", path: string, token: string, body?: unknown): Promise<T> {
    const attempts = method === "GET" ? GET_RETRIES + 1 : 1;
    let last: ApproverApiError = new ApproverApiError("The request failed.", null);
    for (let i = 0; i < attempts; i++) {
      if (i > 0) await sleep(BACKOFF_MS * 2 ** (i - 1));
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
      try {
        const res = await fetchImpl(path, {
          method,
          signal: controller.signal,
          headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
          body: body === undefined ? undefined : JSON.stringify(body),
        });
        if (res.ok) return (await res.json()) as T;
        last = new ApproverApiError(MESSAGES[res.status] ?? `The api answered ${res.status}.`, res.status);
        if (res.status < 500) throw last;
      } catch (err) {
        if (err instanceof ApproverApiError && err.status !== null && err.status < 500) throw err;
        if (!(err instanceof ApproverApiError)) last = new ApproverApiError("The api cannot be reached.", null);
      } finally {
        clearTimeout(timer);
      }
    }
    throw last;
  }

  return {
    listPending: (token) => call("GET", "/api/v1/approvals", token),
    listReview: (token) => call("GET", "/api/v1/admin/refunds/review", token),
    redeem: (token, code) => call("POST", "/api/v1/approvals/redeem", token, { token: code }),
    reject: (token, id) => call("POST", `/api/v1/admin/refunds/${id}/reject`, token),
    markReviewed: (token, id) => call("POST", `/api/v1/admin/refunds/${id}/reviewed`, token),
  };
}
