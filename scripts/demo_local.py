"""No-Docker fallback: start the API (uvicorn, 127.0.0.1:8002) and the UI (next dev, 127.0.0.1:3002).

    uv run --project api python scripts/demo_local.py          # run until Ctrl+C
    uv run --project api python scripts/demo_local.py --smoke  # start, check both health endpoints, stop
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API_HEALTH = "http://127.0.0.1:8002/api/health"
UI_HEALTH = "http://127.0.0.1:3002/api/health"  # goes through the UI's server-side proxy


def healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:  # noqa: S310 - fixed localhost URLs
            return r.status == 200 and json.loads(r.read().decode("utf-8")).get("status") == "ok"
    except (OSError, ValueError):
        return False


def wait_for(url: str, timeout_s: float) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if healthy(url):
            return True
        time.sleep(1.5)
    return False


def stop(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)  # noqa: S607
    else:
        proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()


def main() -> int:
    smoke = "--smoke" in sys.argv
    if healthy(API_HEALTH) or healthy(UI_HEALTH):
        print("ports 8002/3002 already serve the app (is `docker compose up` running?)")
        return 2
    npm = shutil.which("npm")
    if npm is None:
        print("npm not found")
        return 2
    # The demo runs on the synthetic fixtures, which are dated around 2026-12-01.
    env = dict(os.environ, API_URL="http://127.0.0.1:8002", NEXT_TELEMETRY_DISABLED="1")
    env.setdefault("SUPPORT_AGENT_REFERENCE_DATE", "2026-12-01")
    env.setdefault("SUPPORT_AGENT_DEMO_LOGINS", "1")  # local demo: known passwords, shown on the login screen
    out = subprocess.DEVNULL if smoke else None
    api = subprocess.Popen(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "uvicorn", "support_agent.app:create_app", "--factory",
         "--host", "127.0.0.1", "--port", "8002"], cwd=ROOT, env=env, stdout=out, stderr=out)
    ui = subprocess.Popen([npm, "--prefix", "ui", "run", "dev"], cwd=ROOT, env=env,  # noqa: S603
                          stdout=out, stderr=out)
    try:
        if not wait_for(API_HEALTH, 60):
            print("API did not become healthy")
            return 1
        if not wait_for(UI_HEALTH, 180):
            print("UI did not become healthy")
            return 1
        print("API http://127.0.0.1:8002 and UI http://127.0.0.1:3002 are up (OFFLINE, recorded AI)")
        if smoke:
            print("SMOKE OK")
            return 0
        while api.poll() is None and ui.poll() is None:
            time.sleep(1)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        stop(ui)
        stop(api)


if __name__ == "__main__":
    sys.exit(main())
