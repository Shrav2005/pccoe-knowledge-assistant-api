"""End-to-end UI test against a running stack (default http://127.0.0.1:8800).

    python e2e/test_ui.py [base_url] [admin_user] [admin_password]

Uses the installed Chrome/Edge (or Playwright's Chromium). Screenshots are written to data/e2e/.
"""
from __future__ import annotations

import re
import sys
import time
import uuid
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8800"
ADMIN = sys.argv[2] if len(sys.argv) > 2 else None
ADMIN_PW = sys.argv[3] if len(sys.argv) > 3 else None
OUT = Path(__file__).resolve().parents[1] / "data" / "e2e"
OUT.mkdir(parents=True, exist_ok=True)
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def launch(p):
    for channel in ("chrome", "msedge", None):
        try:
            return p.chromium.launch(channel=channel, headless=True) if channel else p.chromium.launch(headless=True)
        except Exception:
            continue
    raise RuntimeError("no Chromium-based browser available")


with sync_playwright() as p:
    browser = launch(p)
    page = browser.new_page(viewport={"width": 1366, "height": 900})
    console_errors: list[str] = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

    # 1. registration
    page.goto(BASE)
    expect(page.get_by_role("tab", name="Register")).to_be_visible(timeout=20000)
    page.get_by_role("tab", name="Register").click()
    user = f"e2e_{uuid.uuid4().hex[:8]}"
    page.get_by_label("Username").fill(user)
    page.get_by_label("Password").fill("e2e-password-123")
    page.get_by_role("button", name="Create account").click()
    expect(page.get_by_text(f"Hi {user}")).to_be_visible(timeout=20000)
    check("register & land on chat", True)
    check("non-admin has no admin link", page.get_by_role("button", name="Admin dashboard").count() == 0)
    page.screenshot(path=str(OUT / "1-welcome.png"))

    # 2. ask a question; the user message must appear immediately and an answer with citations must follow
    box = page.get_by_label("Message")
    box.fill("Who is the HOD of Civil Engineering?")
    t0 = time.time()
    box.press("Enter")
    expect(page.get_by_text("Who is the HOD of Civil Engineering?").first).to_be_visible(timeout=3000)
    check("user message shown immediately", True)
    expect(page.get_by_label("Stop")).to_be_visible(timeout=3000)
    check("progress + cancel control shown", True)
    expect(page.get_by_label("Send")).to_be_visible(timeout=90000)  # Stop button turns back into Send when the answer arrives
    dt = time.time() - t0
    cites = page.locator("a.cite")
    hrefs = [cites.nth(i).get_attribute("href") or "" for i in range(cites.count())]
    check("answer rendered with citations", cites.count() > 0, f"({cites.count()} markers, {dt:.1f}s)")
    check("citations link to official site", bool(hrefs) and all(re.match(r"https?://([a-z0-9-]+\.)*pccoepune\.com/", h) for h in hrefs), str(hrefs[:2]))
    page.screenshot(path=str(OUT / "2-answer.png"), full_page=True)

    # 3. follow-up in the same conversation, conversation listed in sidebar
    box.fill("and what about IT?")
    box.press("Enter")
    expect(page.get_by_label("Stop")).to_be_visible(timeout=3000)
    expect(page.get_by_label("Send")).to_be_visible(timeout=90000)
    check("follow-up answered in context", "Information Technology" in page.inner_text("main"))
    expect(page.get_by_role("navigation", name="Conversations").get_by_text("Who is the HOD of Civil Engineering?")).to_be_visible(timeout=10000)
    check("conversation saved in sidebar", True)
    page.screenshot(path=str(OUT / "3-followup.png"), full_page=True)

    # 4. sign out; admin dashboard
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("button", name="Sign in")).to_be_visible(timeout=10000)
    check("sign out", True)
    if ADMIN and ADMIN_PW:
        page.get_by_label("Username").fill(ADMIN)
        page.get_by_label("Password").fill(ADMIN_PW)
        page.get_by_role("button", name="Sign in").click()
        page.get_by_role("button", name="Admin dashboard").click()
        expect(page.get_by_text("Discovered URLs")).to_be_visible(timeout=20000)
        check("admin overview renders", True)
        page.screenshot(path=str(OUT / "4-admin-overview.png"), full_page=True)
        for tab in ("Coverage", "Sources", "Jobs", "Evaluation", "Queries"):
            page.get_by_role("tab", name=tab).click()
            page.wait_for_timeout(1500)
        check("admin tabs render", True)
        page.get_by_role("tab", name="Sources").click()
        page.wait_for_selector("table tbody tr td button", timeout=20000)
        page.locator("table tbody tr td button").first.click()
        expect(page.get_by_text("Crawl", exact=True).first).to_be_visible(timeout=15000)
        check("source inspector opens", True)
        page.screenshot(path=str(OUT / "5-admin-source.png"), full_page=True)

    # mobile layout
    mobile = browser.new_page(viewport={"width": 390, "height": 844})
    mobile.goto(BASE)
    mobile.wait_for_timeout(1500)
    check("mobile: no horizontal scroll", mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"))
    mobile.screenshot(path=str(OUT / "6-mobile.png"))
    check("no browser console errors", not [e for e in console_errors if "favicon" not in e], "; ".join(console_errors[:3]))
    browser.close()

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
sys.exit(1 if failed else 0)
