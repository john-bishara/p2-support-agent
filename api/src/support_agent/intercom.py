"""Intercom: write an approved reply back to the conversation as an internal note (REST API), plus a local
simulator for the offline tests. The inbound webhook receiver is in intercom_webhook.py.

Outbound call (Intercom REST API, version 2.18):
    POST {base}/conversations/{conversation_id}/reply
    Authorization: Bearer <INTERCOM_ACCESS_TOKEN>
    {"message_type": "note", "type": "admin", "admin_id": <INTERCOM_ADMIN_ID>, "body": "<p>...</p>"}
A note is visible to the team only, never to the customer: a person still sends the actual reply in Intercom.

Errors:
- 401 / 403: the token is wrong or lacks permission. Not retried (retrying cannot fix it); shown as "auth".
- 429, 5xx, and failures to connect (nothing was sent): retried with exponential backoff (1 s, 2 s, ...; a 429's
  Retry-After is respected up to 30 s), then shown as "rate_limited" / "server" / "timeout".
- Any other transport error (read/write error or timeout, dropped connection: the request may have been sent) is
  NOT retried: Intercom may have written the note already and its reply endpoint has no idempotency key, so a retry
  could post it twice. Shown as "unknown".
- Other 4xx (404 unknown conversation, 422 too long, ...): not retried; shown as "rejected".
Every error carries a short message a person can act on. Secrets come only from the environment.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

API_VERSION = "2.18"
DEFAULT_BASE_URL = "https://api.intercom.io"  # EU workspaces: https://api.eu.intercom.io
SIGNATURE_HEADER = "X-Hub-Signature"
MAX_RETRY_AFTER_S = 30.0
_CONVERSATION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

_MESSAGES = {
    "auth": "Intercom refused the access token (401/403). Check INTERCOM_ACCESS_TOKEN and the app's permissions.",
    "rate_limited": "Intercom rate limit (429) still hit after retries. Try again in a minute.",
    "server": "Intercom had a server error after retries. Try again later.",
    "timeout": "Intercom did not answer in time after retries. Try again later.",
    "rejected": "Intercom rejected the note (check the conversation id and the note length).",
    "unknown": "Intercom did not answer after the note was sent. It may have been written: check the conversation "
               "in Intercom before trying again.",
    "not_configured": "Intercom is not configured (INTERCOM_ACCESS_TOKEN and INTERCOM_ADMIN_ID). The reply is in the "
                      "outbox only.",
}


def sign(raw_body: bytes, client_secret: str) -> str:
    """The X-Hub-Signature value Intercom sends: "sha1=" + HMAC-SHA1(app client secret, raw body), hex.
    Used by the simulator and the tests to make signed webhook deliveries."""
    return "sha1=" + hmac.new(client_secret.encode("utf-8"), raw_body, hashlib.sha1).hexdigest()


class IntercomError(Exception):
    def __init__(self, kind: str, status: int | None = None, attempts: int = 1) -> None:
        super().__init__(_MESSAGES[kind])
        self.kind = kind
        self.status = status
        self.attempts = attempts


@dataclass
class NoteResult:
    note_id: str
    attempts: int


def note_html(reply: str) -> str:
    """Plain reply text as safe note HTML: escaped, one <p> per paragraph."""
    paragraphs = [p.strip() for p in reply.split("\n\n") if p.strip()]
    return "".join(f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>" for p in paragraphs)


class IntercomClient:
    def __init__(self, access_token: str, admin_id: str, base_url: str = DEFAULT_BASE_URL, timeout_s: float = 10.0,
                 max_attempts: int = 4, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.admin_id = admin_id
        self.max_attempts = max_attempts
        self._sleep = sleep
        self._http = httpx.Client(
            base_url=base_url, timeout=timeout_s, transport=transport,
            headers={"Authorization": f"Bearer {access_token}", "Intercom-Version": API_VERSION,
                     "Accept": "application/json", "Content-Type": "application/json"})

    def add_note(self, conversation_id: str, reply: str) -> NoteResult:
        """Write `reply` as an internal admin note on the conversation. Raises IntercomError after the retries."""
        body = {"message_type": "note", "type": "admin", "admin_id": self.admin_id, "body": note_html(reply)}
        if not _CONVERSATION_ID.fullmatch(conversation_id or ""):
            raise IntercomError("rejected")  # never build a URL from an unexpected id
        path = f"/conversations/{conversation_id}/reply"
        last_kind = "timeout"
        last_status: int | None = None
        for attempt in range(1, self.max_attempts + 1):
            wait = 2.0 ** (attempt - 1)  # 1, 2, 4 s
            try:
                res = self._http.post(path, json=body)
            except (httpx.ConnectTimeout, httpx.PoolTimeout):  # never connected: nothing was sent
                last_kind, last_status = "timeout", None
            except httpx.ConnectError:
                last_kind, last_status = "server", None
            except httpx.TransportError as e:  # read/write error or timeout: the note may already exist
                raise IntercomError("unknown", None, attempt) from e
            else:
                if res.status_code < 300:
                    return NoteResult(note_id=_note_id(res), attempts=attempt)
                last_status = res.status_code
                if res.status_code in (401, 403):
                    raise IntercomError("auth", res.status_code, attempt)
                if res.status_code == 429:
                    last_kind = "rate_limited"
                    wait = max(wait, _retry_after(res))
                elif res.status_code >= 500:
                    last_kind = "server"
                else:
                    raise IntercomError("rejected", res.status_code, attempt)
            if attempt < self.max_attempts:
                self._sleep(wait)
        raise IntercomError(last_kind, last_status, self.max_attempts)


def _retry_after(res: httpx.Response) -> float:
    try:
        return min(float(res.headers.get("Retry-After", "0")), MAX_RETRY_AFTER_S)
    except ValueError:
        return 0.0


def _note_id(res: httpx.Response) -> str:
    try:
        parts = res.json().get("conversation_parts", {}).get("conversation_parts", [])
        return str(parts[-1]["id"]) if parts else ""
    except (ValueError, AttributeError, KeyError, IndexError, TypeError):
        return ""


@dataclass
class SimulatedIntercom:
    """A fake Intercom API for offline tests (an httpx transport, so the real client code runs unchanged).
    `script` is a list of responses to give, in order, before answering 200: an int status (e.g. 429), "timeout"
    (connect timeout) or "read_timeout".
    Every note it accepts is kept in `notes`."""

    access_token: str = "sim-token"  # noqa: S105 - simulator only
    script: list[int | str] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)
    requests: int = 0

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if request.headers.get("Authorization") != f"Bearer {self.access_token}":
            return httpx.Response(401, json={"type": "error.list", "errors": [{"code": "unauthorized"}]})
        if self.script:
            step = self.script.pop(0)
            if step == "timeout":  # could not connect: nothing was sent, safe to retry
                raise httpx.ConnectTimeout("simulated timeout", request=request)
            if step == "read_timeout":  # sent, but no answer: the note may exist
                raise httpx.ReadTimeout("simulated read timeout", request=request)
            return httpx.Response(int(step), headers={"Retry-After": "1"}, json={"type": "error.list"})
        data = json.loads(request.content)
        conversation_id = request.url.path.split("/")[2]
        self.notes.append({"conversation_id": conversation_id, **data})
        part = {"id": f"note-{len(self.notes)}", "part_type": "note", "body": data["body"]}
        return httpx.Response(200, json={"type": "conversation", "id": conversation_id,
                                         "conversation_parts": {"conversation_parts": [part]}})
