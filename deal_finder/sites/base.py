"""Shared types and helpers for site adapters."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

PRICE_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)")

# Phrases that show up on block / challenge pages. Checked against the page
# title and the first part of the visible text, and only matter when the page
# did not also produce listings.
BLOCK_MARKERS = (
    "automatically blocked",
    "this ip has been",
    "verify you are human",
    "verify you're human",
    "are you a robot",
    "unusual traffic",
    "access denied",
    "press & hold",
    "press and hold",
    "captcha",
    "request blocked",
    "too many requests",
)


class BlockedError(RuntimeError):
    """The site served a block or CAPTCHA page."""


@dataclass
class Listing:
    site: str
    id: str
    url: str
    title: str
    price: float | None
    location: str = ""
    description: str = ""
    search: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.site, self.id)


class Site(Protocol):
    name: str

    def search_urls(self, search) -> list[str]: ...

    def parse_results(self, html: str, page_url: str) -> list[Listing]: ...

    def detail_text(self, page) -> str: ...


def parse_price(text: str | None) -> float | None:
    if not text:
        return None
    m = PRICE_RE.search(text)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def looks_blocked(title: str, text: str) -> bool:
    hay = f"{title}\n{text}".lower()
    return any(marker in hay for marker in BLOCK_MARKERS)


def mentions(text: str, term: str) -> bool:
    """'61' is in 'Grey / 61' and 'Size: 61cm', but not in '1961' or '6.1'."""
    return re.search(rf"(?<![a-z0-9.]){re.escape(term.lower())}(?:\s?cm)?(?![a-z0-9])", text.lower()) is not None


def clean(text: str | None) -> str:
    return " ".join((text or "").split())


def first_text(page, selectors: list[str], limit: int = 4000) -> str:
    """Return inner text of the first selector that exists, else the body text."""
    parts: list[str] = []
    for sel in selectors:
        try:
            loc = page.locator(sel)
            if loc.count():
                parts.append(loc.first.inner_text(timeout=3_000))
        except Exception:
            continue
    if not parts:
        try:
            parts.append(page.inner_text("body", timeout=5_000))
        except Exception:
            return ""
    return "\n".join(parts).strip()[:limit]
