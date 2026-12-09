import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex08_graph_node import next_node  # noqa: E402


def general(text: str) -> bool:
    return not any(ch.isdigit() for ch in text)


def test_finished_turn_goes_to_route():
    assert next_node({"status": "answered", "masked": "Can I return socks?"}, general) == "route"


def test_general_question_goes_to_the_faq():
    assert next_node({"status": "", "masked": "Can I return socks?"}, general) == "faq_answer"
    assert next_node({"masked": "Can I return socks?"}, general) == "faq_answer"


def test_specific_question_goes_to_the_agent():
    assert next_node({"status": "", "masked": "Where is order 1001?"}, general) == "agent"


def test_routing_ignores_the_raw_text():
    state = {"status": "", "masked": "Where is order [NAME] 1001?", "user_text": "no digits here"}
    assert next_node(state, general) == "agent"
