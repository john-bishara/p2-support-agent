"""Exercise 7: inject the caller's identity on the server, never take it from the model.

`build_call(model_args, customer_id)` returns the arguments a tool really runs with: a copy of `model_args` plus
`"customer_id": customer_id` from the verified session. If the model sent `customer_id` (or any key not in
`allowed`), raise ValueError("unexpected argument: <key>") instead, so a prompt-injected id can never win.
The input dict must not be changed.
Hint: check the keys first (set(model_args) - set(allowed)), then return {**model_args, "customer_id": ...}.
"""

from collections.abc import Iterable
from typing import Any


def build_call(
    model_args: dict[str, Any], customer_id: str, allowed: Iterable[str] = ("order_id",)
) -> dict[str, Any]:
    """Return the tool's real arguments: the model's allowed args plus the server-side customer_id."""
    raise NotImplementedError(
        "John: refuse unknown keys, then add customer_id from the session"
    )
