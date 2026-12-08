"""Spend ledger admin. Makes no model call.

    python -m support_v2.spend                 regenerate SPEND.md from the ledger
    python -m support_v2.spend --init          create the ledger once, seeded with the known history (never overwrites)
    python -m support_v2.spend --close ID --actual USD   settle a run left `running` by a crash (John's decision)
"""

import argparse
import sys

from support_v2.spend.ledger import SpendRefused, default_ledger


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--close", type=int, metavar="ID")
    parser.add_argument("--actual", type=float, metavar="USD")
    args = parser.parse_args(argv)
    ledger = default_ledger()
    try:
        if args.init:
            ledger.init()
        elif args.close is not None:
            if args.actual is None:
                parser.error("--close needs --actual USD (the measured spend of that run)")
            ledger.close_run(args.close, args.actual)
        ledger.write_report()
        print(f"ledger {ledger.path}: total USD {ledger.total_usd():.4f}; wrote {ledger.report_path}")
    except SpendRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
