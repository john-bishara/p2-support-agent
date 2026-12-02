"""Local WhatsApp Cloud API simulator: plays fixtures/whatsapp/*.json against the webhook, signed like Meta signs.

No Meta account, no token, no network beyond localhost. Each payload's timestamp is set to "now" (so the 24-hour
reply window is open), it is signed with HMAC-SHA256, and it is POSTed to the webhook. Then it shows a duplicate
delivery (deduplicated) and a forged signature (refused).

    # fully in-process (temporary database, generated secret): nothing else needs to run
    uv run --project api python scripts/whatsapp_simulator.py
    # against a running API: the API and this script must share SUPPORT_AGENT_WHATSAPP_APP_SECRET
    uv run --project api python scripts/whatsapp_simulator.py --url http://127.0.0.1:8002
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from support_agent.config import FIXTURE_REFERENCE_DATE, PROJECT_ROOT, Settings
from support_agent.whatsapp import SIGNATURE_HEADER, sign

PATH = "/api/channels/whatsapp/webhook"
Post = Callable[[bytes, dict[str, str]], tuple[int, dict[str, Any]]]


def load_payloads(now: int | None = None) -> list[tuple[str, bytes]]:
    stamp = str(now or int(time.time()))
    out = []
    for p in sorted((PROJECT_ROOT / "fixtures" / "whatsapp").glob("*.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        for entry in data["entry"]:
            for change in entry["changes"]:
                for m in change["value"].get("messages", []):
                    m["timestamp"] = stamp
        out.append((p.stem, json.dumps(data, ensure_ascii=False).encode("utf-8")))
    return out


def run(post: Post, secret: str) -> list[dict[str, Any]]:
    results = []
    payloads = load_payloads()
    for name, raw in payloads:
        status, body = post(raw, {SIGNATURE_HEADER: sign(raw, secret), "content-type": "application/json"})
        results.append({"fixture": name, "http": status, **body})
    name, raw = payloads[0]
    status, body = post(raw, {SIGNATURE_HEADER: sign(raw, secret), "content-type": "application/json"})
    results.append({"fixture": f"{name} (repeat delivery)", "http": status, **body})
    status, body = post(raw, {SIGNATURE_HEADER: sign(raw, "forged-" + secret), "content-type": "application/json"})
    results.append({"fixture": f"{name} (forged signature)", "http": status, **body})
    return results


def in_process() -> list[dict[str, Any]]:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    secret = secrets.token_hex(16)
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(data_dir=Path(tmp) / "data", outbox_dir=Path(tmp) / "outbox",
                            reference_date=FIXTURE_REFERENCE_DATE, whatsapp_app_secret=secret,
                            host_allowlist=("testserver",))
        app = create_app(settings)
        client = TestClient(app)

        def post(raw: bytes, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
            r = client.post(PATH, content=raw, headers=headers)
            return r.status_code, r.json()

        results = run(post, secret)
        app.state.pipeline.db._conn.close()
    return results


def against(url: str) -> list[dict[str, Any]]:
    secret = os.environ.get("SUPPORT_AGENT_WHATSAPP_APP_SECRET", "")
    if not secret:
        raise SystemExit("set SUPPORT_AGENT_WHATSAPP_APP_SECRET (the same value the API was started with)")

    def post(raw: bytes, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(url.rstrip("/") + PATH, data=raw, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    return run(post, secret)


def main() -> None:
    results = against(sys.argv[sys.argv.index("--url") + 1]) if "--url" in sys.argv else in_process()
    for r in results:
        print(json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
