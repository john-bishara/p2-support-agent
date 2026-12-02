"""Knowledge-base evaluation: answer with a verified citation, or abstain. Splits: dev (used to choose the
abstention rule) and heldout (committed before the code existed; never used for tuning).

A question counts as correct when
- answerable: the result is "answered", cites the labelled passage, and contains the labelled fact (if any);
- not answerable: the result is "abstained".
A *false answer* is an answer to a question the knowledge base cannot answer (the costly error), a *wrong answer*
an answer that cites the wrong passage or misses the fact.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .config import Settings
from .knowledge import KnowledgeBase, answer
from .llm import RecordedLLM


def _has_fact(text: str, fact: str | None) -> bool:
    if not fact:
        return True
    norm = text.replace("–", "-").replace(",", ".")
    return fact.replace(",", ".") in norm


def evaluate_kb(settings: Settings, split: str, answerer: str = "extractive") -> dict[str, Any]:
    kb = KnowledgeBase(settings.fixtures_dir / "kb")
    data = json.loads((settings.fixtures_dir / "kb_eval" / f"{split}.json").read_text(encoding="utf-8"))
    llm = None
    tmp = tempfile.TemporaryDirectory()
    if answerer == "claude-cli":
        llm = RecordedLLM(settings.fixtures_dir / "llm_recordings" / "claude_cli" / "kb", Path(tmp.name) / "l.jsonl")
    rows = []
    for q in data["questions"]:
        r = answer(kb, q["question"], q["lang"], llm=llm, question_id=q["id"])
        cited = [c["passage_id"] for c in r.citations]
        if q["answerable"]:
            correct = r.status == "answered" and q["passage_id"] in cited and _has_fact(r.answer, q.get("fact"))
            outcome = "correct" if correct else ("missed (abstained)" if r.status == "abstained" else "wrong answer")
        else:
            outcome = "correct abstention" if r.status == "abstained" else "FALSE ANSWER"
        rows.append({"id": q["id"], "answerable": q["answerable"], "status": r.status, "outcome": outcome,
                     "cited": cited, "expected": q["passage_id"], "reasons": r.reasons})
    tmp.cleanup()
    answerable = [r for r in rows if r["answerable"]]
    unanswerable = [r for r in rows if not r["answerable"]]
    answered = [r for r in rows if r["status"] == "answered"]
    return {
        "split": split, "answerer": answerer, "n": len(rows),
        "answerable": len(answerable), "unanswerable": len(unanswerable),
        "correct_answers": sum(r["outcome"] == "correct" for r in answerable),
        "missed_abstained": sum(r["outcome"] == "missed (abstained)" for r in answerable),
        "wrong_answers": sum(r["outcome"] == "wrong answer" for r in answerable),
        "correct_abstentions": sum(r["outcome"] == "correct abstention" for r in unanswerable),
        "false_answers": sum(r["outcome"] == "FALSE ANSWER" for r in unanswerable),
        "answered": len(answered),
        # every answer that is returned passed the verifier: cited passages were retrieved, quotes are verbatim
        "answers_with_verified_citations": sum(bool(r["cited"]) for r in answered),
        "accuracy": round(sum(r["outcome"].startswith("correct") for r in rows) / len(rows), 4) if rows else 0.0,
        "rows": rows,
    }
