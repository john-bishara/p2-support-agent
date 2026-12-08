"""Serve the v2 api for the e2e job, with the learned injection guard replaced by a CI replay/fake.

CI has no Wolf model files (about 600 MB, never in git), and the production start-up refuses to run without them. This
launcher builds the same app through its test seam (AppOverrides.learned_guard) and serves it with uvicorn:
- a text that has a recorded real Wolf score (backend/evals/wolf_guard_scores.json) gets that score (replay);
- any other text scores 0.0 (fake), because the replay itself raises on an unknown text and the guard would then refuse
  every new message (fail closed). The injection test therefore relies on the rule layer, which runs first.
Everything else (rules, tools, offline template model, Postgres, Redis) is the real code. Local runs against docker
compose use the real Wolf model instead.

Run from the repo root: uv run --project backend python frontend/e2e/ci/serve_api.py
"""

import os

import uvicorn

from support_v2.agent.wolf_guard import RecordedWolf, StaleWolfRecording
from support_v2.app import AppOverrides, create_app


class ReplayOrFakeGuard:
    """InjectionScorer (agent/learned_guard.py): score(text) and flags(score)."""

    def __init__(self) -> None:
        self._replay = RecordedWolf.load()

    def score(self, text: str) -> float:
        try:
            return self._replay.score(text)
        except StaleWolfRecording:
            return 0.0

    def flags(self, score: float) -> bool:
        return self._replay.flags(score)


def make_app():  # type: ignore[no-untyped-def]
    return create_app(overrides=AppOverrides(learned_guard=ReplayOrFakeGuard()))


if __name__ == "__main__":
    uvicorn.run(make_app, factory=True, host="127.0.0.1", port=int(os.environ.get("E2E_API_PORT", "8022")), log_level="info")
