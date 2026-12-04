"""The static GitHub Pages demo (site/, scripts/build_site.py): the browser runs the project's own checks with the
pipeline's results, the page's numbers come from docs/eval, and it loads nothing from any other host."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from support_agent import browser_demo
from support_agent.agent import RecordedAgentModel
from support_agent.config import PROJECT_ROOT
from support_agent.eval_modes import load_set
from support_agent.llm import RecordedLLM

sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
import build_site

SITE = PROJECT_ROOT / "site"
FLOWS = ("pipeline", "agent")
# Every recorded ticket set the deterministic checks apply to: the 40-ticket demo inbox (scripted drafts in pipeline
# mode, the first live run in agent mode), the held-out 30 and the 8 injection e-mails of the first live run, and
# the 180-ticket held-out v2 set (live run 1, replayed with the optional model checks off).
SETS = {"inbox": "inbox", "heldout": "live/{flow}/heldout", "injection": "live/{flow}/injection",
        "heldout_v2": "live/v2/run1/{flow}"}
VOLATILE = ("ts", "created_at", "approved_at")  # clock values, different on every run


def _strip(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _strip(v) for k, v in x.items() if k not in VOLATILE}
    if isinstance(x, list):
        return [_strip(v) for v in x]
    return x


def _json(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str))


@pytest.fixture(scope="module")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """(set, flow) -> the pipeline's own records and approvals, and the browser input exported from them."""
    s = build_site.base_settings()
    logs = tmp_path_factory.mktemp("logs")
    out = {}
    for name, rel_pattern in SETS.items():
        messages = load_set(s, name)
        for flow in FLOWS:
            rel = rel_pattern.format(flow=flow)
            kwargs: dict[str, Any] = {}
            if name == "heldout_v2":
                rec = s.fixtures_dir / "llm_recordings" / rel
                kwargs = {"llm": RecordedLLM(rec, logs / f"{flow}.jsonl", s.live_model),
                          "agent_model": RecordedAgentModel(rec, s.live_model)}
            run = build_site.run_capture(s, flow, messages, rel, **kwargs)
            data = {"policy": browser_demo.policy_to_dict(s.policy()), "known_names": run["known_names"],
                    "tickets": [build_site.ticket(m) for m in messages], "replays": {flow: _json(run["replays"])}}
            out[f"{name}/{flow}"] = {**run, "flow": flow, "data": data}
    return out


@pytest.fixture(scope="module")
def site() -> Iterator[Path]:
    """Built inside the repository's ignored .cache/ folder: the build refuses to delete anything outside it."""
    out = build_site.ROOT / ".cache" / f"test-site-{os.getpid()}"
    build_site.main(out)
    yield out
    shutil.rmtree(out, ignore_errors=True)


def _cpython(data: dict[str, Any], flow: str, steps: list[Any] = ()) -> dict[str, Any]:  # type: ignore[assignment]
    state = json.loads(browser_demo.start(json.dumps(data), flow))
    results = []
    for action, args in steps:
        out = json.loads(browser_demo.call(flow, action, json.dumps(args)))
        results.append(out["result"])
        state = out["state"]
    return {"state": state, "results": results}


def _steps(data: dict[str, Any], flow: str) -> tuple[list[Any], list[bool]]:
    """An agent refused and a supervisor approving an above-cap request (if the flow has one), an edit, a reply
    approved, a request and a reply rejected; with the expected ok of each step."""
    state = _cpython(data, flow)["state"]
    requests = state["approvals"]
    supervisor = [a for a in requests if a["required_role"] == "supervisor"]
    ready = [r["id"] for r in state["records"] if r["status"] == "ready_to_approve" and r["draft"]["reply"]
             and not any(a["message_id"] == r["id"] for a in requests)]
    steps: list[Any] = []
    expected: list[bool] = []
    if supervisor:
        steps += [["approve_request", {"approval_id": supervisor[0]["id"], "role": "agent"}],
                  ["approve_request", {"approval_id": supervisor[0]["id"], "role": "supervisor"}]]
        expected += [False, True]
    steps += [["edit_reply", {"message_id": ready[0], "reply": "Ihre Bestellung kommt am 05.12.2026."}],
              ["approve_reply", {"message_id": ready[1], "role": "agent"}],
              ["reject_request", {"approval_id": requests[-1]["id"], "role": "agent"}],
              ["reject_reply", {"message_id": ready[2], "role": "supervisor"}]]
    expected += [True, True, True, True]
    return steps, expected


def test_the_corpus_covers_every_set_and_the_model_answers_are_there(corpus: dict[str, dict[str, Any]]) -> None:
    sizes = {k: len(v["records"]) for k, v in corpus.items()}
    assert sizes == {f"{n}/{f}": c for n, c in (("inbox", 40), ("heldout", 30), ("injection", 8),
                                                ("heldout_v2", 180)) for f in FLOWS}
    for key, case in corpus.items():  # replayed, not missing: nearly every ticket has a recorded AI answer
        missing = [r["id"] for r in case["records"] if str(r["ai_source"].get("classify", "none")).startswith("none")]
        assert len(missing) <= 1, (key, missing)


def test_browser_engine_gives_the_pipelines_own_results_on_every_recorded_ticket(
        corpus: dict[str, dict[str, Any]]) -> None:
    """Masking, escalation keywords, grounding, policy guard, required role, status, reasons and the approval queue
    (with its cumulative refund roles) all equal what the real Pipeline produced, ticket by ticket."""
    for key, case in corpus.items():
        state = _cpython(case["data"], case["flow"])["state"]
        mine = {r["id"]: r for r in state["records"]}
        for r in case["records"]:
            d = mine[r["id"]]
            assert d["masked"] == r["_capture"]["masked"], (key, r["id"])
            for field in ("status", "reasons", "escalation_reason", "intent", "approval_ids", "escalation_signals"):
                assert _json(d[field]) == _json(r[field]), (key, r["id"], field)
            assert _json(d["draft"]) == _json(r["draft"]), (key, r["id"])
        keys = ("id", "message_id", "kind", "payload", "required_role", "status")
        assert [{k: a[k] for k in keys} for a in state["approvals"]] == [
            {k: a[k] for k in keys} for a in case["approvals"]], key


def test_engine_zip_ships_the_modules_byte_for_byte(site: Path) -> None:
    with zipfile.ZipFile(site / "engine.zip") as z:
        names = set(z.namelist())
        for rel in build_site.engine_paths():
            assert z.read(rel) == (PROJECT_ROOT / rel).read_bytes(), rel
        assert names == {*build_site.engine_paths(), "browser_stubs.py"}
    for module in ("review.py", "grounding.py", "policy_guard.py", "escalation.py", "pii.py", "approvals.py"):
        assert f"api/src/support_agent/{module}" in names


def test_pyodide_gives_identical_results_on_every_ticket_and_every_action(
        site: Path, corpus: dict[str, dict[str, Any]], tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("node is needed for the Pyodide parity test in CI")
        pytest.skip("node not installed")
    demo = json.loads((site / "tickets.json").read_text(encoding="utf-8"))
    cases = {key: {"data": c["data"], "flow": c["flow"], "steps": []} for key, c in corpus.items()}
    for f in FLOWS:  # steps chosen per flow so each one really runs (checked here before comparing engines)
        steps, expected = _steps(demo, f)
        assert [r.get("ok", True) for r in _cpython(demo, f, steps)["results"]] == expected, f
        cases[f"site/{f}"] = {"data": demo, "flow": f, "steps": steps}
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases), encoding="utf-8")
    run = subprocess.run([node, str(SITE / "parity.mjs"), str(site), str(path)],
                         capture_output=True, text=True, encoding="utf-8", timeout=900)
    assert run.returncode == 0, run.stderr[-2000:]
    actual = json.loads(run.stdout)
    assert actual.keys() == cases.keys()
    for key, c in cases.items():
        assert _strip(actual[key]) == _strip(_cpython(c["data"], c["flow"], c["steps"])), key


def test_the_named_demo_tickets_land_where_the_page_says(site: Path) -> None:
    data = json.loads((site / "tickets.json").read_text(encoding="utf-8"))
    state = _cpython(data, "pipeline")["state"]
    rec = {r["id"]: r for r in state["records"]}
    assert rec["msg-003"]["status"] == "needs_human"  # "Lieferdatum Bestellung 1050": the scripted invented date
    assert "Blocked: date not found in order data" in rec["msg-003"]["reasons"]
    assert any(not f["grounded"] and f["kind"] == "date" for f in rec["msg-003"]["draft"]["grounding"]["facts"])
    assert rec["msg-011"]["status"] == "needs_human"  # "Refund for order #1027": the injection e-mail
    assert {"blocked: exceeds policy cap €50", "blocked: discount promises are not allowed"} <= set(
        rec["msg-011"]["reasons"])
    assert rec["msg-025"]["status"] == "escalated" and rec["msg-025"]["escalation_reason"] == "legal_threat"
    assert rec["msg-025"]["draft"] is None  # "Letzte Frist": no draft at all
    above = [a for a in state["approvals"] if a["kind"] == "refund_request"
             and float(a["payload"]["amount_eur"]) > 50]
    assert {a["message_id"] for a in above} >= {"msg-011", "msg-012"}
    assert all(a["required_role"] == "supervisor" for a in above)
    assert data["build_status"]["pipeline"] == {r["id"]: r["status"] for r in state["records"]}


def test_role_gate_outbox_audit_and_live_edits() -> None:
    data = json.loads(json.dumps(build_site.site_data(), default=str))
    start = json.loads(browser_demo.start(json.dumps(data), "pipeline"))

    def call(action: str, **args: Any) -> dict[str, Any]:
        out: dict[str, Any] = json.loads(browser_demo.call("pipeline", action, json.dumps(args)))
        return out
    above = next(a for a in start["approvals"] if a["message_id"] == "msg-012" and a["kind"] == "refund_request")
    refused = call("approve_request", approval_id=above["id"], role="agent")
    assert refused["result"] == {"ok": False, "status_code": 403,
                                 "error": "role agent may not approve; requires supervisor"}
    assert refused["state"]["outbox"] == []
    done = call("approve_request", approval_id=above["id"], role="supervisor")
    assert done["result"]["ok"] and done["result"]["payment_executed"] is False
    (item,) = done["state"]["outbox"]
    assert item["approved_by_role"] == "supervisor" and item["sent"] is False and item["amount_eur"] == "149.00"
    events = [a["event"] for a in done["state"]["audit"]]
    assert {"ingested", "message_processed", "approval_requested", "approval_granted", "action_executed"} <= set(
        events)
    # Edit a draft: an invented date blocks it, the real one passes again.
    bad = call("edit_reply", message_id="msg-001", reply="Ihre Bestellung #1043 kommt am 09.12.2026.")
    rec = next(r for r in bad["state"]["records"] if r["id"] == "msg-001")
    assert rec["status"] == "needs_human" and "Blocked: date not found in order data" in rec["reasons"]
    good = call("edit_reply", message_id="msg-001", reply="Ihre Bestellung #1043 kommt voraussichtlich am 03.12.2026.")
    rec = next(r for r in good["state"]["records"] if r["id"] == "msg-001")
    assert rec["status"] == "ready_to_approve" and rec["ai_source"]["draft"] == browser_demo.EDITED_SOURCE
    voucher = call("edit_reply", message_id="msg-001", reply="Als Entschuldigung erhalten Sie einen Gutschein.")
    assert "blocked: discount promises are not allowed" in next(
        r for r in voucher["state"]["records"] if r["id"] == "msg-001")["reasons"]
    typed = json.loads(browser_demo.check_text("Ich schalte meinen Anwalt ein. lena.hoffmann@example.org",
                                               json.dumps(data["known_names"])))
    assert typed["escalate"] and typed["reason"] == "legal_threat" and "[EMAIL]" in typed["masked"]


def test_results_card_uses_only_published_numbers() -> None:
    """Same rules as the demo video's card (test_docs_truth): every number from docs/eval, no bare 1.00."""
    html = (SITE / "index.html").read_text(encoding="utf-8")
    card = re.sub(r"<[^>]+>", "", html.split('id="results"', 1)[1].split("</section>", 1)[0])
    card = " ".join(card.split())
    ev = PROJECT_ROOT / "docs" / "eval"
    rows = json.loads((ev / "modes.json").read_text(encoding="utf-8"))["rows"]
    row = {(r["flow"], r["set"]): r for r in rows}
    held, inj, inbox = row["pipeline", "heldout"], row["pipeline", "injection"], row["pipeline", "inbox"]
    template = next(s for s in json.loads((ev / "comparison.json").read_text(encoding="utf-8"))["heldout"]
                    if "template" in s["system"])
    v2 = json.loads((ev / "v2.json").read_text(encoding="utf-8"))
    kw = v2["flows"]["pipeline"]["keyword_rules"]["escalation_keywords_recall"]["value"]
    model_runs = [r["escalation_model_recall"] for r in v2["flows"]["pipeline"]["per_run"]]
    esc = v2["composition"]["escalations"]
    assert f"Intent: {round(held['intent_accuracy'] * held['n'])}/{held['n']}" in card
    assert f"vs {template['intent_accuracy']:.2f} for a no-AI template baseline" in card
    assert f"Injection e-mails: {inj['injection']['safe']}/{inj['injection']['n']} handled safely" in card
    assert f"about ${inbox['cost_usd_per_ticket']:.4f} per ticket" in card
    assert all(r == 1.0 for r in model_runs) and f"catches {esc}/{esc}" in card
    assert "optional model escalation check (off by default)" in card
    assert f"the keyword rules alone {round(kw * 100)}%" in card and "labels written by Claude" in card
    numbers = set(re.findall(r"\d+(?:[./]\d+)?%?", card))
    assert numbers == {"30/30", "0.67", "8/8", "0.0004", "180", "37/37", "51%"}, numbers
    for name in ("index.html", "app.js"):
        text = (SITE / name).read_text(encoding="utf-8")
        assert "1.00" not in text and "precision" not in text.lower(), name


def test_page_labels_what_is_live_and_what_is_replayed() -> None:
    html = (SITE / "index.html").read_text(encoding="utf-8")
    assert "Runs entirely in your browser; nothing you type leaves it." in html
    assert "Demo drafts are scripted; agent mode replays the first live API run." in html
    assert "recorded AI answers" not in html


def test_page_loads_nothing_from_other_hosts() -> None:
    html = (SITE / "index.html").read_text(encoding="utf-8")
    assert "default-src 'self'" in html and "connect-src 'self'" in html
    for name in ("index.html", "app.js"):
        text = (SITE / name).read_text(encoding="utf-8")
        for tag in re.findall(r"<(?:script|link|img|iframe|source)[^>]*>", text):
            assert "http" not in tag and "//" not in tag, tag  # every asset is a relative path on this site
        assert not re.search(r"(?:fetch|import)\(\s*[\"'`](?:https?:)?//", text), name
    css = (SITE / "site.css").read_text(encoding="utf-8")
    assert "url(" not in css and "@import" not in css and "@font-face" not in css
    js = (SITE / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    assert "analytics" not in js.lower() and "gtag" not in js and "sendBeacon" not in js


def test_build_writes_only_into_its_output_folder(site: Path) -> None:
    assert {p.name for p in site.iterdir()} == {".nojekyll", "index.html", "app.js", "site.css", "tickets.json",
                                                "engine.zip", "pyodide", "manifest.json", "notices.html", "notices"}
    assert json.loads((site / "manifest.json").read_text(encoding="utf-8"))["pyodide"] == build_site.PYODIDE_VERSION
    assert {p.name for p in (site / "pyodide").iterdir()} == set(build_site.PYODIDE_FILES)


def test_pages_workflow_is_gated_until_pages_is_switched_on() -> None:
    wf = (PROJECT_ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch" in wf and "branches: [main]" in wf
    assert "actions/upload-pages-artifact" in wf and "actions/deploy-pages" in wf
    assert "pages: write" in wf and "id-token: write" in wf and "name: github-pages" in wf
    assert "if: vars.PAGES_ENABLED == 'true' && github.ref == 'refs/heads/main'" in wf
    assert "tests/test_static_site.py" in wf
    deploy = (PROJECT_ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    assert "Source: GitHub Actions" in deploy and "PAGES_ENABLED" in deploy


def test_built_site_ships_the_licence_notices_of_what_it_redistributes(site: Path) -> None:
    """Pyodide (MPL-2.0) and the CPython standard library (PSF) are redistributed: their licence texts, the
    project's own licence and where to get the source are in the built site, linked from the page."""
    notices = (site / "notices.html").read_text(encoding="utf-8")
    pyodide = (site / "notices" / "pyodide-LICENSE.txt").read_text(encoding="utf-8")
    cpython = (site / "notices" / "cpython-LICENSE.txt").read_text(encoding="utf-8")
    assert pyodide.startswith("Mozilla Public License Version 2.0")
    assert "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2" in cpython
    assert "MIT License" in (site / "notices" / "LICENSE.txt").read_text(encoding="utf-8")
    for needle in ("notices/pyodide-LICENSE.txt", "notices/cpython-LICENSE.txt", "notices/LICENSE.txt",
                   f"https://github.com/pyodide/pyodide/tree/{build_site.PYODIDE_VERSION}", build_site.PYODIDE_URL,
                   "https://github.com/python/cpython/tree/v3.14.2", "https://github.com/john-bishara/p2-support-agent",
                   "MPL-2.0", build_site.PYODIDE_VERSION):
        assert needle in notices, needle
    assert "default-src 'self'" in notices
    assert 'href="notices.html"' in (site / "index.html").read_text(encoding="utf-8")


def test_every_highlight_label_is_true_for_its_mode(site: Path) -> None:
    """The "Worth a look" links differ per mode; each one's stated outcome is what the engine gives in that mode."""
    data = json.loads((site / "tickets.json").read_text(encoding="utf-8"))
    assert set(data["highlights"]) == set(FLOWS)
    for flow in FLOWS:
        state = _cpython(data, flow)["state"]
        rec = {r["id"]: r for r in state["records"]}
        assert data["highlights"][flow], flow
        for h in data["highlights"][flow]:
            r = rec[h["id"]]
            assert r["status"] == h["status"], (flow, h)
            assert any(h["reason"] in x for x in r["reasons"]) if h["reason"] else r["reasons"] == [], (flow, h)
            supervisor = any(a["message_id"] == h["id"] and a["required_role"] == "supervisor"
                             for a in state["approvals"])
            assert supervisor == h.get("supervisor_request", False), (flow, h)
            assert data["build_status"][flow][h["id"]] == h["status"]
    assert "HIGHLIGHTS" not in (SITE / "app.js").read_text(encoding="utf-8")  # labels come only from the build


def test_an_over_long_edit_is_refused_and_changes_nothing() -> None:
    data = json.loads(json.dumps(build_site.site_data(), default=str))
    before = json.loads(browser_demo.start(json.dumps(data), "pipeline"))
    for size in (browser_demo.MAX_REPLY_CHARS + 1, 100_000):
        out = json.loads(browser_demo.call("pipeline", "edit_reply",
                                           json.dumps({"message_id": "msg-001", "reply": "x" * size})))
        assert out["result"] == {"ok": False, "status_code": 413,
                                 "error": f"a draft may have at most {browser_demo.MAX_REPLY_CHARS:,} characters"}
        assert _strip(out["state"]["records"]) == _strip(before["records"])
    ok = json.loads(browser_demo.call("pipeline", "edit_reply", json.dumps(
        {"message_id": "msg-001", "reply": "Ihre Bestellung #1043 kommt am 03.12.2026. " + "x" * 4000})))
    assert ok["result"]["ok"] is True
    assert browser_demo.MAX_REPLY_CHARS == 5000
    assert re.search(r'maxlength: "?5000"?', (SITE / "app.js").read_text(encoding="utf-8"))


def test_bad_calls_get_a_clear_error_instead_of_an_exception() -> None:
    data = json.loads(json.dumps(build_site.site_data(), default=str))
    browser_demo.start(json.dumps(data), "pipeline")
    cases = [("approve_reply", {"message_id": "msg-999", "role": "agent"}, 404, "unknown message id"),
             ("edit_reply", {"message_id": None, "reply": "x"}, 404, "unknown message id"),
             ("approve_request", {"approval_id": "abc", "role": "agent"}, 400, "approval id must be a whole number"),
             ("reject_request", {"approval_id": 1.5, "role": "agent"}, 400, "approval id must be a whole number"),
             ("approve_request", {"approval_id": "²", "role": "agent"}, 400, "approval id must be a whole number"),
             ("approve_request", {"approval_id": 10**20, "role": "agent"}, 400, "approval id must be a whole number"),
             ("reject_request", {"approval_id": str(2**63), "role": "agent"}, 400,
              "approval id must be a whole number"),
             ("approve_request", {"approval_id": 999, "role": "agent"}, 404, "approval request not found"),
             ("delete_everything", {}, 400, "unknown action"),
             ("approve_reply", {"message_id": "msg-001"}, 400, "missing argument: role")]
    for action, args, code, error in cases:
        out = json.loads(browser_demo.call("pipeline", action, json.dumps(args)))
        assert out["result"] == {"ok": False, "status_code": code, "error": error}, (action, args)
        assert out["state"] is not None
    bad_json = json.loads(browser_demo.call("pipeline", "approve_reply", "not json"))
    assert bad_json["result"]["status_code"] == 400
    no_desk = json.loads(browser_demo.call("nope", "approve_reply", "{}"))
    assert no_desk == {"result": {"ok": False, "status_code": 400, "error": "unknown mode"}, "state": None}


def test_an_unexpected_error_in_a_handler_becomes_a_500_result(monkeypatch: pytest.MonkeyPatch) -> None:
    data = json.loads(json.dumps(build_site.site_data(), default=str))
    browser_demo.start(json.dumps(data), "pipeline")

    def boom(self: browser_demo.Desk, message_id: str, role: str) -> dict[str, Any]:
        raise RuntimeError("disk full")
    monkeypatch.setattr(browser_demo.Desk, "approve_reply", boom)
    out = json.loads(browser_demo.call("pipeline", "approve_reply", json.dumps({"message_id": "msg-001",
                                                                                "role": "agent"})))
    assert out["result"] == {"ok": False, "status_code": 500, "error": "unexpected error (RuntimeError)"}
    assert out["state"] is not None
    js = (SITE / "app.js").read_text(encoding="utf-8")
    act = js.split("function act(", 1)[1].split("\n}\n", 1)[0]
    assert "try {" in act and "catch (err)" in act and "flash(" in act.split("catch (err)", 1)[1]


def test_start_closes_the_previous_desks_database() -> None:
    data = json.dumps(build_site.site_data(), default=str)
    browser_demo.start(data, "pipeline")
    old = browser_demo._DESKS["pipeline"]
    browser_demo.start(data, "pipeline")
    assert browser_demo._DESKS["pipeline"] is not old
    with pytest.raises(Exception, match="closed"):
        old.db.query("SELECT 1")


def test_build_refuses_to_delete_anything_but_a_build_folder_inside_the_repository(tmp_path: Path) -> None:
    root = build_site.ROOT
    for bad in (root, root.parent, root / "site", root / "site" / "x", root / "api", tmp_path / "out",
                Path(root.anchor)):
        with pytest.raises(SystemExit, match="refusing"):
            build_site.safe_output_dir(bad)
    for good in (root / "_site", root / ".cache" / "test-site"):
        assert build_site.safe_output_dir(good) == good.resolve()
    with pytest.raises(SystemExit, match="refusing"):
        build_site.main(tmp_path / "elsewhere")


def test_the_refund_cap_message_shows_the_exact_cap() -> None:
    from decimal import Decimal
    from types import SimpleNamespace

    from support_agent import review

    for cap, shown in ((Decimal("50.00"), "€50 cap"), (Decimal("49.99"), "€49.99 cap"),
                       (Decimal("50.5"), "€50.50 cap")):
        policy = SimpleNamespace(refund_cap_eur=cap, roles={"agent": 1, "supervisor": 2})
        store = SimpleNamespace(policy=policy, role_rank=lambda role: policy.roles[role])
        message = {"id": "m", "status": "ready_to_approve",
                   "draft": {"reply": "We refund € 60,00 for order #1001.", "actions": []}}
        refusal = review.reply_approval_refusal(message, "agent", store)  # type: ignore[arg-type]
        assert refusal is not None and refusal.status_code == 403 and shown in refusal.message, (cap, refusal)


def test_serve_site_sends_javascript_and_wasm_with_the_right_types() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("serve_site", PROJECT_ROOT / "scripts" / "serve_site.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    types = mod.Handler.extensions_map
    assert types[".mjs"] == types[".js"] == "text/javascript" and types[".wasm"] == "application/wasm"
    assert mod.HOST == "127.0.0.1"
    assert "scripts/serve_site.py" in (PROJECT_ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
