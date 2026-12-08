"""Langfuse tracing: one span ("chat-turn") per turn, tagged with the session id. A no-op without keys.

Tracing must never break a chat turn: if the client cannot start a span, the turn runs untraced. Spans are exported
in the background by the SDK; `aflush` pushes them out without blocking the event loop (5 s cap).
"""

import asyncio
import logging
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Any

from langfuse import Langfuse, propagate_attributes

from support_v2.core.config import Settings

log = logging.getLogger("support_v2.tracing")

LANGFUSE_TIMEOUT_S = 5
FLUSH_TIMEOUT_S = 5.0


@dataclass
class TraceHandle:
    trace_id: str | None = None
    _span: Any = field(default=None, repr=False)

    def update(self, **values: Any) -> None:
        """Set output/metadata on the turn's span (masked data only). Never raises."""
        if self._span is None:
            return
        try:
            self._span.update(**values)
        except Exception as exc:
            log.warning("langfuse span update failed: %s", type(exc).__name__)


class Tracer:
    def __init__(self, settings: Settings | None, client: Any = None, span_exporter: Any = None) -> None:
        """`settings` None (or without both keys) and no `client`: a no-op tracer."""
        self._client = client
        if client is None and settings and settings.langfuse_public_key and settings.langfuse_secret_key:
            self._client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                base_url=settings.langfuse_host,
                timeout=LANGFUSE_TIMEOUT_S,
                span_exporter=span_exporter,
            )

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @contextmanager
    def trace(self, session_id: str) -> Iterator[TraceHandle]:
        """Open the turn's span. Enter and exit it in the same task (OpenTelemetry context is per task)."""
        with ExitStack() as stack:
            handle = self._start(stack, session_id)
            yield handle

    def _start(self, stack: ExitStack, session_id: str) -> TraceHandle:
        if self._client is None:
            return TraceHandle()
        try:
            span = stack.enter_context(self._client.start_as_current_observation(name="chat-turn", as_type="span"))
            stack.enter_context(propagate_attributes(session_id=session_id))
            return TraceHandle(self._client.get_current_trace_id(), span)
        except Exception as exc:  # tracing is optional: run the turn untraced
            log.warning("langfuse trace could not start: %s", type(exc).__name__)
            stack.close()
            return TraceHandle()

    async def aflush(self) -> None:
        if self._client is None:
            return
        try:
            await asyncio.wait_for(asyncio.to_thread(self._client.flush), FLUSH_TIMEOUT_S)
        except Exception as exc:
            log.warning("langfuse flush failed: %s", type(exc).__name__)

    def shutdown(self) -> None:
        if self._client is not None:
            try:
                self._client.shutdown()
            except Exception as exc:
                log.warning("langfuse shutdown failed: %s", type(exc).__name__)
