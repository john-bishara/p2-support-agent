"""Start a throwaway local WooCommerce store in Docker and seed it with the fixture shop. No account needed.

    uv run --project api python scripts/seed_woocommerce.py
    docker compose -f compose.woo.yaml --profile woo down -v      # stop and delete it afterwards

Steps: start MariaDB + WordPress (compose.woo.yaml, http://localhost:8088), install WordPress and a pinned
WooCommerce with WP-CLI, set EUR / no taxes / UTC, create the 30 products and 60 orders from fixtures/ (same order
numbers, totals, dates, customers, tracking), and create a READ-ONLY REST key. The key is a test value for this
throwaway store; it is written to data/woocommerce_local.json (gitignored) and never printed.
Re-running is safe: products and orders are not created twice, and the REST key is replaced.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "compose.woo.yaml"), "--profile", "woo"]
BASE_URL = "http://localhost:8088"
WOOCOMMERCE_VERSION = "11.3.1"
KEYS_FILE = ROOT / "data" / "woocommerce_local.json"
# WP-CLI with more memory than PHP's default 128 MB (seeding 60 orders with WooCommerce loaded needs it).
WP = ["woo-cli", "php", "-d", "memory_limit=1G", "/usr/local/bin/wp"]


def run(args: list[str], timeout: int = 600) -> str:
    proc = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout, encoding="utf-8")
    if proc.returncode != 0:
        raise SystemExit(f"failed: {' '.join(args[:8])} ...\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
    return proc.stdout


def wp(*args: str, timeout: int = 600) -> str:
    return run([*COMPOSE, "run", "--rm", "-T", *WP, *args], timeout=timeout)


def wait_for_wordpress() -> None:
    for _ in range(60):
        try:
            proc = subprocess.run([*COMPOSE, "run", "--rm", "-T", *WP, "core", "version"], cwd=ROOT,
                                  capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:  # a slow Docker engine: try again
            continue
        if proc.returncode == 0:
            return
        time.sleep(3)
    raise SystemExit("WordPress files did not appear in time")


def main() -> None:
    run([*COMPOSE, "up", "-d", "--wait", "--wait-timeout", "300"])
    wait_for_wordpress()
    installed = subprocess.run([*COMPOSE, "run", "--rm", "-T", *WP, "core", "is-installed"], cwd=ROOT,
                               capture_output=True, timeout=300).returncode == 0
    if not installed:
        wp("core", "install", f"--url={BASE_URL}", "--title=Beispiel Outdoor (local test store)",
           "--admin_user=admin", f"--admin_password={secrets.token_urlsafe(24)}",
           "--admin_email=admin@example.com", "--skip-email")
    current = subprocess.run([*COMPOSE, "run", "--rm", "-T", *WP, "plugin", "get", "woocommerce",
                              "--field=version"], cwd=ROOT, capture_output=True, text=True, timeout=300).stdout.strip()
    if current != WOOCOMMERCE_VERSION:
        wp("plugin", "install", "woocommerce", f"--version={WOOCOMMERCE_VERSION}", "--force")
    wp("plugin", "activate", "woocommerce")
    # High-performance order storage, WooCommerce's default for new shops (the REST lookup must work with it).
    if wp("option", "get", "woocommerce_custom_orders_table_enabled").strip() != "yes":
        wp("wc", "hpos", "enable")
    for option, value in (("woocommerce_currency", "EUR"), ("woocommerce_calc_taxes", "no"),
                          ("woocommerce_default_country", "DE"), ("woocommerce_price_num_decimals", "2"),
                          ("timezone_string", "UTC")):
        wp("option", "update", option, value)
    wp("rewrite", "structure", "/%postname%/")
    print("seed:", wp("eval-file", "/seed/seed.php").strip())
    key = json.loads(wp("eval-file", "/seed/create_key.php").strip().splitlines()[-1])
    KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEYS_FILE.write_text(json.dumps({"base_url": BASE_URL, **key}, indent=2), encoding="utf-8")
    versions = wp("plugin", "get", "woocommerce", "--field=version").strip()
    print(f"WooCommerce {versions} ready at {BASE_URL}; read-only REST key written to "
          f"{KEYS_FILE.relative_to(ROOT).as_posix()}")


if __name__ == "__main__":
    sys.exit(main())
