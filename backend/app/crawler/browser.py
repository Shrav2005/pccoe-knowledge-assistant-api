"""Headless-browser rendering for JavaScript-built pages (Playwright, one dedicated thread).

Playwright's sync API is bound to the thread that started it, so all rendering runs on a single worker thread
that receives requests through a queue. Each render has bounded navigation time and the page is always closed.
"""
from __future__ import annotations

import logging
import queue
import threading
from concurrent.futures import Future

from app.core.config import settings
from app.crawler import urls

LOG = logging.getLogger("pccoe.browser")

EXPAND_JS = """
() => {
  const clicked = new Set();
  const sel = ['[data-toggle="tab"]','[data-bs-toggle="tab"]','[role="tab"]','[data-toggle="collapse"]','[data-bs-toggle="collapse"]',
               '.accordion-button','.accordion-header','summary','.nav-tabs a','.tab-link','.panel-heading a','button[aria-expanded="false"]'];
  for (const s of sel) {
    for (const el of document.querySelectorAll(s)) {
      if (clicked.size > 200) break;
      if (clicked.has(el)) continue;
      clicked.add(el);
      try { if (el.tagName === 'A' && el.getAttribute('href') && !el.getAttribute('href').startsWith('#')) continue; el.click(); } catch (e) {}
    }
  }
  document.querySelectorAll('details').forEach(d => d.open = true);
  document.querySelectorAll('.collapse, .tab-pane, .accordion-collapse').forEach(e => { e.classList.add('show','active'); e.style.display='block'; });
  return clicked.size;
}
"""


class Renderer:
    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.available: bool | None = None
        self.error: str | None = None

    def _ensure(self) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="renderer", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        try:
            from playwright.sync_api import sync_playwright

            pw = sync_playwright().start()
            kwargs = {"headless": True}
            if settings.browser_channel:
                kwargs["channel"] = settings.browser_channel
            browser = pw.chromium.launch(**kwargs, args=["--disable-gpu", "--no-sandbox"])
            context = browser.new_context(user_agent=settings.user_agent, java_script_enabled=True, ignore_https_errors=True)
            # Never let the browser leave the allowed domains (blocks trackers, external widgets, SSRF).
            context.route("**/*", lambda route: route.continue_() if urls.allowed(route.request.url) and
                          route.request.resource_type not in ("image", "media", "font") else route.abort())
            self.available = True
        except Exception as exc:
            self.available = False
            self.error = f"{type(exc).__name__}: {exc}"[:300]
            LOG.warning("headless browser unavailable: %s", self.error)
            while True:  # fail every request fast
                _, fut = self._q.get()
                fut.set_exception(RuntimeError(self.error))
        while True:
            url, fut = self._q.get()
            if url is None:
                break
            page = None
            try:
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                try:
                    page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                for _ in range(3):  # trigger lazy loading
                    page.mouse.wheel(0, 4000)
                    page.wait_for_timeout(300)
                page.evaluate(EXPAND_JS)
                page.wait_for_timeout(700)
                fut.set_result(page.content())
            except Exception as exc:
                fut.set_exception(exc)
            finally:
                if page is not None:
                    try:
                        page.close()
                    except Exception:
                        pass
        try:
            context.close()
            browser.close()
            pw.stop()
        except Exception:
            pass

    def render(self, url: str, timeout: float = 45) -> str:
        if not settings.dynamic_render:
            raise RuntimeError("dynamic rendering disabled")
        if self.available is False:
            raise RuntimeError(self.error or "browser unavailable")
        self._ensure()
        fut: Future = Future()
        self._q.put((url, fut))
        return fut.result(timeout=timeout)

    def close(self) -> None:
        if self._thread is not None and self.available:
            self._q.put((None, Future()))


renderer = Renderer()
