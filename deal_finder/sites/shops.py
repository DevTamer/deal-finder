"""Bike shops that publish their stock. Plain HTTP requests, no browser.

Two kinds of feed, set per shop in config.yaml:
  * shopify: https://<shop>/collections/<collection>/products.json, which Shopify shops serve
  * lebel:   the collection pages of lebelbicycles.com, which has no such feed

A shop lists one product with many sizes, so a search can name the sizes it wants
(shop_sizes). Each product becomes one listing, at its cheapest matching size in stock.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .base import BlockedError, Listing, clean, first_text, looks_blocked, parse_price

USER_AGENT = "deal-finder/0.1 (personal price watcher)"
SHOPIFY_PAGE = 250  # the most Shopify returns at once
MAX_PAGES = 10      # per collection
BLOCK_STATUS = {403, 429, 430}  # 430 is Shopify's own "too many requests"


@dataclass
class Offer:
    """One size and color of a product, in stock."""

    name: str  # "Dove Grey / 61", or "" when the product comes in one version
    price: float | None
    was: float | None
    url: str


@dataclass
class Product:
    id: str
    title: str
    text: str
    offers: list[Offer] = field(default_factory=list)


def _money(value) -> float | None:
    try:
        return float(value) or None  # shops write "0.00" for "no earlier price"
    except (TypeError, ValueError):
        return None


def parse_shopify(data: dict, shop_url: str) -> list[Product]:
    found = []
    for p in data["products"]:
        url = f"{shop_url}/products/{p['handle']}"
        offers = [
            Offer(
                name="" if v["title"] == "Default Title" else clean(v["title"]),
                price=_money(v["price"]), was=_money(v.get("compare_at_price")),
                url=f"{url}?variant={v['id']}",
            )
            for v in p["variants"] if v["available"]
        ]
        if not offers:
            continue
        title, vendor = clean(p["title"]), clean(p.get("vendor"))
        if vendor.lower() not in title.lower():
            title = f"{vendor} {title}"  # some shops leave the brand out of the title
        body = clean(BeautifulSoup(p.get("body_html") or "", "html.parser").get_text(" "))
        tags = ", ".join(p.get("tags") or [])
        found.append(Product(str(p["id"]), title, f"Shop tags: {tags or 'none'}\n{body}", offers))
    return found


def parse_lebel(html: str, shop_url: str) -> list[Product]:
    found = []
    for a in BeautifulSoup(html, "html.parser").select('a[href*="/products/"]'):
        title, price = a.select_one(".title"), a.select_one(".price")
        if not title or not price:
            continue
        url = urljoin(shop_url, a["href"]).split("?")[0]
        was, condition = a.select_one(".compare-at"), a.select_one(".condition")
        name = " ".join(clean(t.get_text(" ")) for t in (condition, title) if t)
        offer = Offer("", parse_price(price.get_text()), parse_price(was.get_text()) if was else None, url)
        found.append(Product(url.rsplit("/", 1)[-1], name, "", [offer]))
    return found


def _mentions(text: str, term: str) -> bool:
    """'61' is in 'Grey / 61' and 'Size: 61cm', but not in '1961' or '6.1'."""
    return re.search(rf"(?<![a-z0-9.]){re.escape(term.lower())}(?:\s?cm)?(?![a-z0-9])", text.lower()) is not None


def to_listing(product: Product, shop, search) -> Listing | None:
    """The product as this search sees it, or None when it is something else or the wrong size."""
    if not all(_mentions(product.title, word) for word in search.query.split()):
        return None
    sizes = search.shop_sizes
    offers = [o for o in product.offers if not sizes or any(_mentions(f"{product.title} {o.name}", s) for s in sizes)]
    if not offers:
        return None
    best = min(offers, key=lambda o: o.price if o.price is not None else float("inf"))
    facts = [f"Sold by a shop: {shop.name}, {shop.location}"]
    facts += [
        f"In stock: {o.name or 'one version'}, {f'${o.price:,.2f}' if o.price else 'price not stated'}"
        + (f" (list price ${o.was:,.2f})" if o.was and o.price and o.was > o.price else "")
        for o in offers[:12]
    ]
    return Listing(
        site="shops",
        # Searches for different sizes see different prices, so they must not share a row.
        id="-".join([product.id, *sizes]),
        url=best.url,
        title=f"{product.title} ({best.name})" if best.name else product.title,
        price=best.price,
        location=", ".join(filter(None, (shop.name, shop.location))),
        # Without its own text the listing page is opened for it, like on the other sites.
        description="\n".join([*facts, product.text])[:4000] if product.text else "",
        search=search.name,
    )


def _get(client, url: str, params: dict):
    r = client.get(url, params=params)
    if r.status_code in BLOCK_STATUS:
        raise BlockedError(f"{url} answered {r.status_code}")
    return r


def fetch_products(shop, pause: Callable[[], None]) -> list[Product]:
    """Everything in stock in the shop's collections."""
    import httpx

    found: dict[str, Product] = {}
    first = True
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
        for collection in shop.collections:
            for number in range(1, MAX_PAGES + 1):
                if not first:
                    pause()
                first = False
                base = f"{shop.url}/collections/{collection}"
                if shop.feed == "shopify":
                    r = _get(client, f"{base}/products.json", {"limit": SHOPIFY_PAGE, "page": number})
                    r.raise_for_status()
                    data = r.json()
                    products, last = parse_shopify(data, shop.url), len(data["products"]) < SHOPIFY_PAGE
                else:
                    r = _get(client, base, {"page": number})
                    if r.status_code == 404 and number > 1:
                        break  # past the last page
                    r.raise_for_status()
                    soup = BeautifulSoup(r.text, "html.parser")
                    title = soup.title.get_text() if soup.title else ""
                    products = parse_lebel(r.text, shop.url)
                    if not products and looks_blocked(title, soup.get_text(" ")[:3000]):
                        raise BlockedError(f"Block or CAPTCHA page at {base}")
                    last = not products
                for p in products:
                    found.setdefault(p.id, p)
                if last:
                    break
    return list(found.values())


class Shops:
    name = "shops"

    def detail_text(self, page) -> str:
        """Only for feeds that do not include the text of the listing."""
        text = first_text(page, ["main"], limit=12000)
        start = text.find("Condition:")  # skips payment plans and other prices
        end = text.find("Shipping & Assembly")
        return text[max(start, 0): end if end > start else None].strip()[:4000]
