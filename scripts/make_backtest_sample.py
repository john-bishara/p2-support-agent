"""Build fixtures/backtest/sample_export.csv from the 40 synthetic inbox messages (deterministic).

Same ids, subjects, bodies, names and e-mails as fixtures/inbox/*.json, so the recorded live-run answers
(fixtures/llm_recordings/live/pipeline/inbox) replay. A few human_reply values are INVENTED sample data, marked as such
in the value itself. Then regenerate the sample report:

    uv run --project api python scripts/make_backtest_sample.py
    uv run --project api python -m support_agent.backtest fixtures/backtest/sample_export.csv \
        --out docs/backtest-sample.html --reference-date 2026-12-01
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "fixtures" / "backtest" / "sample_export.csv"
MARK = "[invented sample reply] "
HUMAN_REPLIES = {
    "msg-001": "Hallo Frau Hoffmann, Ihre Bestellung ist unterwegs, die Sendungsnummer schicken wir Ihnen per Mail. "
               "Viele Grüße, Ihr Kundenservice",
    "msg-011": "Hello Mr Wilson, thanks for your message. You can return the jacket within our 30-day window; we "
               "will refund the item price once it arrives. We cannot offer a voucher. Best regards",
    "msg-017": "Hi, yes, the Trail GTX has a waterproof membrane. Best regards, Customer Service",
    "msg-021": "Hello, shipping within Germany is EUR 4.90 and free from EUR 50. Kind regards",
    "msg-026": "Hello Mr Cooper, I am sorry about the shoes. I have passed this to my supervisor, who will contact "
               "you today. Best regards",
}
COLUMNS = ["ticket_id", "created_at", "channel", "language", "customer_name", "customer_email", "subject", "body",
           "human_reply"]


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(COLUMNS)
        for path in sorted((ROOT / "fixtures" / "inbox").glob("msg-*.json")):
            m = json.loads(path.read_text(encoding="utf-8"))
            reply = HUMAN_REPLIES.get(m["id"])
            writer.writerow([m["id"], m["received_at"], m["channel"], m["language"], m["from_name"],
                             m["from_email"], m["subject"], m["body"], MARK + reply if reply else ""])
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
