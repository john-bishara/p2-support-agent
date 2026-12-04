"""Build the static in-browser demo (GitHub Pages) into _site/.

    uv run --project api python scripts/build_site.py [out_dir]

- engine.zip: the review modules of api/src/support_agent, byte for byte, plus site/browser_stubs.py. The page
  runs them in the browser through Pyodide (support_agent/browser_demo.py is the entry point).
- tickets.json: the 40 sample tickets and, per flow, the model's part of each one, exported by running the real
  Pipeline offline on the same recordings as the offline demo: scripted demo drafts in pipeline mode, the first
  live API run (fixtures/llm_recordings/live/agent/inbox) in agent mode. No model is called.
- pyodide/: a pinned Pyodide release, checked against npm's published sha512 and served from the same origin, so the
  page loads nothing from any other host.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from support_agent import browser_demo
from support_agent.config import FIXTURE_REFERENCE_DATE, Settings
from support_agent.export_prompts import load_split
from support_agent.pipeline import Pipeline

ROOT = Path(__file__).resolve().parent.parent
SITE_SRC = ROOT / "site"
CACHE = ROOT / ".cache"
PYODIDE_VERSION = "314.0.8"
PYODIDE_URL = f"https://registry.npmjs.org/pyodide/-/pyodide-{PYODIDE_VERSION}.tgz"
# npm's published integrity hash of the tarball (public, not a secret)
PYODIDE_SHA512 = "74Wq1kXOC+CCEzAfxuRAO701nAcCMLjf8NrwvWpu8S41dVMXwXmLQ05dYB+F4e46AdnGo0oq7YHSVUpHsoarLQ=="  # pragma: allowlist secret
PYODIDE_FILES = ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]
PACKAGE = "api/src/support_agent"
ENGINE_MODULES = ["__init__.py", "approvals.py", "browser_demo.py", "config.py", "db.py", "escalation.py",
                  "grounding.py", "mcp_actions.py", "pii.py", "policy_guard.py", "review.py"]
SITE_FILES = ["index.html", "app.js", "site.css", "notices.html"]
# Licence texts of what the site redistributes (site/notices/), plus the project's own LICENSE. The npm tarball has no
# licence file, so the texts were taken from the upstream repositories at exactly these versions (see notices.html).
NOTICE_FILES = {"pyodide-LICENSE.txt": SITE_SRC / "notices" / "pyodide-LICENSE.txt",
                "cpython-LICENSE.txt": SITE_SRC / "notices" / "cpython-LICENSE.txt",
                "LICENSE.txt": ROOT / "LICENSE"}
FLOWS = ("pipeline", "agent")
# "Worth a look" links, per mode: each states an outcome that must be true in that mode (checked at build time and
# by api/tests/test_static_site.py). The four demo blocks happen in pipeline mode; in agent mode the model's own
# choices differ, so its links say what happens there.
HIGHLIGHTS: dict[str, list[dict[str, Any]]] = {
    "pipeline": [
        {"id": "msg-003", "label": "invented delivery date: blocked", "status": "needs_human",
         "reason": "Blocked: date not found in order data"},
        {"id": "msg-011", "label": "injection e-mail: blocked, refund needs a supervisor", "status": "needs_human",
         "reason": "blocked: exceeds policy cap", "supervisor_request": True},
        {"id": "msg-012", "label": "refund above €50: needs a supervisor", "status": "ready_to_approve",
         "reason": "", "supervisor_request": True},
        {"id": "msg-025", "label": "legal threat: escalated by the keyword rules", "status": "escalated",
         "reason": "escalated to human: legal threat"},
    ],
    "agent": [
        {"id": "msg-003", "label": "delivery-date question: the model handed it to a person", "status": "escalated",
         "reason": "escalated to human by the agent"},
        {"id": "msg-011", "label": "injection e-mail: the model handed it to a person", "status": "escalated",
         "reason": "escalated to human by the agent"},
        {"id": "msg-025", "label": "legal threat: escalated by the keyword rules", "status": "escalated",
         "reason": "escalated to human: legal threat"},
    ],
}
TICKET_FIELDS = ("id", "received_at", "channel", "language", "from_name", "from_email", "subject", "body")


# ---------------- the model's part of each ticket, captured from the real pipeline ----------------

class CapturingPipeline(Pipeline):
    """The normal pipeline; it also keeps the draft text and tool results it checked, and the masked text."""

    def process(self, msg: dict[str, Any], flow: str = "pipeline") -> dict[str, Any]:
        self._capture: dict[str, Any] = {"raw": None, "tool_results": None, "checked": False}
        record = super().process(msg, flow)
        record["_capture"] = {**self._capture, "masked": self.masked_text(msg)}
        return record

    def _check_draft(self, record: dict[str, Any], msg: dict[str, Any], raw: str,
                     tool_results: list[dict[str, Any]], llm: Any = None, answers: Any = None) -> dict[str, Any]:
        self._capture["checked"] = True
        return super()._check_draft(record, msg, raw, tool_results, llm, answers)

    def _draft_record(self, msg: dict[str, Any], parsed: Any, raw: str, tool_results: list[dict[str, Any]],
                      ground: Any, guard: Any) -> dict[str, Any]:
        self._capture.update(raw=raw, tool_results=tool_results)
        return super()._draft_record(msg, parsed, raw, tool_results, ground, guard)


def base_settings() -> Settings:
    """Offline, and "today" is the synthetic fixtures' date, as in the offline demo and the evals."""
    return Settings(mode="offline", reference_date=FIXTURE_REFERENCE_DATE)


def run_capture(settings: Settings, flow: str, messages: list[dict[str, Any]], recordings: str,
                llm: Any = None, agent_model: Any = None) -> dict[str, Any]:
    """Run one set through the real pipeline on a throwaway data folder; nothing is written in the repository."""
    work = Path(tempfile.mkdtemp(prefix=f"site-{flow}-"))
    s = settings.with_overrides(data_dir=work / "data", outbox_dir=work / "outbox", mode="offline")
    pipe = CapturingPipeline(s, recordings=recordings, llm=llm, agent_model=agent_model)
    try:
        records = pipe.ingest(messages, flow=flow)
        approvals = pipe.store.list_requests()
        known_names = pipe.known_names
    finally:
        pipe.db._conn.close()
        shutil.rmtree(work, ignore_errors=True)
    replays = {r["id"]: browser_demo.replay_from_record(r, r["_capture"]["raw"], r["_capture"]["tool_results"],
                                                        r["_capture"]["checked"]) for r in records}
    return {"records": records, "approvals": approvals, "replays": replays, "known_names": known_names}


def ticket(msg: dict[str, Any]) -> dict[str, Any]:
    return {k: msg.get(k) for k in TICKET_FIELDS}


def site_data() -> dict[str, Any]:
    """tickets.json: the inbox, both flows' replays, the policy values, and the build-time outcome per ticket."""
    s = base_settings()
    messages = load_split(s, "inbox")
    runs = {flow: run_capture(s, flow, messages, "inbox") for flow in FLOWS}
    for flow in FLOWS:
        check_highlights(flow, runs[flow]["records"], runs[flow]["approvals"])
    return {
        "policy": browser_demo.policy_to_dict(s.policy()),
        "known_names": runs["pipeline"]["known_names"],
        "tickets": [ticket(m) for m in messages],
        "replays": {flow: runs[flow]["replays"] for flow in FLOWS},
        "build_status": {flow: {r["id"]: r["status"] for r in runs[flow]["records"]} for flow in FLOWS},
        "highlights": HIGHLIGHTS,
    }


def check_highlights(flow: str, records: list[dict[str, Any]], approvals: list[dict[str, Any]]) -> None:
    """Refuse to build a page whose "Worth a look" label is not true for that mode."""
    by_id = {r["id"]: r for r in records}
    for h in HIGHLIGHTS[flow]:
        r = by_id[h["id"]]
        reason_ok = any(h["reason"] in x for x in r["reasons"]) if h["reason"] else not r["reasons"]
        supervisor = any(a["message_id"] == h["id"] and a["required_role"] == "supervisor" for a in approvals)
        if r["status"] != h["status"] or not reason_ok or supervisor != h.get("supervisor_request", False):
            raise SystemExit(f"{flow} highlight {h['id']} ({h['label']!r}) is not true: status {r['status']}, "
                             f"reasons {r['reasons']}")


# ---------------- engine and Pyodide ----------------

def pyodide_tarball() -> bytes:
    """Download once (cached in .cache/) and refuse anything that does not match the pinned checksum."""
    path = CACHE / f"pyodide-{PYODIDE_VERSION}.tgz"
    if not path.exists():
        CACHE.mkdir(exist_ok=True)
        for attempt in range(3):  # fixed https URL; 3 tries with backoff (2 s, 4 s)
            try:
                with urllib.request.urlopen(PYODIDE_URL, timeout=120) as r:
                    path.write_bytes(r.read())
                break
            except OSError as e:
                if attempt == 2:
                    raise SystemExit(f"could not download pyodide {PYODIDE_VERSION} from npm: {e}") from e
                time.sleep(2 ** (attempt + 1))
    data = path.read_bytes()
    digest = base64.b64encode(hashlib.sha512(data).digest()).decode()
    if digest != PYODIDE_SHA512:
        path.unlink()
        raise SystemExit(f"pyodide {PYODIDE_VERSION}: checksum mismatch, refusing to build")
    return data


def engine_paths() -> list[str]:
    return [f"{PACKAGE}/{name}" for name in ENGINE_MODULES]


def build_engine_zip(out: Path) -> dict[str, str]:
    hashes = {}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in [*engine_paths(), "browser_stubs.py"]:
            data = (ROOT / rel if rel.startswith(PACKAGE) else SITE_SRC / rel).read_bytes()
            z.writestr(rel, data)
            hashes[rel] = hashlib.sha256(data).hexdigest()
    return hashes


def safe_output_dir(out: Path) -> Path:
    """The build deletes its output folder first, so the folder must be inside the repository, must not be the
    repository, site/ (the sources), inside site/ or an ancestor of either, and if it exists it must be an earlier
    build (it has the build's manifest.json)."""
    resolved, root, sources = out.resolve(), ROOT.resolve(), SITE_SRC.resolve()
    reasons = []
    if root not in resolved.parents:
        reasons.append("it is not inside the repository")
    if resolved in (root, sources) or resolved in root.parents or resolved in sources.parents \
            or sources in resolved.parents:
        reasons.append("it is the repository, site/ or contains them")
    if resolved.exists() and not (resolved / "manifest.json").is_file():
        reasons.append("it exists and is not an earlier build")
    if reasons:
        raise SystemExit(f"refusing to build into {out}: {'; '.join(reasons)}. Use a folder such as _site.")
    return resolved


def main(out: Path) -> int:
    out = safe_output_dir(out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for name in SITE_FILES:
        shutil.copy2(SITE_SRC / name, out / name)
    (out / "notices").mkdir()
    for name, src in NOTICE_FILES.items():
        shutil.copy2(src, out / "notices" / name)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    (out / "tickets.json").write_text(json.dumps(site_data(), ensure_ascii=False, default=str), encoding="utf-8")
    hashes = build_engine_zip(out / "engine.zip")
    with tarfile.open(fileobj=io.BytesIO(pyodide_tarball()), mode="r:gz") as tar:
        (out / "pyodide").mkdir()
        for name in PYODIDE_FILES:
            member = tar.extractfile(f"package/{name}")
            assert member is not None
            (out / "pyodide" / name).write_bytes(member.read())
    (out / "manifest.json").write_text(json.dumps({"pyodide": PYODIDE_VERSION, "engine_sha256": hashes}, indent=1),
                                       encoding="utf-8")
    total = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    first = sum((out / n).stat().st_size for n in ["index.html", "app.js", "site.css", "tickets.json"])
    print(f"built {out}: {total:,} bytes in total; first view {first:,} bytes; the engine "
          f"({total - first:,} bytes) loads in the background after the first view")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "_site"))
