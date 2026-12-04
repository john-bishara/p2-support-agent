"""Backtest: run a helpdesk ticket export (CSV) through the pipeline in draft-only mode and write ONE static HTML
report a shop owner can open in a browser.

    uv run --project api python -m support_agent.backtest <export.csv> [--out report.html] [--recordings <dir>]

- Draft only: the pipeline runs on a throwaway data/outbox directory that is deleted afterwards. Nothing is written to
  the real outbox, no approval is executed, nothing is sent.
- PII is masked before any model call (the pipeline's own masking); the report shows only masked text.
- Mode comes from the settings (SUPPORT_AGENT_MODE): offline replays recordings by ticket id, live calls the API with
  the owner's key (under the usual cumulative spend cap).
- Cost is measured from the API's token usage, or shown as "not measured". It is never estimated.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import date
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import pii
from .config import INTENTS, PROJECT_ROOT, Settings, load_settings
from .llm import RecordedLLM, SpendMeter
from .pipeline import Pipeline

COLUMNS = ("ticket_id", "created_at", "channel", "language", "customer_name", "customer_email", "subject", "body",
           "human_reply")
REQUIRED = ("ticket_id", "body")
# Header names seen in Gorgias- and Zendesk-like exports, normalised (lower case, non-alphanumerics -> "_").
ALIASES = {
    "id": "ticket_id", "ticket": "ticket_id", "ticket_id": "ticket_id", "ticket_number": "ticket_id",
    "created": "created_at", "created_at": "created_at", "created_datetime": "created_at", "date": "created_at",
    "via": "channel", "channel": "channel", "source": "channel",
    "language": "language", "locale": "language", "lang": "language",
    "requester": "customer_name", "requester_name": "customer_name", "customer": "customer_name",
    "customer_name": "customer_name", "name": "customer_name",
    "requester_email": "customer_email", "customer_email": "customer_email", "email": "customer_email",
    "subject": "subject", "title": "subject",
    "body": "body", "description": "body", "message": "body", "first_message": "body", "message_body": "body",
    "human_reply": "human_reply", "agent_reply": "human_reply", "first_reply": "human_reply", "reply": "human_reply",
}
DEFAULT_RECORDINGS = PROJECT_ROOT / "fixtures" / "llm_recordings" / "live" / "pipeline" / "inbox"
STATUS_LABEL = {"ready_to_approve": "Ready to approve", "needs_human": "Needs a human", "escalated": "Escalated"}
# ROI inputs and defaults from docs/EVAL.md ("ROI and its assumptions"); all ESTIMATES except the hourly cost source.
ROI_DEFAULTS = {"tickets": 1000, "share": 0.4, "minutes": 4, "hourly": 45}
MODES = ("offline", "live")  # claude-cli has no spend cap: refused
LANGUAGES = {"de": "de", "deutsch": "de", "german": "de", "en": "en", "english": "en", "englisch": "en"}
MASKED = ("the customer's name from the export (and any salutation + name), e-mail addresses, phone numbers and "
          "IBANs. Other names in free text (for example a staff signature) are not detected")


@dataclass
class Ticket:
    message: dict[str, Any]  # the pipeline's message format (id, received_at, channel, language, from_*, subject, body)
    human_reply: str


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")


def _language(value: str) -> str | None:
    """Only known languages are kept (de, en; also de-DE, en_US, German...); anything else is None."""
    return LANGUAGES.get(re.split(r"[-_ ]", value.strip().lower())[0])


def read_export(path: Path) -> list[Ticket]:
    """Read a ticket export CSV. Columns: see COLUMNS (ticket_id and body are required); known aliases are mapped."""
    try:
        tickets = _read_rows(path)
    except csv.Error as exc:
        raise ValueError(f"{path.name} is not a readable CSV ({exc})") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path.name} is not UTF-8 text (byte {exc.start}): open it in your spreadsheet tool and "
                         "save it as UTF-8 CSV") from exc
    if not tickets:
        raise ValueError(f"{path.name}: no tickets in the export")
    return tickets


def _read_rows(path: Path) -> list[Ticket]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        mapping: dict[str, str] = {}
        for header in reader.fieldnames or []:
            column = ALIASES.get(_norm(header))
            if column and column not in mapping.values():
                mapping[header] = column
        missing = [c for c in REQUIRED if c not in mapping.values()]
        if missing:
            raise ValueError(f"{path.name}: missing column(s) {', '.join(missing)}; expected {', '.join(COLUMNS)}")
        tickets: list[Ticket] = []
        seen: set[str] = set()
        for line, row in enumerate(reader, start=2):
            r = {col: (row.get(h) or "").replace("\r\n", "\n").strip() for h, col in mapping.items()}
            tid = r.get("ticket_id", "")
            if not tid or not r.get("body"):
                raise ValueError(f"{path.name} line {line}: ticket_id and body must not be empty")
            if tid in seen:
                raise ValueError(f"{path.name} line {line}: duplicate ticket_id {tid!r}")
            seen.add(tid)
            tickets.append(Ticket(message={
                "id": tid, "received_at": r.get("created_at") or None,
                "channel": r.get("channel", "").lower() or "email", "language": _language(r.get("language", "")),
                "from_name": r.get("customer_name", ""),
                "from_email": r.get("customer_email", ""), "subject": r.get("subject", ""), "body": r["body"],
            }, human_reply=r.get("human_reply", "")))
    return tickets


def run_backtest(tickets: list[Ticket], settings: Settings, recordings: Path, work_dir: Path) -> list[dict[str, Any]]:
    """Run every ticket through the pipeline (pipeline flow) on a throwaway data/outbox under work_dir. Returns one
    row per ticket holding ONLY masked text, the pipeline's outcome and the proposed (never executed) actions."""
    s = settings.with_overrides(data_dir=work_dir / "data", outbox_dir=work_dir / "outbox",
                                spend_path=settings.spend_file)  # the live spend cap stays cumulative
    # Offline: a recording replays only if its prompt fingerprint matches this ticket's prompt (llm.RecordedLLM).
    llm = RecordedLLM(recordings, s.llm_log_path, s.live_model) if s.mode == "offline" else None
    pipe = Pipeline(s, llm=llm)
    try:
        records = pipe.ingest([t.message for t in tickets], flow="pipeline")
        approvals = pipe.store.list_requests()
        rows = []
        for ticket, rec in zip(tickets, records, strict=True):
            names = [ticket.message["from_name"], *pipe.known_names]
            draft = rec.get("draft") or {}
            rows.append({
                "id": rec["id"], "created_at": ticket.message["received_at"], "channel": rec.get("channel"),
                "language": rec.get("language"), "masked_message": pipe.masked_text(ticket.message),
                "intent": rec["intent"], "status": rec["status"], "reasons": rec.get("reasons") or [],
                "draft": pii.mask(draft["reply"], names) if draft.get("reply") else None,
                "grounding": draft.get("grounding"), "guard": draft.get("guard"),
                "required_role": draft.get("required_role"),
                "proposed_actions": [{"kind": a["kind"], **{k: str(v) for k, v in a["payload"].items()}}
                                     for a in approvals if a["message_id"] == rec["id"]],
                "human_reply": pii.mask(ticket.human_reply, names) if ticket.human_reply else None,
                "has_name": bool(ticket.message["from_name"].strip()),
                "ai_answer": not str((rec.get("ai_source") or {}).get("classify", "none")).startswith("none"),
                "metrics": {k: (rec.get("metrics") or {}).get(k)
                            for k in ("model_calls", "input_tokens", "output_tokens", "cost_usd")},
            })
        return rows
    finally:
        pipe.db.close()


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Headline numbers. Cost is measured only if every ticket with a model call reported token usage."""
    n = len(rows)
    status = Counter(r["status"] for r in rows)
    costs = [r["metrics"]["cost_usd"] for r in rows]
    called = [r for r in rows if r["metrics"]["model_calls"]]
    measured = bool(called) and all(c is not None for c in costs)
    total = round(sum(c for c in costs if c is not None), 6) if measured else None
    return {
        "tickets": n, "with_model_answer": sum(r["ai_answer"] for r in rows),
        "tickets_without_name": sum(not r["has_name"] for r in rows),
        "status": {k: status.get(k, 0) for k in STATUS_LABEL},
        "intents": {k: v for k, v in sorted(Counter(r["intent"] for r in rows).items(),
                                            key=lambda kv: (-kv[1], INTENTS.index(kv[0])))},
        "cost_measured": measured, "cost_total_usd": total,
        "cost_per_ticket_usd": round(total / len(called), 6) if total is not None else None,  # per ticket with a call
    }


# ---- HTML ----

CSS = """
body{font:15px/1.5 system-ui,sans-serif;margin:0 auto;max-width:1100px;padding:24px;color:#1b1f24;background:#fff}
h1{font-size:24px;margin:0 0 4px}h2{font-size:19px;margin:32px 0 8px;border-bottom:1px solid #d0d7de}
.note{color:#57606a;font-size:13px}.warn{background:#fff8c5;border:1px solid #d4a72c;padding:8px 12px;border-radius:6px}
.tiles{display:flex;gap:12px;flex-wrap:wrap}.tile{border:1px solid #d0d7de;border-radius:8px;padding:10px 14px;
min-width:150px}.tile b{display:block;font-size:22px}
table{border-collapse:collapse;width:100%}td,th{border:1px solid #d0d7de;padding:6px 8px;text-align:left;
vertical-align:top}th{background:#f6f8fa}
.ticket{border:1px solid #d0d7de;border-radius:8px;margin:14px 0;padding:10px 14px}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px}
.cols pre{white-space:pre-wrap;word-break:break-word;background:#f6f8fa;padding:8px;border-radius:6px;margin:4px 0;
font:13px/1.45 ui-monospace,monospace}
.s-ready_to_approve{color:#1a7f37}.s-needs_human{color:#9a6700}.s-escalated{color:#cf222e}
label{display:inline-block;margin:4px 16px 4px 0}input{width:90px}
"""

ROI_SCRIPT = """
(function(){
  function v(id){return parseFloat(document.getElementById(id).value)||0;}
  function update(){
    var hours=v('roi-tickets')*v('roi-share')*v('roi-minutes')/60;
    document.getElementById('roi-hours').textContent=hours.toFixed(0);
    document.getElementById('roi-eur').textContent=(hours*v('roi-hourly')).toFixed(0);
  }
  ['roi-tickets','roi-share','roi-minutes','roi-hourly'].forEach(function(id){
    document.getElementById(id).addEventListener('input',update);});
  update();
})();
"""


def _e(value: Any) -> str:
    return escape("" if value is None else str(value), quote=True)


def _pct(k: int, n: int) -> str:
    return f"{k}/{n} ({round(100 * k / n) if n else 0}%)"


def _cost(value: float | None, measured: bool) -> str:
    return f"${value:.6f}" if value is not None and measured else "not measured"


def _checks(row: dict[str, Any]) -> str:
    g, p = row["grounding"], row["guard"]
    if g is None:
        return "No draft was checked (no draft written)."
    parts = [f"Grounding: {'ok' if g['ok'] else 'blocked'}", f"Policy guard: {'ok' if p and p['ok'] else 'blocked'}",
             f"Role needed to approve: {row['required_role']}"]
    return " · ".join(parts)


def _ticket_html(row: dict[str, Any]) -> str:
    m = row["metrics"]
    cost = ("not measured" if m["cost_usd"] is None else f"${m['cost_usd']:.6f}" if m["model_calls"]
            else "no model call")
    reasons = "".join(f"<li>{_e(r)}</li>" for r in row["reasons"]) or "<li>none: every check passed</li>"
    actions = "".join(f"<li>{_e(a['kind'])}: {_e(', '.join(f'{k}={v}' for k, v in a.items() if k != 'kind'))} "
                      "(proposal, waits for a person; not executed)</li>" for a in row["proposed_actions"])
    human = (f"<div><b>Human reply (from the export)</b><pre>{_e(row['human_reply'])}</pre></div>"
             if row["human_reply"] else "")
    draft = _e(row["draft"]) if row["draft"] else "(no draft)"
    return (f'<div class="ticket" id="t-{_e(row["id"])}"><b>{_e(row["id"])}</b> · {_e(row["channel"])} · '
            f'{_e(row["language"] or "?")} · {_e(row["created_at"] or "")} · intent <b>{_e(row["intent"])}</b> · '
            f'<b class="s-{_e(row["status"])}">{_e(STATUS_LABEL.get(row["status"], row["status"]))}</b>'
            f'<div class="cols"><div><b>Customer message (masked)</b><pre>{_e(row["masked_message"])}</pre></div>'
            f'<div><b>AI draft (never sent)</b><pre>{draft}</pre></div>{human}</div>'
            f'<div class="note">Checks: {_e(_checks(row))} · model calls {_e(m["model_calls"])} · cost {_e(cost)}'
            f'</div><ul>{reasons}</ul>{f"<ul>{actions}</ul>" if actions else ""}</div>')


def _no_name_warning(summary: dict[str, Any]) -> str:
    k = summary["tickets_without_name"]
    return (f"{k} of {summary['tickets']} tickets have no customer name in the export, so a name in their text (for "
            "example a signature) is not masked; only e-mails, phones, IBANs and salutation + name are")


def render_html(rows: list[dict[str, Any]], summary: dict[str, Any], info: dict[str, str],
                mode: str = "offline") -> str:
    """One self-contained page: no external assets; every value from the export or the model is escaped."""
    n, st = summary["tickets"], summary["status"]
    tiles = "".join(f'<div class="tile"><b class="s-{k}">{_pct(st[k], n)}</b>{_e(label)}</div>'
                    for k, label in STATUS_LABEL.items())
    no_answer = ""
    if summary["with_model_answer"] < n and mode == "offline":
        no_answer = (f'<p class="warn">{summary["with_model_answer"]} of {n} tickets had a model answer. Offline mode '
                     "only replays recorded answers, looked up by ticket id; tickets without one go to a person. To "
                     "backtest your own export, run it in live mode with your own API key.</p>")
    elif summary["with_model_answer"] < n:
        no_answer = (f'<p class="warn">{n - summary["with_model_answer"]} of {n} tickets got no model answer (spend '
                     "cap reached or API error; see each ticket's reason).</p>")
    if summary["tickets_without_name"]:
        no_answer += f'<p class="warn">{_e(_no_name_warning(summary))}.</p>'

    intents = "".join(f"<tr><td>{_e(k)}</td><td>{_pct(v, n)}</td></tr>" for k, v in summary["intents"].items())
    blocks = "".join(f'<tr><td><a href="#t-{_e(r["id"])}">{_e(r["id"])}</a></td><td>{_e(STATUS_LABEL[r["status"]])}'
                     f'</td><td>{"<br>".join(_e(x) for x in r["reasons"])}</td></tr>'
                     for r in rows if r["status"] != "ready_to_approve")
    cost = _cost(summary["cost_per_ticket_usd"], summary["cost_measured"])
    total = _cost(summary["cost_total_usd"], summary["cost_measured"])
    ready_share = round(st["ready_to_approve"] / n, 2) if n else 0
    data = json.dumps(summary, sort_keys=True).replace("<", "\\u003c")
    d = ROI_DEFAULTS
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Backtest report: {n} tickets</title><style>{CSS}</style></head><body>
<h1>Backtest report: {n} tickets</h1>
<p class="note">Source: {_e(info["source"])} · mode: {_e(info["mode"])} · flow: pipeline (draft only: nothing was
sent, no approval was executed, nothing was written to the outbox) · reference date for return windows:
{_e(info["reference_date"])} · order data: {_e(info["shop"])}</p>
<p class="note">Masked before any model call and in this report: {_e(MASKED)}.</p>
{no_answer}
<h2>Totals</h2><div class="tiles">{tiles}
<div class="tile"><b>{_e(cost)}</b>model cost per ticket with a model call</div>
<div class="tile"><b>{_e(total)}</b>model cost, all tickets</div></div>
<p class="note">"Ready to approve" still means a person reads and approves the draft. Cost is measured from the
API's reported token usage times the list price, per ticket that got a model call; without usage it says "not
measured" (never estimated).</p>
<h2>Intent mix</h2><table><tr><th>Intent</th><th>Tickets</th></tr>{intents}</table>
<h2>Every block and hand-off, with its reason</h2>
<table><tr><th>Ticket</th><th>Outcome</th><th>Reason</th></tr>{blocks}</table>
<h2>What it could save (ESTIMATES, edit them)</h2>
<p class="note">Formula and defaults from docs/EVAL.md: hours = tickets per month × routine share × minutes saved
per ticket / 60. Every input is an estimate, not a measurement; this backtest's measured "ready to approve" share
was {ready_share}. Avoided wrong refunds are not counted.</p>
<form onsubmit="return false"><label>Tickets per month <input id="roi-tickets" type="number" value="{d["tickets"]}">
</label><label>Routine share <input id="roi-share" type="number" step="0.05" value="{d["share"]}"></label>
<label>Minutes saved per ticket <input id="roi-minutes" type="number" value="{d["minutes"]}"></label>
<label>Loaded hourly cost (EUR) <input id="roi-hourly" type="number" value="{d["hourly"]}"></label></form>
<p><b>Estimate: <span id="roi-hours">-</span> hours, about EUR <span id="roi-eur">-</span> per month.</b></p>
<h2>Every ticket</h2>
{"".join(_ticket_html(r) for r in rows)}
<script type="application/json" id="backtest-summary">{data}</script>
<script>{ROI_SCRIPT}</script>
</body></html>
"""


def _display_path(path: Path) -> str:
    """A path for the report without the local machine's folders."""
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return path.name


def shop_label(settings: Settings) -> str:
    """Which order data the run used (the report header). Names the store's host only, never the key."""
    policy = ("Policy answers use config/policy.yaml and the fixture knowledge base and products: edit "
              "config/policy.yaml for your shop first")
    if settings.shop_backend == "woocommerce":
        host = urlsplit(settings.woo_base_url).netloc.rpartition("@")[2] or "(no URL set)"
        return f"the WooCommerce store at {host} (read-only REST key). {policy}"
    return ("the fixture shop client (synthetic orders in fixtures/orders.json; set SUPPORT_AGENT_SHOP_BACKEND="
            "woocommerce to read your WooCommerce store, otherwise tickets about your orders go to a person). "
            + policy)


def generate(export: Path, out: Path, settings: Settings, recordings: Path = DEFAULT_RECORDINGS,
             work_dir: Path | None = None) -> dict[str, Any]:
    """Read the export, run the backtest, write the report. Returns the summary."""
    if settings.mode not in MODES:
        raise ValueError(f"the backtest runs only in offline or live mode (not {settings.mode!r}: no spend cap)")
    if out.resolve() == export.resolve():
        raise ValueError("--out must not be the input file")
    if out.suffix.lower() != ".html":
        raise ValueError("--out must end in .html")
    tickets = read_export(export)
    tmp = Path(tempfile.mkdtemp(prefix="backtest-")) if work_dir is None else work_dir
    try:
        rows = run_backtest(tickets, settings, recordings, tmp)
    finally:
        if work_dir is None:
            shutil.rmtree(tmp, ignore_errors=True)
            if tmp.exists():  # it holds raw ticket text (the database and the request log)
                print(f"warning: could not delete the temporary folder {tmp}; it holds raw ticket text, delete it "
                      "by hand", file=sys.stderr)
    summary = summarise(rows)
    mode = settings.mode
    if mode == "offline":
        mode += f", replaying recordings from {_display_path(recordings)}"
    info = {"source": _display_path(export), "mode": mode,
            "reference_date": settings.policy().reference_date.isoformat(), "shop": shop_label(settings)}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(rows, summary, info, settings.mode), encoding="utf-8", newline="\n")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backtest a helpdesk ticket export (CSV), draft only.")
    parser.add_argument("export", type=Path, help="CSV with columns " + ", ".join(COLUMNS))
    parser.add_argument("--out", type=Path, default=Path("backtest-report.html"))
    parser.add_argument("--recordings", type=Path, default=DEFAULT_RECORDINGS,
                        help="offline mode: directory of recorded answers named <ticket_id>.json")
    parser.add_argument("--reference-date", type=date.fromisoformat, default=None,
                        help="'today' for return-window checks (YYYY-MM-DD); default: the real date")
    parser.add_argument("--yes", action="store_true", help="live mode: confirm the paid model calls")
    args = parser.parse_args(argv)
    settings = load_settings()
    if args.reference_date is not None:
        settings = settings.with_overrides(reference_date=args.reference_date)
    if settings.mode_note:
        print(f"note: {settings.mode_note}", file=sys.stderr)
    try:
        if settings.mode == "live" and not args.yes:
            n = len(read_export(args.export))
            print(f"live mode: {n} tickets, up to 2 paid model calls each, spend cap USD {settings.spend_cap_usd:g} "
                  f"(already spent: USD {SpendMeter(settings.spend_file, settings.spend_cap_usd).spent():.4f}). "
                  "Run again with --yes to go ahead.", file=sys.stderr)
            return 2
        summary = generate(args.export, args.out, settings, args.recordings)
    except (OSError, ValueError) as exc:
        print(f"backtest failed: {exc}", file=sys.stderr)
        return 1
    if summary["tickets_without_name"]:
        print(f"warning: {_no_name_warning(summary)}.", file=sys.stderr)
    st, n = summary["status"], summary["tickets"]
    print(f"{n} tickets: ready {st['ready_to_approve']}, needs human {st['needs_human']}, escalated "
          f"{st['escalated']}; model cost per ticket "
          f"{_cost(summary['cost_per_ticket_usd'], summary['cost_measured'])}. Report: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
