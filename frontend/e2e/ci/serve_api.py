"""Serve the v2 api for the e2e job, with the learned injection guard in REPLAY mode.

CI has no Wolf model files (about 600 MB, never in git), and the production start-up refuses to run without them. This
launcher sets P2V2_LEARNED_GUARD=replay: the app replays the real Wolf model's recorded scores
(backend/evals/wolf_guard_scores.json plus backend/evals/wolf_guard_replay_extra.json, recorded locally by
backend/scripts/record_wolf_replay.py) and REFUSES any text it has no score for. An unseen text is never scored 0, so
a new e2e message must be recorded first. Everything else (rules, tools, offline template model, Postgres, Redis) is
the real code. Local runs against docker compose use the real Wolf model instead.

It also sets the local-demo defaults the start-up checks require (P2V2_DEMO=1 on 127.0.0.1) and, when no approver
key is given, generates a throwaway one and writes an approver token (id `e2e-approver`) to E2E_APPROVER_TOKEN_FILE
(default data/e2e/approver_token, owner-only) for the specs. The token never goes to the log.

Run from the repo root: uv run --project backend python frontend/e2e/ci/serve_api.py
"""

import os
import secrets
from pathlib import Path

import uvicorn

from support_v2.app import create_app
from support_v2.core.approver_auth import issue_approver_token

REPO = Path(__file__).resolve().parents[3]
APPROVER_ID = "e2e-approver"
WS_MAX_BYTES = 16384  # SA-07: the same frame limit as the Dockerfile's --ws-max-size


def configure() -> Path:
    os.environ["P2V2_LEARNED_GUARD"] = "replay"  # forced: this launcher never runs without the learned layer
    os.environ["P2V2_LLM_JUDGE"] = "off"  # forced: offline E2E makes no paid call and no text is refused by the judge
    os.environ.setdefault("P2V2_DEMO", "1")
    os.environ.setdefault("P2V2_LISTEN_HOST", "127.0.0.1")
    os.environ.setdefault("P2V2_DEMO_RPM_PER_ADDRESS", "120")  # every spec logs in from 127.0.0.1
    if not os.environ.get("P2V2_APPROVER_SIGNING_KEY"):
        os.environ["P2V2_APPROVER_SIGNING_KEY"] = secrets.token_urlsafe(48)
    ids = os.environ.setdefault("P2V2_APPROVER_IDS", APPROVER_ID)
    approver = ids.split(",")[0].strip()
    token_file = Path(os.environ.get("E2E_APPROVER_TOKEN_FILE", REPO / "data" / "e2e" / "approver_token"))
    token_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(issue_approver_token(approver, os.environ["P2V2_APPROVER_SIGNING_KEY"]))
    return token_file


if __name__ == "__main__":
    configure()
    uvicorn.run(
        create_app,
        factory=True,
        host=os.environ["P2V2_LISTEN_HOST"],
        port=int(os.environ.get("E2E_API_PORT", "8022")),
        log_level="info",
        ws_max_size=WS_MAX_BYTES,
    )
