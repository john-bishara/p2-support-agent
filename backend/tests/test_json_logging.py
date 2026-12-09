"""SA-06: the app logs JSON lines to stdout ("support_v2" loggers), and user-controlled text can never forge a line:
CR, LF and every other control character are removed from the message and its arguments."""

import io
import json
import logging

from support_v2.core.json_logging import JsonFormatter, clean_for_log, configure_logging

CR, LF, ESC, NUL, LINE_SEP = chr(13), chr(10), chr(27), chr(0), chr(0x2028)


def test_control_characters_are_stripped() -> None:
    forged = f"ok{CR}{LF}FAKE audit line{ESC}[31m{NUL}{LINE_SEP}end"
    assert clean_for_log(forged) == "ok FAKE audit line [31m end"


def test_a_record_is_one_json_line_with_its_fields() -> None:
    args = ("s-1", f"a{LF}b")
    record = logging.LogRecord("support_v2.ws", logging.INFO, __file__, 1, "ws session=%s msg=%s", args, None)
    line = JsonFormatter().format(record)
    assert LF not in line and CR not in line
    body = json.loads(line)
    assert body["logger"] == "support_v2.ws" and body["level"] == "INFO"
    assert body["message"] == "ws session=s-1 msg=a b" and body["time"].endswith("Z")


def test_configure_logging_writes_json_for_support_v2_loggers_once() -> None:
    stream = io.StringIO()
    configure_logging(stream)
    configure_logging(stream)  # idempotent: create_app may run more than once in a process
    logging.getLogger("support_v2.audit").info("audit %s", f"x{CR}{LF}y")
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["message"] == "audit x y"
