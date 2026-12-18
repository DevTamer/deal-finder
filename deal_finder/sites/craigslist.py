"""Craigslist adapter.

Search URL: https://{region}.craigslist.org/search/{category}?query=...&sort=date
Category "bia" is bicycles, "sss" is all for-sale. Price limits are not sent: they are checked
locally, so the price history also covers listings outside the range.

The search page has two shapes:
  * static fallback markup: li.cl-static-search-result > a > .title / .price / .location
  * JS-rendered markup:     div.cl-search-result[data-pid] ... a.posting-title .label, .priceinfo
The parser keys off the posting URL so it survives most markup changes, then reads
title/price/location from the surrounding card. Posting URLs also have two shapes:
  * .../<post id>.html
  * https://www.craigslist.org/view/d/<slug>/<token>  (since late 2026; post id is in data-pid)
"""

from __future__ import annotations

import re
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup

from .base import Listing, PRICE_RE, clean, first_text, parse_price

POST_ID_RE = re.compile(r"/(\d{8,})\.html")
VIEW_PATH = "/view/d/"
CARD_CLASSES = ("cl-static-search-result", "cl-search-result", "result-row")


def _card_for(anchor):
    node = anchor
    for _ in range(6):
        node = node.parent
        if node is None or node.name in ("body", "html", "ol", "ul"):
            break
        classes = node.get("class") or []
        if any(c in CARD_CLASSES for c in classes):
            return node
    # Fallback: nearest ancestor that contains a price
    node = anchor
    for _ in range(4):
        if node.parent is None or node.parent.name in ("body", "html", "ol", "ul"):
            break
        node = node.parent
        if PRICE_RE.search(node.get_text(" ")):
            return node
    return anchor.parent or anchor


def _pick(card, selectors: tuple[str, ...]) -> str:
    for sel in selectors:
        el = card.select_one(sel)
        if el:
            txt = clean(el.get_text(" "))
            if txt:
                return txt
    return ""


class Craigslist:
    name = "craigslist"

    def search_urls(self, search) -> list[str]:
        qs = urlencode({"query": search.query, "sort": "date"})
        return [
            f"https://{region}.craigslist.org/search/{search.craigslist_category}?{qs}"
            for region in search.craigslist_regions
        ]

    def parse_results(self, html: str, page_url: str) -> list[Listing]:
        soup = BeautifulSoup(html, "html.parser")
        found: dict[str, Listing] = {}
        for a in soup.select("a[href]"):
            href = urljoin(page_url, a["href"])
            m = POST_ID_RE.search(href)
            if not m and VIEW_PATH not in href:
                continue
            card = _card_for(a)
            pid = m.group(1) if m else card.get("data-pid")
            if not pid:
                continue
            title = (
                _pick(card, (".title", ".posting-title .label", ".label", ".titlestring"))
                or clean(card.get("title"))
                or clean(a.get_text(" "))
            )
            price_text = _pick(card, (".price", ".priceinfo", ".result-price"))
            price = parse_price(price_text) if price_text else parse_price(card.get_text(" "))
            location = _pick(card, (".location", ".result-location", ".result-hood", ".supertitle"))
            if not location:
                meta = card.select_one(".meta")
                if meta and not meta.select_one(".result-posted-date"):
                    # meta looks like "12/3 · Irvine"; keep the part after the last separator
                    location = clean(meta.get_text(" ").split("·")[-1])

            existing = found.get(pid)
            if existing is None or (not existing.title and title):
                found[pid] = Listing(
                    site=self.name,
                    id=pid,
                    url=href.split("#")[0],
                    title=title,
                    price=price,
                    location=location.strip("() "),
                )
            elif existing.price is None and price is not None:
                existing.price = price
        return [l for l in found.values() if l.title]

    def detail_text(self, page) -> str:
        return first_text(page, ["#titletextonly", ".attrgroup", "#postingbody"])
