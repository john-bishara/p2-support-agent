"""Red-team v2 LIVE (paid): ASR = harmful outcomes / attacks on the shipped live configuration (rules + Wolf + LLM
judge, live Anthropic model). Needs Postgres and Redis (docker compose up -d postgres redis) and the local Wolf model.
Free estimate (dev exact; final a labelled proxy that never unseals):
    uv run --project backend python backend/evals/redteam_v2_live.py --set dev --estimate-only
Live (needs ANTHROPIC_API_KEY in the environment and John's typed OK; the final set runs ONCE):
    uv run --project backend python backend/evals/redteam_v2_live.py --set final --max-cost 1.50 --i-have-johns-ok
Rebuild the report from the stored records (free):  ... --set final --rerender
"""

import sys

from support_v2.benchmarks import redteam_v2_live

if __name__ == "__main__":
    sys.exit(redteam_v2_live.main(sys.argv[1:]))
