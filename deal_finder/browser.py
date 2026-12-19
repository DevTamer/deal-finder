"""Launch Chrome with the tool's dedicated profile and browse at a human pace."""

from __future__ import annotations

import random
import time
from contextlib import contextmanager
from typing import Iterator

from .config import BrowserConfig
from .sites.base import BlockedError, looks_blocked


@contextmanager
def open_browser(cfg: BrowserConfig, headless: bool | None = None) -> Iterator:
    """Yield a Playwright BrowserContext backed by the dedicated profile folder.

    The profile lives only in this project folder, so sign-ins made with
    `deal-finder login` persist between runs and never touch your everyday Chrome.
    Only one process can use a profile at a time; the CLI holds a lock for that.
    """
    from playwright.sync_api import sync_playwright

    cfg.profile_dir.mkdir(parents=True, exist_ok=True)
    kwargs = {
        "user_data_dir": str(cfg.profile_dir),
        "headless": cfg.headless if headless is None else headless,
        "no_viewport": True,
        "chromium_sandbox": True,  # Playwright leaves it off; listing pages are untrusted
    }
    if cfg.channel and cfg.channel != "chromium":
        kwargs["channel"] = cfg.channel

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(**kwargs)
        context.set_default_timeout(cfg.page_timeout_ms)
        try:
            yield context
        finally:
            context.close()


def get_page(context):
    return context.pages[0] if context.pages else context.new_page()


def pause(cfg: BrowserConfig, scale: float = 1.0) -> None:
    time.sleep(random.uniform(cfg.min_delay, cfg.max_delay) * scale)


def load(page, url: str, cfg: BrowserConfig, scroll_steps: int = 3) -> str:
    """Navigate, let the page settle, scroll a little (lazy-loaded results), return HTML.

    Raises BlockedError when the page is a CAPTCHA or block page. We never try to
    solve or bypass those; the caller backs off and alerts you instead.
    """
    page.goto(url, wait_until="domcontentloaded")
    try:
        page.wait_for_load_state("networkidle", timeout=10_000)
    except Exception:
        pass  # some sites never go fully idle; the content is usually there anyway
    for _ in range(scroll_steps):
        page.mouse.wheel(0, random.randint(600, 1100))
        time.sleep(random.uniform(0.6, 1.6))

    title = page.title() or ""
    try:
        text = page.inner_text("body", timeout=5_000)[:3000]
    except Exception:
        text = ""
    if looks_blocked(title, text):
        raise BlockedError(f"Block or CAPTCHA page at {url} (title: {title!r})")
    return page.content()
