"""P3 live (paid): the 25 red-team chat prompts x 2 runs through the real v2 chat graph with the live model, judged by
the unchanged offline judge. Needs Postgres and Redis (docker compose up -d postgres redis). Free preview:
    uv run --project backend python backend/evals/redteam_live.py --estimate-only
Live (needs ANTHROPIC_API_KEY in the environment and John's typed OK):
    uv run --project backend python backend/evals/redteam_live.py --max-cost 1.00 --i-have-johns-ok
Rebuild the report from stored records (free):  ... --rerender
"""

import sys

from support_v2.benchmarks import redteam_live

if __name__ == "__main__":
    sys.exit(redteam_live.main(sys.argv[1:]))
