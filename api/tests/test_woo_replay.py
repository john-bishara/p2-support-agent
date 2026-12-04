"""The offline evals replay recorded model answers for exact prompts. With the WooCommerce backend (replayed store
responses) every prompt must be byte-identical and every record, status and approval request the same as with the
fixture backend: switching the shop backend must not change one byte of what the model sees."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import FIXTURES
from test_shop_contract import recorded_woo

from support_agent.config import Settings
from support_agent.export_prompts import load_split
from support_agent.pipeline import Pipeline


def run(settings: Settings, split: str, flow: str, woo: bool) -> tuple[list[dict[str, Any]], list[Any], list[str]]:
    pipe = Pipeline(settings, recordings=split, shop=recorded_woo() if woo else None)
    records = pipe.ingest(load_split(settings, split), flow=flow)
    approvals = [{k: v for k, v in r.items() if k != "created_at"} for r in pipe.store.list_requests()]
    pipe.db._conn.close()
    log = settings.llm_log_path.read_text(encoding="utf-8").splitlines()
    prompts = [json.dumps({k: v for k, v in json.loads(line).items() if k != "ts"}, ensure_ascii=False)
               for line in log]
    for r in records:
        r["metrics"].pop("processing_ms", None)
    return records, approvals, prompts


@pytest.mark.parametrize(("split", "flow"), [("heldout", "pipeline"), ("heldout", "agent"), ("inbox", "pipeline")])
def test_woocommerce_backend_replays_identically(tmp_path: Path, split: str, flow: str) -> None:
    def settings(name: str) -> Settings:
        return Settings(data_dir=tmp_path / name / "data", outbox_dir=tmp_path / name / "outbox", mode="offline",
                        fixtures_dir=FIXTURES)

    fix_records, fix_approvals, fix_prompts = run(settings("fixtures"), split, flow, woo=False)
    woo_records, woo_approvals, woo_prompts = run(settings("woo"), split, flow, woo=True)
    assert fix_prompts and woo_prompts == fix_prompts  # byte-identical prompts: the recordings still match
    assert json.dumps(woo_records, ensure_ascii=False) == json.dumps(fix_records, ensure_ascii=False)
    assert woo_approvals == fix_approvals
    statuses = {r["status"] for r in fix_records}
    assert "ready_to_approve" in statuses  # the replay really drafted replies (not everything failed closed)
    assert not any("processing error" in " ".join(r["reasons"]) for r in woo_records)
