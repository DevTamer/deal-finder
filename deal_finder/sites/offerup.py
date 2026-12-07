"""OfferUp adapter.

Search URL: https://offerup.com/search?q=<query>
Location and radius come from the signed-in profile (set them once during
`deal-finder login`). Price filtering happens locally; add URL parameters via
`offerup_params` in config.yaml if you confirm OfferUp honors them.

Result cards are anchors to /item/detail/<id>. Their aria-label (or title)
usually reads "Title, $Price, City, ST"; otherwise we fall back to card text.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup

from .base import Listing, PRICE_RE, clean, first_text, parse_price

ITEM_ID_RE = re.compile(r"/item/detail/([A-Za-z0-9_-]+)")
CITY_STATE_RE = re.compile(r"^[A-Za-z .'-]+,\s?[A-Z]{2}$")


def _split_label(label: str) -> tuple[str, float | None, str]:
    """'Specialized Roubaix 58cm, $1,200, Irvine, CA' -> (title, 1200.0, 'Irvine, CA')"""
    m = PRICE_RE.search(label)
    if not m:
        return clean(label), None, ""
    title = label[: m.start()].strip(" ,|-")
    location = label[m.end():].strip(" ,|-")
    return clean(title), parse_price(m.group(0)), clean(location)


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
        else:
            rest.append(part)
    title = max(rest, key=len) if rest else ""
    return title, price, location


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
                title, price, location = _split_label(label)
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
        return first_text(page, ["main"], limit=4000)
