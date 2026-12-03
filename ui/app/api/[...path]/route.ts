// Server-side proxy: /api/* on the UI -> the FastAPI backend. The target host is fixed by the API_URL
// environment variable (never by the request), and the path is restricted to a safe character set.
import { NextRequest, NextResponse } from "next/server";

const SAFE_PATH = /^[A-Za-z0-9_\-/]{1,200}$/;

function apiBase(): string {
  return process.env.API_URL ?? "http://127.0.0.1:8002";
}

// DNS-rebinding and CSRF defence: only our own hostnames, and state-changing requests only same-origin JSON.
const ALLOWED_HOSTS = new Set(["localhost:3002", "127.0.0.1:3002", "ui:3002"]);
const ALLOWED_ORIGINS = new Set(["http://localhost:3002", "http://127.0.0.1:3002"]);

function refuse(detail: string, status: number): NextResponse {
  return NextResponse.json({ detail }, { status });
}

async function proxy(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }): Promise<NextResponse> {
  if (!ALLOWED_HOSTS.has(req.headers.get("host") ?? "")) return refuse("invalid host header", 400);
  if (req.method === "POST") {
    const origin = req.headers.get("origin");
    const site = req.headers.get("sec-fetch-site");
    if (origin !== null && !ALLOWED_ORIGINS.has(origin)) return refuse("cross-origin request refused", 403);
    if (site !== null && site !== "same-origin" && site !== "none") return refuse("cross-site request refused", 403);
    if (!(req.headers.get("content-type") ?? "").startsWith("application/json")) {
      return refuse("content-type must be application/json", 415);
    }
  }
  const { path } = await ctx.params;
  const joined = path.join("/");
  if (!SAFE_PATH.test(joined) || joined.includes("..")) return refuse("invalid path", 400);
  const headers = new Headers({ "content-type": "application/json" });
  const cookie = req.headers.get("cookie");
  if (cookie) headers.set("cookie", cookie); // the signed session cookie; the API checks it
  const init: RequestInit = { method: req.method, headers, cache: "no-store", redirect: "manual" };
  if (req.method === "POST") init.body = await req.text();
  try {
    const upstream = await fetch(`${apiBase()}/api/${joined}`, init);
    const out = new NextResponse(await upstream.text(), {
      status: upstream.status,
      headers: { "content-type": upstream.headers.get("content-type") ?? "application/json" },
    });
    const setCookie = upstream.headers.get("set-cookie"); // login / logout
    if (setCookie) out.headers.set("set-cookie", setCookie);
    return out;
  } catch {
    return refuse("API unreachable", 502);
  }
}

export { proxy as GET, proxy as POST };
