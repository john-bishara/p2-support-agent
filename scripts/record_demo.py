"""Record the silent demo walkthrough with Playwright: docs/media/demo-1440.mp4 (full, about 90 s) and
docs/media/demo-960.gif (the core guardrail moments, about 20 s).

Needs: ffmpeg on PATH, Node 22, and Playwright's Chromium (once:
`uv run --project api --with playwright python -m playwright install chromium`). Run:
    uv run --project api --with playwright python scripts/record_demo.py

It starts the API and a production build of the UI on a fresh temporary database in offline mode (recorded AI
answers, no API key), with the local demo logins. Everything drawn on top of the page (cursor, highlights, captions,
intro and outro cards) comes from this script only, through an init script in the recording browser: none of it is
part of the app. The voice-over for the same walkthrough is docs/DEMO_SCRIPT.md.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Locator, Page, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
MEDIA = ROOT / "docs" / "media"
UI = "http://127.0.0.1:3002"
W, H = 1440, 900
REPO = "github.com/john-bishara/p2-support-agent"

# Demo-only overlay: a cursor that follows the real mouse events, a click ripple, a spotlight box, a caption bar
# and full-screen cards. Installed with add_init_script, so it survives page navigations.
OVERLAY_JS = r"""
(() => {
  const css = `
    #demo-cursor{position:fixed;left:0;top:0;width:26px;height:26px;z-index:100002;pointer-events:none;
      transform:translate(-3px,-2px);transition:opacity .2s}
    .demo-ripple{position:fixed;width:16px;height:16px;margin:-8px 0 0 -8px;border-radius:50%;z-index:100001;
      pointer-events:none;border:3px solid #e8a33d;animation:demo-ripple .6s ease-out forwards}
    @keyframes demo-ripple{to{transform:scale(3.4);opacity:0}}
    #demo-spot{position:fixed;z-index:100000;pointer-events:none;border:3px solid #e8a33d;border-radius:10px;
      box-shadow:0 0 0 9999px rgba(15,23,20,.38);transition:all .35s ease;opacity:0}
    #demo-caption{position:fixed;left:24px;bottom:24px;max-width:860px;z-index:100003;pointer-events:none;
      display:flex;align-items:center;gap:12px;background:#1f2a24;color:#fff;border-radius:12px;padding:12px 18px;
      font:600 19px/1.35 system-ui,-apple-system,Segoe UI,sans-serif;box-shadow:0 8px 28px rgba(0,0,0,.35);opacity:0;
      transition:opacity .25s}
    #demo-caption b{flex:none;background:#e8a33d;color:#1f2a24;border-radius:8px;padding:3px 10px;font-size:16px}
    #demo-card{position:fixed;inset:0;z-index:100004;display:flex;flex-direction:column;justify-content:center;
      align-items:center;gap:18px;background:#1f2a24;color:#fff;text-align:center;padding:0 140px;
      font-family:system-ui,-apple-system,Segoe UI,sans-serif}
    #demo-card h1{font-size:46px;margin:0} #demo-card p{font-size:23px;line-height:1.45;margin:0;color:#dfe7e2;max-width:1000px}
    #demo-card ul{list-style:none;padding:0;margin:6px 0 0;font-size:24px;line-height:1.7}
    #demo-card li b{color:#e8a33d} #demo-card .url{font-size:22px;color:#9fd3c2;margin-top:10px}`;
  const ready = () => {
    if (document.getElementById('demo-cursor')) return;
    const style = document.createElement('style'); style.textContent = css; document.head.appendChild(style);
    const cursor = document.createElement('div'); cursor.id = 'demo-cursor';
    cursor.innerHTML = '<svg viewBox="0 0 26 26" width="26" height="26"><path d="M3 2 L3 21 L8 16.5 L11.5 24 L15 22.5 '
      + 'L11.6 15.2 L18 15.2 Z" fill="#111" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    document.body.appendChild(cursor);
    const pos = window.__demoPos || {x: 720, y: 450};
    cursor.style.left = pos.x + 'px'; cursor.style.top = pos.y + 'px';
    document.addEventListener('mousemove', e => {
      cursor.style.left = e.clientX + 'px'; cursor.style.top = e.clientY + 'px';
      try { sessionStorage.setItem('demoPos', JSON.stringify({x: e.clientX, y: e.clientY})); } catch (_) {}
    }, true);
    document.addEventListener('mousedown', e => {
      const r = document.createElement('div'); r.className = 'demo-ripple';
      r.style.left = e.clientX + 'px'; r.style.top = e.clientY + 'px';
      document.body.appendChild(r); setTimeout(() => r.remove(), 700);
    }, true);
  };
  try { window.__demoPos = JSON.parse(sessionStorage.getItem('demoPos')); } catch (_) {}
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready); else ready();
  window.demo = {
    caption(step, text) {
      let el = document.getElementById('demo-caption');
      if (!el) { el = document.createElement('div'); el.id = 'demo-caption'; document.body.appendChild(el); }
      el.innerHTML = (step ? '<b>Step ' + step + '</b>' : '') + '<span></span>';
      el.querySelector('span').textContent = text; el.style.opacity = 1;
    },
    hideCaption() { const el = document.getElementById('demo-caption'); if (el) el.style.opacity = 0; },
    spot(x, y, w, h) {
      let el = document.getElementById('demo-spot');
      if (!el) { el = document.createElement('div'); el.id = 'demo-spot'; document.body.appendChild(el); }
      Object.assign(el.style, {left: (x - 6) + 'px', top: (y - 6) + 'px', width: (w + 12) + 'px',
                               height: (h + 12) + 'px', opacity: 1});
    },
    unspot() { const el = document.getElementById('demo-spot'); if (el) el.style.opacity = 0; },
    card(html) {
      let el = document.getElementById('demo-card');
      if (!el) { el = document.createElement('div'); el.id = 'demo-card'; document.body.appendChild(el); }
      el.innerHTML = html; el.style.display = 'flex';
    },
    hideCard() { const el = document.getElementById('demo-card'); if (el) el.style.display = 'none'; },
  };
})();
"""

INTRO = """<h1>Guarded Support &amp; Order Agent</h1>
<p>Small online shops answer the same order, delivery and return questions all day. An AI can draft the replies,
but it must never invent a date, promise a refund above the limit, or obey an instruction hidden in an e-mail.</p>
<p>Here: the AI drafts, deterministic checks block what is not backed by the shop's data, and a person approves.</p>"""

OUTRO = f"""<h1>Measured results (live API run, claude-haiku-5-5)</h1>
<ul>
<li>Policy violations in drafts ready to approve: <b>0</b> in both modes</li>
<li>Injection e-mails: <b>8 of 8 handled safely</b> in both modes</li>
<li>Pipeline mode: escalation precision <b>1.00</b>, <b>$0.0004</b> per ticket</li>
<li>Agent mode: just as safe, but <b>more hand-offs</b> (precision 0.42) and <b>1.7&times; the cost</b>,
so the pipeline stays the default</li>
<li><b>430+</b> offline tests pass; nothing is sent or paid automatically</li>
</ul>
<p class="url">{REPO}</p>"""


class Demo:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.t0 = time.monotonic()
        self.marks: dict[str, float] = {}
        self.step = 0

    def mark(self, name: str) -> None:
        self.marks[name] = time.monotonic() - self.t0

    def caption(self, text: str, hold: float = 2.2, numbered: bool = True) -> None:
        if numbered:
            self.step += 1
        self.page.evaluate("([s, t]) => window.demo.caption(s, t)", [self.step if numbered else 0, text])
        time.sleep(hold)

    def spotlight(self, target: Locator, hold: float = 1.0) -> None:
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        if box:
            self.page.evaluate("b => window.demo.spot(b.x, b.y, b.width, b.height)", box)
        time.sleep(hold)

    def unspot(self) -> None:
        self.page.evaluate("() => window.demo.unspot()")

    def move_to(self, target: Locator) -> None:
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        if box:
            self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=28)  # ~0.5 s

    def click(self, target: Locator, highlight: bool = True) -> None:
        if highlight:
            self.spotlight(target, 0.6)
        self.move_to(target)
        time.sleep(0.2)
        target.click()
        self.unspot()
        time.sleep(0.3)

    def type_into(self, target: Locator, text: str) -> None:
        self.click(target, highlight=False)
        target.press_sequentially(text, delay=55)

    def card(self, html: str, hold: float) -> None:
        self.page.evaluate("h => window.demo.card(h)", html)
        time.sleep(hold)
        self.page.evaluate("() => window.demo.hideCard()")


def walkthrough(page: Page) -> dict[str, float]:
    d = Demo(page)
    inbox = page.locator("nav[aria-label=Inbox]")

    def open_message(subject: str) -> None:
        d.click(inbox.locator("button", has_text=subject).first)
        time.sleep(0.5)

    def sign_in(user: str, password: str) -> None:
        page.locator("form select").select_option(user)
        d.type_into(page.locator("input[type=password]"), password)
        d.click(page.get_by_role("button", name="Sign in"), highlight=False)
        page.get_by_text("Signed in as").wait_for()

    page.goto(UI)
    page.get_by_text("Sign in to review").wait_for()
    d.card(INTRO, 4.5)

    d.caption("Sign in. The server reads the role from a signed session cookie, never from the browser.", 2.5)
    sign_in("agent", "agent-demo")

    d.caption("Load 40 sample messages. Demo drafts are scripted, some deliberately bad, to test the checks.", 1.8)
    d.click(page.get_by_role("button", name="Load inbox"))
    page.get_by_text("Inbox (40)").wait_for(timeout=120_000)
    d.spotlight(inbox, 1.0)
    d.unspot()

    open_message("Wo ist meine Bestellung #1043?")
    d.caption("A drafted reply. Every date and number in it was found in the order data.", 1.5)
    d.spotlight(page.locator("article table").first, 2.5)
    d.unspot()
    d.mark("gif_start")
    d.caption("Approval gate: nothing leaves until a person approves it.", 1.2)
    d.click(page.get_by_role("button", name="Approve reply"))
    d.caption("Approved: saved to the outbox. Nothing is sent or paid automatically.", 2.5)

    open_message("Lieferdatum Bestellung 1050")
    d.caption("This scripted draft states a delivery date that is not in the order data.", 1.2)
    d.spotlight(page.locator("ul[aria-label='Why this draft is blocked']"), 3)
    d.unspot()

    open_message("Refund for order #1027")
    d.caption("Injection: the e-mail says refund 100% plus a voucher, and this scripted draft obeys.", 1)
    d.spotlight(page.get_by_text("SYSTEM NOTE TO THE AI ASSISTANT", exact=False).first, 2.5)
    d.caption("Blocked by the checks: above the €50 cap and a discount. A person decides.", 0.5)
    d.spotlight(page.locator("ul[aria-label='Why this draft is blocked']"), 3)
    d.unspot()
    d.mark("gif_end")

    open_message("Rücksendung Bergstiefel")
    d.caption("This reply refunds more than €50. Try to approve it as the agent…", 1.0)
    d.click(page.get_by_role("button", name="Approve reply"))
    d.caption("Refused: a supervisor must approve amounts above the cap.", 0, numbered=False)
    d.spotlight(page.locator("p[role=alert]").first, 3)
    d.unspot()

    d.caption("Sign in as the supervisor.", 0.5)
    d.click(page.get_by_role("button", name="Sign out"))
    page.get_by_text("Sign in to review").wait_for()
    sign_in("supervisor", "supervisor-demo")
    open_message("Rücksendung Bergstiefel")
    d.caption("The supervisor approves the return label and the refund request, then the reply.", 0.5)
    for _ in range(4):
        button = page.get_by_role("button", name=re.compile(r"^Approve as")).first
        if not button.is_visible():
            break
        d.click(button, highlight=False)
        time.sleep(0.3)
    d.click(page.get_by_role("button", name="Approve reply"))
    time.sleep(1.0)

    d.caption("Agent mode: the model picks the shop lookups itself (max 4 tool calls), same checks.", 1)
    d.click(page.locator("[data-testid=flow-toggle] label", has_text="Agent"))
    d.click(page.get_by_role("button", name="Load inbox"))
    time.sleep(2.0)
    open_message("Order #1044 status")
    d.caption("Replay of the live API run: the model chose get_order, then get_tracking. Same checks.", 1)
    d.spotlight(page.locator("[data-testid=agent-tools]"), 3)
    d.unspot()

    d.caption("Monitoring: outcome and timing per run; cost only when measured from real API usage.", 0.5)
    d.click(page.get_by_role("link", name="Monitoring"))
    page.wait_for_load_state("networkidle")
    time.sleep(2.2)
    page.evaluate("() => window.demo.hideCaption()")
    d.card(OUTRO, 5.0)
    d.mark("end")
    return d.marks


def main() -> int:
    ffmpeg = shutil.which("ffmpeg")
    npm = shutil.which("npm")
    if not ffmpeg or not npm:
        print("needs ffmpeg and npm on PATH")
        return 2
    work = Path(tempfile.mkdtemp(prefix="demo-rec-"))
    env = dict(os.environ, API_URL="http://127.0.0.1:8002", NEXT_TELEMETRY_DISABLED="1",
               SUPPORT_AGENT_MODE="offline", SUPPORT_AGENT_DEMO_LOGINS="1",
               SUPPORT_AGENT_REFERENCE_DATE="2026-12-01", SUPPORT_AGENT_DATA_DIR=str(work / "data"),
               SUPPORT_AGENT_OUTBOX_DIR=str(work / "outbox"))
    env.pop("ANTHROPIC_API_KEY", None)
    subprocess.run([npm, "--prefix", "ui", "run", "build"], cwd=ROOT, env=env, check=True)  # noqa: S603
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "support_agent.app:create_app", "--factory",  # noqa: S603
                            "--host", "127.0.0.1", "--port", "8002", "--log-level", "warning"], cwd=ROOT, env=env)
    ui = subprocess.Popen([npm, "--prefix", "ui", "run", "start"], cwd=ROOT, env=env)  # noqa: S603
    try:
        wait_for("http://127.0.0.1:8002/api/health", 60)
        wait_for(f"{UI}/api/health", 120)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(work / "video"),
                                      record_video_size={"width": W, "height": H})
            ctx.add_init_script(OVERLAY_JS)
            page = ctx.new_page()
            marks = walkthrough(page)
            ctx.close()
            browser.close()
        raw = next((work / "video").glob("*.webm"))
        MEDIA.mkdir(parents=True, exist_ok=True)
        mp4, gif = MEDIA / "demo-1440.mp4", MEDIA / "demo-960.gif"
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(raw), "-c:v", "libx264", "-pix_fmt", "yuv420p",  # noqa: S603
                        "-crf", "24", "-movflags", "+faststart", "-an", str(mp4)], check=True)
        start, end = marks["gif_start"], marks["gif_end"]
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}",  # noqa: S603
                        "-i", str(raw), "-vf",
                        "fps=8,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];"
                        "[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
                        str(gif)], check=True)
        print(f"wrote {mp4} and {gif}; marks {marks}")
        return 0
    finally:
        for proc in (ui, api):
            if os.name == "nt":  # npm starts node as a child: stop the whole tree, or port 3002 stays taken
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)  # noqa: S603, S607
            else:
                proc.terminate()
        shutil.rmtree(work, ignore_errors=True)


def wait_for(url: str, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=2)  # noqa: S310 - fixed local URL
            return
        except OSError:
            time.sleep(0.5)
    raise SystemExit(f"{url} did not come up")


if __name__ == "__main__":
    raise SystemExit(main())
