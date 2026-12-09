"""Input size cap shared by every text check (PII masker, injection guard; the WS layer enforces the same cap).

Some regexes (v1's e-mail pattern among them) are quadratic on long runs, so oversized input is refused up front,
before any regex runs.
"""

MAX_INPUT_CHARS = 4000


class InputTooLongError(ValueError):
    """The message is longer than MAX_INPUT_CHARS; the caller refuses it (it is never truncated silently)."""


def check_input_length(text: str) -> None:
    if len(text) > MAX_INPUT_CHARS:
        raise InputTooLongError(f"message has {len(text)} characters; the limit is {MAX_INPUT_CHARS}")
