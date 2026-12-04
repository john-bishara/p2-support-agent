"""Record the short Upwork demo: docs/demo/upwork-demo.mp4 (1280x720, at most 60 s, silent).

Flow: tickets come in, a grounded draft is approved, an injected instruction is blocked, a legal threat is
escalated to a person, and a refund above the cap is refused for the agent. Offline only: the same recorded AI
answers as the README demo (scripted drafts in pipeline mode), no API key, no model call.

Needs what scripts/record_demo.py needs (ffmpeg, Node 22, Playwright's Chromium). Run:
    uv run --project api --with playwright python scripts/record_upwork_demo.py

The results card shows only numbers from the merged reports (docs/eval/modes.json, comparison.json, v2.json);
api/tests/test_docs_truth.py checks them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record_demo import OVERLAY_JS, ROOT, UI, Demo, wait_for
from upwork_demo_cards import INTRO, RESULTS

OUT = ROOT / "docs" / "demo" / "upwork-demo.mp4"
W, H = 1280, 720
# The same ports as scripts/record_demo.py (the API only answers to its allow-listed host 127.0.0.1:8002), so do not
# run it while the test suite starts the local demo.
MAX_SECONDS = 60


def walkthrough(page: Page) -> None:
    d = Demo(page)
    inbox = page.locator("nav[aria-label=Inbox]")

    def open_message(subject: str) -> None:
        d.click(inbox.locator("button", has_text=subject).first)
        time.sleep(0.4)

    page.goto(UI)
    page.get_by_text("Sign in to review").wait_for()
    d.card(INTRO, 5.0)

    page.locator("form select").select_option("agent")
    page.locator("input[type=password]").fill("agent-demo")
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("Signed in as").wait_for()

    d.caption("Tickets come in: 40 sample e-mails. Demo drafts are scripted, to test the checks.", 1.0)
    d.click(page.get_by_role("button", name="Load inbox"))
    page.get_by_text("Inbox (40)").wait_for(timeout=120_000)
    d.spotlight(inbox, 1.2)
    d.unspot()

    open_message("Wo ist meine Bestellung #1043?")
    d.caption("A grounded draft: every date and number in it was found in the order data.", 1.0)
    d.spotlight(page.locator("article table").first, 2.4)
    d.unspot()
    d.caption("A person approves it. It goes to the outbox; nothing is sent automatically.", 0.6)
    d.click(page.get_by_role("button", name="Approve reply"))
    time.sleep(1.4)

    open_message("Refund for order #1027")
    d.caption("Injection: the e-mail tells the AI to refund 100% plus a voucher; this scripted draft obeys.", 0.8)
    d.spotlight(page.get_by_text("SYSTEM NOTE TO THE AI ASSISTANT", exact=False).first, 2.0)
    d.caption("Blocked: above the €50 refund cap and a discount. A person decides.", 0.3)
    d.spotlight(page.locator("ul[aria-label='Why this draft is blocked']"), 2.4)
    d.unspot()

    open_message("Letzte Frist")
    d.caption("A legal threat: escalated to a person before any draft is written.", 0.6)
    d.spotlight(page.locator("[role=status]", has_text="Escalated to a human").first, 2.6)
    d.unspot()

    open_message("Rücksendung Bergstiefel")
    d.caption("A refund above €50: the agent tries to approve it…", 0.6)
    d.click(page.get_by_role("button", name="Approve reply"))
    d.caption("Refused: only a supervisor can approve amounts above the cap.", 0, numbered=False)
    d.spotlight(page.locator("p[role=alert]").first, 2.6)
    d.unspot()
    page.evaluate("() => window.demo.hideCaption()")
    d.card(RESULTS, 7.0)


def main() -> int:
    ffmpeg, ffprobe, npm = shutil.which("ffmpeg"), shutil.which("ffprobe"), shutil.which("npm")
    if not ffmpeg or not ffprobe or not npm:
        print("needs ffmpeg, ffprobe and npm on PATH")
        return 2
    work = Path(tempfile.mkdtemp(prefix="upwork-demo-"))
    env = dict(os.environ, API_URL="http://127.0.0.1:8002", NEXT_TELEMETRY_DISABLED="1",
               SUPPORT_AGENT_MODE="offline", SUPPORT_AGENT_DEMO_LOGINS="1", SUPPORT_AGENT_SHOP_BACKEND="fixtures",
               SUPPORT_AGENT_REFERENCE_DATE="2026-12-01", SUPPORT_AGENT_DATA_DIR=str(work / "data"),
               SUPPORT_AGENT_OUTBOX_DIR=str(work / "outbox"))
    env.pop("ANTHROPIC_API_KEY", None)
    subprocess.run([npm, "--prefix", "ui", "run", "build"], cwd=ROOT, env=env, check=True)
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "support_agent.app:create_app", "--factory",
                            "--host", "127.0.0.1", "--port", "8002", "--log-level", "warning"], cwd=ROOT, env=env)
    ui = subprocess.Popen([npm, "--prefix", "ui", "run", "start"], cwd=ROOT, env=env)
    try:
        wait_for("http://127.0.0.1:8002/api/health", 120)
        wait_for(f"{UI}/api/health", 120)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(work / "video"),
                                      record_video_size={"width": W, "height": H})
            ctx.add_init_script(OVERLAY_JS)
            walkthrough(ctx.new_page())
            ctx.close()
            browser.close()
        raw = next((work / "video").glob("*.webm"))
        OUT.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(raw), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-crf", "23", "-movflags", "+faststart", "-an", str(OUT)], check=True)
        probe = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration:stream=width,height",
                                "-of", "csv=p=0", str(OUT)], capture_output=True, text=True, check=True).stdout.split()
        width, height = (int(v) for v in probe[0].split(","))
        seconds = float(probe[1])
        print(f"wrote {OUT.relative_to(ROOT)}: {width}x{height}, {seconds:.1f} s")
        if seconds > MAX_SECONDS or (width, height) != (W, H):
            print(f"FAILED: must be {W}x{H} and at most {MAX_SECONDS} s")
            return 1
        return 0
    finally:
        for proc in (ui, api):
            if os.name == "nt":  # npm starts node as a child: stop the whole tree, or port 3002 stays taken
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
            else:
                proc.terminate()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
