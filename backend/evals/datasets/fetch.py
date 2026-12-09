"""Download the pinned public datasets (PLAN-EXT E1) to G:/datasets/p2/<name>/ and write MANIFEST.json for each.

Free (no model calls), public files only (no HF token), every cache on G:. Prints names, counts and hashes, never
row text. Run with -I so nothing next to the script or in the working directory can shadow a module:
    uv run --project backend python -I backend/evals/datasets/fetch.py [--only banking77,clinc_oos_plus] [--verify]
"""

import argparse
import sys

from support_v2.datasets import paths

paths.use_dataset_caches()  # before anything imports huggingface_hub

from support_v2.datasets.fetch import FetchError, HfHub, fetch_dataset, verify  # noqa: E402
from support_v2.datasets.registry import DATASETS  # noqa: E402


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", default="", help="comma-separated names: " + ", ".join(DATASETS))
    parser.add_argument("--verify", action="store_true", help="only re-hash the local files against MANIFEST.json")
    args = parser.parse_args(argv)
    names = [n for n in args.only.split(",") if n] or list(DATASETS)
    if unknown := [n for n in names if n not in DATASETS]:
        parser.error(f"unknown dataset(s) {unknown}")
    root = paths.data_root()
    if not str(root.resolve()).upper().startswith("G:"):
        print(f"note: dataset root {root} is not on G: (P2V2_DATASETS_DIR is set)", file=sys.stderr)
    failed = 0
    for name in names:
        try:
            if args.verify:
                bad = verify(root / name)
                print(f"{name}: {'OK' if not bad else 'CHANGED ' + ', '.join(bad)}")
                failed += bool(bad)
                continue
            m = fetch_dataset(DATASETS[name], root, HfHub())
            size = sum(f["size"] for f in m["files"])
            print(f"{name}: {m['dataset_id']}@{m['revision'][:10]} {m['license']} rows={m['rows']} {size:,} bytes")
        except (FetchError, OSError) as exc:
            failed += 1
            print(f"{name}: FAILED {exc}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
