"""Task 10 (parked from Task 4): uvicorn log lines never carry the WS JWT (`?token=`) or an approval token."""

import logging

import pytest

from support_v2.core.log_redaction import REDACTED, RedactTokensFilter, install_log_redaction

# Shape only, not a real token.
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJjLTEifQ.c2lnbmF0dXJlLXZhbHVl"  # pragma: allowlist secret
APPROVAL = "A" * 21 + "-_" + "b" * 20  # 43 urlsafe characters, like secrets.token_urlsafe(32)


def _access_record(path: str) -> logging.LogRecord:
    # The exact shape uvicorn's HTTP protocols log on "uvicorn.access".
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "POST", path, "1.1", 200), None,
    )  # fmt: skip


def _ws_record(path: str) -> logging.LogRecord:
    # uvicorn's WebSocket protocols log the handshake on "uvicorn.error", not "uvicorn.access".
    return logging.LogRecord(
        "uvicorn.error", logging.INFO, __file__, 1, '%s - "WebSocket %s" [accepted]', ("127.0.0.1:5000", path), None
    )


def test_ws_query_token_is_redacted() -> None:
    record = _ws_record(f"/ws/v1/chat/s-1?token={JWT}")
    assert RedactTokensFilter().filter(record) is True  # never drops the line, only rewrites it
    line = record.getMessage()
    assert JWT not in line
    assert f"/ws/v1/chat/s-1?token={REDACTED}" in line


def test_token_among_other_query_params_is_redacted() -> None:
    record = _access_record(f"/x?a=1&token={JWT}&b=2")
    RedactTokensFilter().filter(record)
    assert record.getMessage().count(JWT) == 0
    assert "a=1" in record.getMessage() and "b=2" in record.getMessage()


def test_approval_token_in_path_is_redacted() -> None:
    record = _access_record(f"/api/v1/approvals/{APPROVAL}")
    RedactTokensFilter().filter(record)
    line = record.getMessage()
    assert APPROVAL not in line
    assert f"/api/v1/approvals/{REDACTED}" in line


def test_other_lines_are_unchanged() -> None:
    record = _access_record("/api/v1/approvals")
    RedactTokensFilter().filter(record)
    assert record.getMessage() == '127.0.0.1:5000 - "POST /api/v1/approvals HTTP/1.1" 200'


def test_message_without_args_is_redacted() -> None:
    record = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, f"GET /?token={JWT}", None, None)
    RedactTokensFilter().filter(record)
    assert JWT not in record.getMessage()


def test_installed_on_uvicorn_loggers_once(caplog: pytest.LogCaptureFixture) -> None:
    install_log_redaction()
    install_log_redaction()  # idempotent: one filter per logger
    for name in ("uvicorn.access", "uvicorn.error", "uvicorn.asgi"):  # asgi: --log-level trace prints the scope
        logger = logging.getLogger(name)
        assert sum(isinstance(f, RedactTokensFilter) for f in logger.filters) == 1
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        logging.getLogger("uvicorn.error").info('%s - "WebSocket %s" 403', "127.0.0.1:1", f"/ws?token={JWT}")
    assert caplog.records and JWT not in caplog.text


def test_asgi_trace_scope_with_bytes_query_string_is_redacted() -> None:
    """uvicorn.asgi at --log-level trace logs the ASGI scope dict; its query_string is bytes."""
    scope = {"type": "websocket", "path": "/ws/v1/chat/s-1", "query_string": f"token={JWT}".encode()}
    record = logging.LogRecord("uvicorn.asgi", 5, __file__, 1, "%s ASGI [%d] Started scope=%s", ("ws", 1, scope), None)
    RedactTokensFilter().filter(record)
    assert JWT not in record.getMessage() and REDACTED in record.getMessage()
