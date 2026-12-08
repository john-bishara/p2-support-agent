"""Redact token-shaped values in URLs from uvicorn's log lines (defence in depth).

Since 2026-12-08 no secret travels in a URL: the chat JWT is the WebSocket's first frame and the approval token is in
the redeem request's body. A client may still put one there by mistake (an old client sending `?token=`, a hand-made
`/api/v1/approvals/<token>` request), so the filter stays on "uvicorn.access", "uvicorn.error" (WebSocket handshakes)
and "uvicorn.asgi" (the whole scope at --log-level trace). It rewrites the record's message and args; it never drops
a line.
"""

import logging
import re

REDACTED = "[redacted]"
LOGGER_NAMES = ("uvicorn.access", "uvicorn.error", "uvicorn.asgi")  # asgi: the scope at --log-level trace
_QUERY_TOKEN = re.compile(r"(?<![A-Za-z0-9_])(token=)[^&\s\"']*")  # also b'token=...' in a logged scope
_APPROVAL_PATH = re.compile(r"(/api/v1/approvals/)[A-Za-z0-9_-]{20,}")


def redact(text: str) -> str:
    text = _QUERY_TOKEN.sub(rf"\g<1>{REDACTED}", text)
    return _APPROVAL_PATH.sub(rf"\g<1>{REDACTED}", text)


class RedactTokensFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_arg(a) for a in record.args)
        return True


def _redact_arg(arg: object) -> object:
    if isinstance(arg, str):
        return redact(arg)
    if isinstance(arg, dict | list | tuple | bytes):  # e.g. the ASGI scope: render it, then redact the text
        return redact(str(arg))
    return arg


def install_log_redaction() -> None:
    """Attach one RedactTokensFilter to each uvicorn logger (idempotent)."""
    for name in LOGGER_NAMES:
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactTokensFilter) for f in logger.filters):
            logger.addFilter(RedactTokensFilter())
