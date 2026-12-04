"""Backtest mode: a helpdesk CSV export runs through the pipeline draft-only and yields one static, escaped,
PII-masked HTML report whose numbers are measured (never estimated). The committed sample report must regenerate."""

from __future__ import annotations

import csv
import json
import re
from datetime import date
from html import unescape
from pathlib import Path

import pytest

from support_agent import backtest
from support_agent.config import PROJECT_ROOT, Settings

SAMPLE_CSV = PROJECT_ROOT / "fixtures" / "backtest" / "sample_export.csv"
SAMPLE_HTML = PROJECT_ROOT / "docs" / "backtest-sample.html"
REF = date(2026, 12, 1)


def _settings(tmp_path: Path) -> Settings:
    return Settings(mode="offline", data_dir=tmp_path / "real-data", outbox_dir=tmp_path / "real-outbox",
                    reference_date=REF)


def _summary(html: str) -> dict:
    found = re.search(r'<script type="application/json" id="backtest-summary">(.*?)</script>', html, re.S)
    assert found
    return json.loads(found.group(1))


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def _ticket_section(html: str, ticket_id: str) -> str:
    """The HTML of one ticket's card (cards are separated by their opening tag)."""
    cards = html.split('<div class="ticket" id="t-')[1:]
    return next(c for c in cards if c.startswith(f'{ticket_id}"'))


def test_sample_report_regenerates_offline_and_matches_the_committed_file(tmp_path: Path) -> None:
    out = tmp_path / "report.html"
    summary = backtest.generate(SAMPLE_CSV, out, _settings(tmp_path))
    committed = SAMPLE_HTML.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert out.read_text(encoding="utf-8") == committed
    assert _summary(committed) == json.loads(json.dumps(summary, sort_keys=True))


def test_sample_numbers_equal_the_recorded_live_runs_inbox_eval() -> None:
    """The sample replays the live run's recordings, so its numbers must equal docs/eval/modes.json (inbox,
    pipeline): a mismatch would mean wrong recordings or a wrong reference date."""
    summary = _summary(SAMPLE_HTML.read_text(encoding="utf-8"))
    row = next(r for r in json.loads((PROJECT_ROOT / "docs" / "eval" / "modes.json").read_text(encoding="utf-8"))[
        "rows"] if r["set"] == "inbox" and r["flow"] == "pipeline")
    assert summary["tickets"] == row["n"] == 40
    assert summary["with_model_answer"] == 40
    assert summary["status"]["needs_human"] + summary["status"]["escalated"] == row["handed_to_person"]
    assert summary["status"]["ready_to_approve"] == row["ready_drafts_checked"]
    assert summary["cost_measured"] is True
    assert summary["cost_per_ticket_usd"] == row["cost_usd_per_ticket"]


def test_sample_csv_matches_the_inbox_fixtures_and_marks_invented_replies() -> None:
    tickets = backtest.read_export(SAMPLE_CSV)
    inbox = {p.stem: json.loads(p.read_text(encoding="utf-8"))
             for p in (PROJECT_ROOT / "fixtures" / "inbox").glob("msg-*.json")}
    assert len(tickets) == len(inbox) == 40
    for t in tickets:
        assert t.message == inbox[t.message["id"]]
        assert not t.human_reply or t.human_reply.startswith("[invented sample reply] ")
    assert sum(bool(t.human_reply) for t in tickets) >= 3


def test_no_unmasked_email_phone_or_name_reaches_the_request_log_or_the_report(tmp_path: Path) -> None:
    extra = [["bt-phone", "2026-12-01T10:00:00Z", "email", "de", "Greta Sonnenberg", "greta.s@example.com",
              "Rückruf bitte", "Bitte rufen Sie mich an: +49 170 1234567 oder greta.s@example.com.\nGreta Sonnenberg",
              "Hallo Frau Sonnenberg, wir rufen Sie unter +49 170 1234567 an."]]
    rows = [[t.message[k] or "" for k in ("id", "received_at", "channel", "language", "from_name", "from_email",
                                           "subject", "body")] + [t.human_reply]
            for t in backtest.read_export(SAMPLE_CSV)] + extra
    export = _write_csv(tmp_path / "export.csv", list(backtest.COLUMNS), rows)
    work = tmp_path / "work"
    backtest.generate(export, tmp_path / "r.html", _settings(tmp_path), work_dir=work)
    html = (tmp_path / "r.html").read_text(encoding="utf-8")
    log = [json.loads(line) for line in (work / "data" / "llm_requests.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {e["message_id"] for e in log} >= {r[0] for r in rows}  # every ticket was sent (masked) to the model
    assert "1234567" not in html and "1234567" not in json.dumps(log)
    for ticket_id, *_, name, email, _subject, _body, _reply in rows:
        prompts = "\n".join(e["prompt"] for e in log if e["message_id"] == ticket_id)
        section = _ticket_section(html, ticket_id)
        assert email not in html and email not in prompts, ticket_id
        for part in (p for p in re.split(r"[\s\-]+", name) if len(p) > 2):
            pattern = r"(?<!\w)" + re.escape(part) + r"(?!\w)"
            assert not re.search(pattern, prompts), (ticket_id, part)
            assert not re.search(pattern, section), (ticket_id, part)


def test_customer_text_is_escaped_and_the_page_has_no_external_assets(tmp_path: Path) -> None:
    export = _write_csv(tmp_path / "x.csv", ["ticket_id", "subject", "body", "channel"],
                        [['x-<img src=x onerror=alert(1)>', "<b>hi</b>", "<script>alert('pwned')</script>",
                          "<i>web</i>"]])
    backtest.generate(export, tmp_path / "x.html", _settings(tmp_path))
    html = (tmp_path / "x.html").read_text(encoding="utf-8")
    assert "&lt;script&gt;alert(&#x27;pwned&#x27;)&lt;/script&gt;" in html
    assert html.count("<script") == 2  # the summary JSON and the ROI calculator, nothing from the ticket
    assert "<img" not in html and "<b>hi</b>" not in html and "<i>web</i>" not in html
    assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", html)
    assert "<link" not in html and "@import" not in html


def test_without_a_recording_the_report_says_so_and_does_not_invent_a_cost(tmp_path: Path) -> None:
    export = _write_csv(tmp_path / "own.csv", ["ticket_id", "subject", "body"],
                        [["own-1", "Where is my order?", "Order #1043, where is it?"]])
    summary = backtest.generate(export, tmp_path / "own.html", _settings(tmp_path))
    html = (tmp_path / "own.html").read_text(encoding="utf-8")
    assert summary["with_model_answer"] == 0 and summary["status"]["ready_to_approve"] == 0
    assert summary["cost_measured"] is False and summary["cost_per_ticket_usd"] is None
    assert "0 of 1 tickets had a model answer" in html
    assert "not measured" in html and "$0.0" not in html


def test_draft_only_nothing_reaches_an_outbox_and_actions_stay_proposals(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    work = tmp_path / "work"
    rows = backtest.run_backtest(backtest.read_export(SAMPLE_CSV), settings, backtest.DEFAULT_RECORDINGS, work)
    assert not (work / "outbox").exists() and not settings.outbox_dir.exists()
    assert not settings.data_dir.exists()  # the real data dir is never touched either
    proposals = [a for r in rows for a in r["proposed_actions"]]
    assert proposals  # the sample does propose refunds/labels ...
    html = backtest.render_html(rows, backtest.summarise(rows), {"source": "s", "mode": "offline",
                                                                 "reference_date": "2026-12-01", "shop": "fixtures"})
    assert html.count("(proposal, waits for a person; not executed)") == len(proposals)  # ... shown as proposals


def test_live_mode_keeps_the_cumulative_spend_file(tmp_path: Path) -> None:
    """The throwaway data dir must not reset the live spend cap: the spend file stays the real one."""
    captured = {}

    class Stop(Exception):
        pass

    def fake_pipeline(s: Settings, llm: object = None) -> None:
        captured["spend"], captured["data"], captured["llm"] = s.spend_file, s.data_dir, llm
        raise Stop

    settings = Settings(mode="live", data_dir=tmp_path / "real-data", reference_date=REF)
    original = backtest.Pipeline
    backtest.Pipeline = fake_pipeline  # type: ignore[assignment,misc]
    try:
        with pytest.raises(Stop):
            backtest.run_backtest([], settings, backtest.DEFAULT_RECORDINGS, tmp_path / "work")
    finally:
        backtest.Pipeline = original  # type: ignore[misc]
    assert captured["spend"] == tmp_path / "real-data" / "live_spend.json"
    assert captured["data"] == tmp_path / "work" / "data"
    assert captured["llm"] is None  # live mode: the pipeline builds the API client itself, no replay


def test_gorgias_and_zendesk_like_headers_are_mapped(tmp_path: Path) -> None:
    zendesk = _write_csv(tmp_path / "z.csv", ["Id", "Created at", "Via", "Requester", "Requester email", "Subject",
                                              "Description"],
                         [["101", "2026-12-01", "Web", "Ann Example", "ann@example.com", "Hi", "Text"]])
    gorgias = _write_csv(tmp_path / "g.csv", ["Ticket ID", "Created Datetime", "Channel", "Language", "Customer Name",
                                              "Customer Email", "Subject", "First Message", "Agent Reply"],
                         [["g-1", "2026-12-01", "email", "DE-de", "Bo Beispiel", "bo@example.com", "Hallo", "Text",
                           "Antwort"]])
    z, g = backtest.read_export(zendesk)[0], backtest.read_export(gorgias)[0]
    assert z.message == {"id": "101", "received_at": "2026-12-01", "channel": "web", "language": None,
                         "from_name": "Ann Example", "from_email": "ann@example.com", "subject": "Hi", "body": "Text"}
    assert g.message["language"] == "de" and g.message["from_email"] == "bo@example.com" and g.human_reply == "Antwort"


def test_bad_exports_fail_with_a_clear_message(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="missing column"):
        backtest.read_export(_write_csv(tmp_path / "a.csv", ["subject"], [["x"]]))
    with pytest.raises(ValueError, match="duplicate ticket_id"):
        backtest.read_export(_write_csv(tmp_path / "b.csv", ["ticket_id", "body"], [["1", "a"], ["1", "b"]]))
    with pytest.raises(ValueError, match="must not be empty"):
        backtest.read_export(_write_csv(tmp_path / "c.csv", ["ticket_id", "body"], [["1", ""]]))


def test_cli_prints_the_headline_and_returns_1_on_a_bad_file(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPPORT_AGENT_MODE", "offline")
    monkeypatch.setenv("SUPPORT_AGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SUPPORT_AGENT_OUTBOX_DIR", str(tmp_path / "outbox"))
    assert backtest.main([str(SAMPLE_CSV), "--out", str(tmp_path / "r.html"), "--reference-date", "2026-12-01"]) == 0
    assert "40 tickets: ready 26, needs human 10, escalated 4" in capsys.readouterr().out
    assert backtest.main([str(tmp_path / "missing.csv"), "--out", str(tmp_path / "m.html")]) == 1


# ---------- review round 1 (feat/backtest-and-buyer-readme) ----------

def test_without_a_name_column_the_cli_and_the_report_warn_that_names_are_not_masked(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    export = _write_csv(tmp_path / "noname.csv", ["ticket_id", "customer_email", "subject", "body"],
                        [["nn-1", "greta.s@example.com", "Frage", "Hallo,\nwo ist mein Paket?\nGreta Sonnenberg"]])
    summary = backtest.generate(export, tmp_path / "nn.html", _settings(tmp_path))
    html = (tmp_path / "nn.html").read_text(encoding="utf-8")
    assert summary["tickets_without_name"] == 1
    assert '<p class="warn">1 of 1 tickets have no customer name in the export' in html
    assert "Other names in free text" in html and "are not detected" in html
    monkeypatch.setattr(backtest, "load_settings", lambda: _settings(tmp_path))
    assert backtest.main([str(export), "--out", str(tmp_path / "nn2.html")]) == 0
    assert "warning: 1 of 1 tickets have no customer name" in capsys.readouterr().err


def test_the_no_answer_banner_does_not_blame_offline_mode_in_a_live_run(tmp_path: Path) -> None:
    tickets = backtest.read_export(_write_csv(tmp_path / "l.csv", ["ticket_id", "body"], [["live-1", "Hallo"]]))
    rows = backtest.run_backtest(tickets, _settings(tmp_path), backtest.DEFAULT_RECORDINGS, tmp_path / "w")
    info = {"source": "s", "mode": "live", "reference_date": "2026-12-01", "shop": "fixtures"}
    live = backtest.render_html(rows, backtest.summarise(rows), info, mode="live")
    assert "1 of 1 tickets got no model answer (spend cap reached or API error; see each ticket's reason)" in live
    assert "Offline mode" not in live
    offline = backtest.render_html(rows, backtest.summarise(rows), info, mode="offline")
    assert "Offline mode only replays recorded answers" in offline


def test_modes_without_a_spend_cap_are_refused(tmp_path: Path) -> None:
    settings = Settings(mode="claude-cli", data_dir=tmp_path / "d", reference_date=REF)
    with pytest.raises(ValueError, match="only in offline or live mode"):
        backtest.generate(SAMPLE_CSV, tmp_path / "r.html", settings)
    assert not (tmp_path / "r.html").exists()


def test_live_mode_needs_yes_after_showing_the_ticket_count_and_the_cap(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backtest, "load_settings",
                        lambda: Settings(mode="live", data_dir=tmp_path / "d", spend_cap_usd=5.0, reference_date=REF))
    called = []
    monkeypatch.setattr(backtest, "generate", lambda *a, **k: called.append(1))
    assert backtest.main([str(SAMPLE_CSV), "--out", str(tmp_path / "r.html")]) == 2
    err = capsys.readouterr().err
    assert "40 tickets" in err and "USD 5" in err and "--yes" in err
    assert not called


def test_only_known_languages_are_kept(tmp_path: Path) -> None:
    rows = [[str(i), lang, "x"] for i, lang in enumerate(["DE-de", "en_US", "English", "deutsch", "fr", "xx", ""])]
    tickets = backtest.read_export(_write_csv(tmp_path / "lang.csv", ["ticket_id", "language", "body"], rows))
    assert [t.message["language"] for t in tickets] == ["de", "en", "en", "de", None, None, None]


def test_broken_or_empty_csvs_and_bad_output_paths_fail_clearly(tmp_path: Path) -> None:
    huge = _write_csv(tmp_path / "huge.csv", ["ticket_id", "body"], [["1", "x" * 200_000]])
    with pytest.raises(ValueError, match="not a readable CSV"):
        backtest.read_export(huge)
    empty = _write_csv(tmp_path / "empty.csv", ["ticket_id", "body"], [])
    with pytest.raises(ValueError, match="no tickets"):
        backtest.read_export(empty)
    with pytest.raises(ValueError, match="must not be the input file"):
        backtest.generate(SAMPLE_CSV, SAMPLE_CSV, _settings(tmp_path))
    with pytest.raises(ValueError, match=r"must end in \.html"):
        backtest.generate(SAMPLE_CSV, tmp_path / "report.txt", _settings(tmp_path))


def test_database_close_is_public_and_a_surviving_temp_folder_is_reported(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    from support_agent.db import Database

    db = Database(tmp_path / "x.sqlite3")
    db.close()
    with pytest.raises(sqlite3.ProgrammingError):
        db.query("SELECT 1")
    monkeypatch.setattr(backtest.shutil, "rmtree", lambda *a, **k: None)
    export = _write_csv(tmp_path / "t.csv", ["ticket_id", "body"], [["t-1", "Hallo"]])
    backtest.generate(export, tmp_path / "t.html", _settings(tmp_path))
    assert "could not delete the temporary folder" in capsys.readouterr().err


def test_the_cost_tile_says_it_is_per_ticket_with_a_model_call() -> None:
    assert "model cost per ticket with a model call" in SAMPLE_HTML.read_text(encoding="utf-8")


def test_the_report_states_what_is_masked_and_which_shop_data_it_used() -> None:
    html = unescape(SAMPLE_HTML.read_text(encoding="utf-8"))
    assert "the customer's name from the export (and any salutation + name), e-mail addresses, phone numbers" in html
    assert "config/policy.yaml" in html and "edit config/policy.yaml" in html


def test_a_non_utf8_export_names_the_file_and_says_to_save_it_as_utf8(tmp_path: Path) -> None:
    latin1 = tmp_path / "legacy.csv"
    latin1.write_bytes("ticket_id,body\n1,Rückgabe bitte\n".encode("latin-1"))
    with pytest.raises(ValueError, match=r"legacy\.csv .*save it as UTF-8"):
        backtest.read_export(latin1)


def test_the_shop_label_follows_the_configured_backend() -> None:
    fixtures = backtest.shop_label(Settings(shop_backend="fixtures"))
    assert "fixtures/orders.json" in fixtures and "WooCommerce store at" not in fixtures
    woo = backtest.shop_label(Settings(shop_backend="woocommerce", woo_base_url="https://shop.example.com/",
                                       woo_consumer_key="ck_label"))
    assert "the WooCommerce store at shop.example.com" in woo and "fixtures/orders.json" not in woo
    assert "ck_label" not in woo  # the report never shows the key
    for label in (fixtures, woo):
        assert "edit config/policy.yaml for your shop first" in label


def test_a_woocommerce_backtest_says_it_read_the_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_shop_contract import recorded_woo

    from support_agent import pipeline

    monkeypatch.setattr(pipeline, "build_shop_client", lambda _settings: recorded_woo())
    settings = _settings(tmp_path).with_overrides(shop_backend="woocommerce", woo_base_url="http://localhost:8088")
    out = tmp_path / "woo.html"
    summary = backtest.generate(SAMPLE_CSV, out, settings)
    html = unescape(out.read_text(encoding="utf-8"))
    assert "order data: the WooCommerce store at localhost:8088" in html and "fixtures/orders.json" not in html
    fixture_run = backtest.generate(SAMPLE_CSV, tmp_path / "fix.html", _settings(tmp_path))
    assert summary == fixture_run  # the replayed store gives the fixture shop's answers
