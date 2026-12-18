"""OfferUp adapter.

Search URL: https://offerup.com/search?q=<query>
Location and radius come from the signed-in profile (set them once during
`deal-finder login`). Price filtering happens locally; add URL parameters via
`offerup_params` in config.yaml if you confirm OfferUp honors them.

Result cards are anchors to /item/detail/<id>. The title attribute holds the title and
the aria-label reads "Title $Price  in City, ST" plus "Promoted" on ads (it used to be
"Title, $Price, City, ST"); otherwise we fall back to card text.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup

from .base import Listing, PRICE_RE, clean, first_text, parse_price

ITEM_ID_RE = re.compile(r"/item/detail/([A-Za-z0-9_-]+)")
# Headings that follow the listing's own text. What comes after them is about other things:
# "Related searches" always has "Kids bikes", which would trip an excluded word like "kids".
AFTER_LISTING_RE = re.compile(r"^\s*(Item location map|Related searches|Similar items)\s*$", re.M)
CITY_STATE_RE = re.compile(r"^[A-Za-z .'-]+,\s?[A-Z]{2}$")


def _split_label(label: str, title: str = "") -> tuple[str, float | None, str]:
    """'Specialized Roubaix 58cm $1,200  in Irvine, CA Promoted' -> (title, 1200.0, 'Irvine, CA')"""
    label, title = clean(label), clean(title)
    # Sellers put prices in titles too, so look for the real one after the title.
    m = PRICE_RE.search(label, len(title) if label.startswith(title) else 0)
    if not m:
        return title or label, None, ""
    location = label[m.end():].strip(" ,|-").removeprefix("in ").removesuffix("Promoted").strip()
    return title or label[: m.start()].strip(" ,|-"), parse_price(m.group(0)), location


def _from_parts(parts: list[str]) -> tuple[str, float | None, str]:
    price = None
    location = ""
    rest: list[str] = []
    for part in parts:
        is_price = PRICE_RE.fullmatch(part.replace(" ", "")) is not None
        if price is None and (is_price or part.lower() == "free"):
            price = 0.0 if part.lower() == "free" else parse_price(part)
        elif is_price:
            continue  # e.g. a struck-through original price
        elif not location and CITY_STATE_RE.match(part):
            location = part
        elif part == "Promoted":
            continue
        else:
            rest.append(part)
    title = max(rest, key=len) if rest else ""
    return title, price, location


def own_text(text: str) -> str:
    """The part of a listing page that is about the listing itself."""
    m = AFTER_LISTING_RE.search(text)
    return (text[: m.start()] if m else text).strip()


class OfferUp:
    name = "offerup"

    def search_urls(self, search) -> list[str]:
        params = {"q": search.query, **search.offerup_params}
        return [f"https://offerup.com/search?{urlencode(params)}"]

    def parse_results(self, html: str, page_url: str) -> list[Listing]:
        soup = BeautifulSoup(html, "html.parser")
        found: dict[str, Listing] = {}
        for a in soup.select('a[href*="/item/detail/"]'):
            href = urljoin(page_url, a["href"])
            m = ITEM_ID_RE.search(href)
            if not m:
                continue
            item_id = m.group(1)
            label = a.get("aria-label") or a.get("title") or ""
            if label and PRICE_RE.search(label):
                title, price, location = _split_label(label, a.get("title") or "")
            else:
                parts = [clean(s) for s in a.stripped_strings if clean(s)]
                title, price, location = _from_parts(parts)
                if not title and label:
                    title = clean(label)
            if not title:
                img = a.find("img")
                title = clean(img.get("alt")) if img else ""
            if item_id not in found or (not found[item_id].title and title):
                found[item_id] = Listing(
                    site=self.name,
                    id=item_id,
                    url=href.split("?")[0],
                    title=title,
                    price=price,
                    location=location,
                )
        return [l for l in found.values() if l.title]

    def detail_text(self, page) -> str:
        return own_text(first_text(page, ["main"], limit=8000))[:4000]
