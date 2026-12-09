"""Exercise 8: a LangGraph routing function (a conditional edge), as used after the policy_cache node.

A conditional edge is a plain function: it reads the state and returns the NAME of the next node. Write
`next_node(state)` for the step after the cache lookup in the support graph:
- if `state["status"]` is set (not empty): the turn is finished early (cache hit, refusal) -> "route";
- else if the masked text is a general question (`is_general(state["masked"])` is True) -> "faq_answer";
- else (it names an order, slot or amount) -> "agent".
A missing "status" key counts as empty. Never look at "user_text": routing works on the masked text only.
Hint: state.get("status") is falsy for "" and None.
"""

from collections.abc import Callable
from typing import Any


def next_node(state: dict[str, Any], is_general: Callable[[str], bool]) -> str:
    """Return "route", "faq_answer" or "agent"."""
    raise NotImplementedError("John: finished -> route; general question -> faq_answer; else agent")
