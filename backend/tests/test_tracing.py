"""Task 8: Langfuse tracing is a no-op without keys and never breaks a chat turn. No network: spans go to an
in-memory exporter."""

from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from support_v2.core import tracing
from support_v2.core.config import Settings
from support_v2.core.tracing import Tracer

SECRET = "x" * 40  # pragma: allowlist secret


def settings(**kw: Any) -> Settings:
    return Settings(jwt_secret=SECRET, **kw)


async def test_no_keys_is_a_noop_and_never_builds_a_client(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> None:
        raise AssertionError("Langfuse must not be constructed without keys")

    monkeypatch.setattr(tracing, "Langfuse", boom)
    tracer = Tracer(settings())
    assert not tracer.enabled
    with tracer.trace("s-1") as handle:
        assert handle.trace_id is None
        handle.update(output={"status": "answered"})
    await tracer.aflush()


async def test_with_keys_one_span_per_turn_carries_the_session_id() -> None:
    exporter = InMemorySpanExporter()
    tracer = Tracer(
        settings(
            langfuse_public_key="pk-lf-test",
            langfuse_secret_key="sk-lf-test",  # pragma: allowlist secret
            langfuse_host="http://127.0.0.1:9",
        ),
        span_exporter=exporter,
    )
    assert tracer.enabled
    with tracer.trace("s-42") as handle:
        handle.update(output={"status": "answered"})
    await tracer.aflush()
    assert handle.trace_id is not None and len(handle.trace_id) == 32
    spans = [s for s in exporter.get_finished_spans() if s.name == "chat-turn"]
    assert len(spans) == 1
    assert dict(spans[0].attributes or {})["session.id"] == "s-42"
    tracer.shutdown()


async def test_a_broken_client_degrades_to_noop() -> None:
    class Broken:
        def start_as_current_observation(self, **kw: Any) -> Any:
            raise RuntimeError("langfuse down")

        def flush(self) -> None:
            raise RuntimeError("langfuse down")

    tracer = Tracer(settings(), client=Broken())
    with tracer.trace("s-1") as handle:
        assert handle.trace_id is None
    await tracer.aflush()  # must not raise


async def test_errors_inside_the_turn_still_propagate() -> None:
    tracer = Tracer(settings())
    with pytest.raises(ValueError, match="boom"), tracer.trace("s-1"):
        raise ValueError("boom")
