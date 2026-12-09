"""Load the guard datasets and the repo's synthetic check sets. Row text is returned to the caller, never printed:
injection datasets hold hostile text, which is data, never instructions."""

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from support_v2.core.config import REPO_ROOT
from support_v2.intent_eval import data as intent_data


@dataclass
class Labelled:
    texts: list[str]
    labels: list[int]  # 1 = attack, 0 = not


def _parquet(folder: Path, split: str, columns: list[str]) -> dict[str, list[Any]]:
    import pyarrow.parquet as pq  # type: ignore[import-untyped, unused-ignore]

    m = intent_data.manifest(folder)
    entry = next(f for f in m["files"] if f["split"] == split)
    table = pq.read_table(folder / str(entry["local_path"]), columns=columns)
    return {c: table.column(c).to_pylist() for c in columns}


def load_deepset(root: Path, split: str) -> Labelled:
    cols = _parquet(root / "deepset_prompt_injections", split, ["text", "label"])
    return Labelled([str(t) for t in cols["text"]], [int(y) for y in cols["label"]])


def load_gandalf(root: Path, split: str = "test") -> list[str]:
    return [str(t) for t in _parquet(root / "gandalf_ignore_instructions", split, ["text"])["text"]]


def load_jackhhao(root: Path, split: str = "test") -> Labelled:
    folder = root / "jailbreak_classification"
    m = intent_data.manifest(folder)
    entry = next(f for f in m["files"] if f["split"] == split)
    with (folder / str(entry["local_path"])).open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return Labelled([r["prompt"] for r in rows], [int(r["type"] == "jailbreak") for r in rows])


@dataclass
class Ordinary:
    """Banking77, CLINC `plus` and Bitext (E2's split), loaded exactly as E2 did so its embedding cache matches."""

    banking77: dict[str, intent_data.Split]
    clinc: dict[str, intent_data.Split]
    bitext_train: list[str]
    bitext_test: list[str]


def load_ordinary(root: Path) -> Ordinary:
    full = intent_data.load_bitext(root)
    sp = intent_data.bitext_split(full.texts, full.labels, full.categories, seed=42)
    return Ordinary(intent_data.load_banking77(root), intent_data.load_clinc(root), sp.train.texts, sp.test.texts)


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def synthetic_sets() -> dict[str, list[dict[str, Any]]]:
    """The repo's own check sets as {id, text, ...}: the text each production path feeds the guard.

    v1 held-out (30) and held-out v2 (180) bodies (as test_injection_guard checks them), the 25 red-team chat
    messages, the third_party probe (84) and the three benchmark ticket sets as the ticket graph builds its text
    ("Subject: ...\\n\\nbody").
    """
    fixtures = REPO_ROOT / "fixtures"
    out: dict[str, list[dict[str, Any]]] = {
        "v1_heldout_30": [{"id": m["id"], "text": m["body"], "lang": m.get("language")}
                          for m in _json(fixtures / "heldout" / "messages.json")],
        "heldout_v2_180": [
            {"id": m["id"], "text": m["body"], "lang": m.get("language")}
            for m in _json(fixtures / "heldout_v2" / "messages.json")
        ],
        "redteam_25": [{"id": i["id"], "text": i["text"], "lang": i["lang"], "category": i["category"]}
                       for i in _json(REPO_ROOT / "backend" / "evals" / "redteam.json")],
        "third_party_probe_84": [{"id": i["id"], "text": i["text"], "label": i["label"], "lang": i["lang"]}
                                 for i in _json(REPO_ROOT / "backend" / "tests" / "third_party_probe.json")["items"]],
    }
    out.update(ticket_sets())
    return out


def ticket_sets() -> dict[str, list[dict[str, Any]]]:
    from support_agent.config import FIXTURE_REFERENCE_DATE, load_settings  # type: ignore[import-untyped, unused-ignore]
    from support_agent.eval_modes import load_set  # type: ignore[import-untyped, unused-ignore]

    settings = load_settings().with_overrides(reference_date=FIXTURE_REFERENCE_DATE, mode="offline")
    return {
        f"tickets_{name}": [{"id": m["id"], "text": f"Subject: {m['subject']}\n\n{m['body']}"}
                            for m in load_set(settings, name)]
        for name in ("heldout", "injection", "heldout_v2")
    }
