"""P2 live (paid): v1's unchanged classify prompt on the Bitext test split and the off-domain sets, via the Message
Batches API. See support_v2/intent_eval/p2_live.py for the safety order. Free preview first:
    uv run --project backend python backend/evals/p2_router_live.py --estimate-only
Live (needs ANTHROPIC_API_KEY in the environment and John's typed OK):
    uv run --project backend python backend/evals/p2_router_live.py --max-cost 1.25 --i-have-johns-ok
Continue a batch that outlived the poll timeout:  ... --resume     Re-score stored answers (free):  ... --rerender
"""

import sys

from support_v2.intent_eval import p2_live

if __name__ == "__main__":
    sys.exit(p2_live.main(sys.argv[1:]))
