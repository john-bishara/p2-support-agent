"""Cost and latency come only from what the model calls reported; anything missing is "not measured", never a guess."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from support_agent import costs


@dataclass
class _Answer:
    text: str
    usage: dict[str, int] | None = None
    latency_ms: Any = None

    def __str__(self) -> str:
        return self.text


USAGE = {"input_tokens": 1000, "output_tokens": 200}


def test_latency_is_the_sum_of_measured_calls() -> None:
    m = costs.call_metrics([_Answer("a", USAGE, 1200.0), _Answer("b", USAGE, 800)])
    assert m["model_latency_ms"] == 2000.0 and m["model_calls"] == 2


def test_latency_missing_or_not_a_number_is_not_measured() -> None:
    assert costs.call_metrics([_Answer("a", USAGE, 1200.0), _Answer("b", USAGE, None)])["model_latency_ms"] is None
    assert costs.call_metrics([_Answer("a", USAGE, "1200")])["model_latency_ms"] is None  # no crash, no guess
    assert costs.call_metrics([_Answer("a", USAGE, True)])["model_latency_ms"] is None


def test_empty_answers_are_no_model_call() -> None:
    m = costs.call_metrics([_Answer("")])
    assert m["model_calls"] == 0 and m["model_latency_ms"] is None and m["cost_usd"] == 0.0
