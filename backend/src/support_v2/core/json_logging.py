"""SA-06: structured logs. Every "support_v2.*" logger writes one JSON object per line to stdout (time, level,
logger, message), at INFO, so the security events (auth failures, throttling, guard refusals, audit lines) reach the
container log. User-controlled text can never forge or split a line: CR, LF and every other control or line-separator
character in the message and in an exception text is replaced by a space (JSON escaping alone would keep a forged
line readable as one to a human tailing the log)."""

import json
import logging
import sys
import unicodedata
from datetime import UTC, datetime
from typing import TextIO

LOGGER = "support_v2"
_MARK = "_support_v2_json_handler"


def clean_for_log(text: str) -> str:
    """Control characters (Unicode category Cc) and line/paragraph separators (Zl, Zp) become one space."""
    out: list[str] = []
    for ch in text:
        if unicodedata.category(ch) in ("Cc", "Zl", "Zp"):
            if out and out[-1] != " ":
                out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        stamp = datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        body = {
            "time": stamp,
            "level": record.levelname,
            "logger": record.name,
            "message": clean_for_log(record.getMessage()),
        }
        if record.exc_info and record.exc_info[0] is not None:
            body["exception"] = record.exc_info[0].__name__  # the type only: a message may hold user data
        return json.dumps(body, ensure_ascii=False)


def configure_logging(stream: TextIO | None = None) -> None:
    """Attach the JSON handler to the "support_v2" logger once (idempotent)."""
    logger = logging.getLogger(LOGGER)
    for handler in list(logger.handlers):
        if getattr(handler, _MARK, False):
            logger.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter())
    setattr(handler, _MARK, True)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)  # propagation stays on: the root logger has no handler in the api process
