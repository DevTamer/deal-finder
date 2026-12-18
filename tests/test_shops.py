"""Shop stock, from trimmed answers seen in December 2026."""

import pytest

from deal_finder.config import ConfigError, ShopConfig, parse_search, parse_shop
from deal_finder.evaluate import prefilter
from deal_finder.sites import shops
from deal_finder.sites.base import BlockedError
from deal_finder.sites.shops import fetch_products, parse_lebel, parse_shopify, to_listing

SHOP = ShopConfig("Some Shop", "https://shop.example", ["road-bikes"], "Irvine")


def variant(id_, title, price, was=None, available=True):
    return {"id": id_, "title": title, "price": price, "compare_at_price": was, "available": available}


STOCK = {"products": [
    {"id": 1, "title": "Roubaix SL8 - Shimano Tiagra", "vendor": "Specialized", "handle": "sl8", "tags": ["ROAD"],
     "body_html": "<p>Fast <b>Turbo Pro</b> tires</p>", "variants": [
         variant(11, "Blue / 58", "2399.99"),
         variant(12, "Grey / 61", "2999.99", "0.00"),
         variant(13, "Red / 61", "2499.99", "3000.00"),
         variant(14, "Blue / 61", "1999.99", available=False)]},
    {"id": 2, "title": "2018 Specialized Roubaix Expert Size: 58cm (Preowned)", "vendor": "Specialized", "handle": "e",
     "tags": [], "body_html": None, "variants": [variant(21, "Default Title", "2799.00", "5000.00")]},
    {"id": 3, "title": "Specialized Roubaix Size: 61cm", "vendor": "Specialized", "handle": "sold", "tags": [],
     "body_html": "", "variants": [variant(31, "Default Title", "900.00", available=False)]},
    {"id": 4, "title": "Tarmac SL8 61", "vendor": "Specialized", "handle": "t", "tags": [],
     "body_html": "", "variants": [variant(41, "Default Title", "900.00")]},
]}

LEBEL = """
<a class="card-link" href="/products/cannondale-supersixevo-61cm-2024?x=1"><div class="info">
  <span class="condition">Certified Pre-Owned</span><p class="title">Cannondale SuperSix Evo - 2024, 61 cm</p>
  <div class="prices"><span class="price">$2,150.00</span><span class="compare-at">$3,750.00</span></div></div></a>
<a href="/products/about-our-bikes">Read more</a>
"""


def search(**changes):
    return parse_search({"name": "s", "query": "specialized roubaix", "sites": ["shops"], "shop_sizes": [61]} | changes)


def found(products, s):
    return [l for p in products if (l := to_listing(p, SHOP, s))]


def test_one_listing_per_bike_at_the_cheapest_matching_size_in_stock():
    [l] = found(parse_shopify(STOCK, SHOP.url), search())
    assert (l.site, l.id, l.price) == ("shops", "1-61", 2499.99)
    assert l.title == "Specialized Roubaix SL8 - Shimano Tiagra (Red / 61)"
    assert l.url == "https://shop.example/products/sl8?variant=13"
    assert l.location == "Some Shop, Irvine"
    assert "Red / 61, $2,499.99 (list price $3,000.00)" in l.description
    assert "Grey / 61, $2,999.99\n" in l.description and "58" not in l.description


def test_size_can_be_in_the_title_or_not_asked_for():
    stock = parse_shopify(STOCK, SHOP.url)
    assert [l.price for l in found(stock, search(shop_sizes=["58"]))] == [2399.99, 2799]
    assert [l.id for l in found(stock, search(shop_sizes=[]))] == ["1", "2"]
    assert found(stock, search(shop_sizes=["6"])) == []


def test_excluded_words_ignore_shop_marketing_text():
    [l] = found(parse_shopify(STOCK, SHOP.url), search(exclude_any=["turbo"]))
    assert "Turbo" in l.description and prefilter(l, search(exclude_any=["turbo"]))[0]
    assert not prefilter(l, search(exclude_any=["tiagra"]))[0]


def test_lebel_cards():
    [l] = found(parse_lebel(LEBEL, SHOP.url), search(query="supersix"))
    assert l.title == "Certified Pre-Owned Cannondale SuperSix Evo - 2024, 61 cm"
    assert (l.price, l.url) == (2150, "https://shop.example/products/cannondale-supersixevo-61cm-2024")
    assert l.description == ""  # read from its page later


@pytest.fixture
def web(monkeypatch):
    """Answers requests from a list of (status, json), and records what was asked."""
    import httpx

    answers, asked = [], []

    def handler(request):
        asked.append(str(request.url))
        status, body = answers.pop(0)
        return httpx.Response(status, json=body)

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return answers, asked


def test_fetch_reads_every_page_and_pauses_between(web, monkeypatch):
    answers, asked = web
    monkeypatch.setattr(shops, "SHOPIFY_PAGE", 4)
    answers += [(200, STOCK), (200, {"products": []})]
    pauses = []
    assert [p.id for p in fetch_products(SHOP, lambda: pauses.append(1))] == ["1", "2", "4"]
    assert asked == [f"https://shop.example/collections/road-bikes/products.json?limit=4&page={n}" for n in (1, 2)]
    assert len(pauses) == 1


def test_refused_request_counts_as_a_block(web):
    web[0].append((429, {}))
    with pytest.raises(BlockedError):
        fetch_products(SHOP, lambda: None)


@pytest.mark.parametrize("bad", [{"url": "http://shop.example"}, {"collections": ["a/b"]}, {"feed": "x"}, {"name": ""}])
def test_bad_shops_are_refused(bad):
    good = {"name": "Some Shop", "url": "https://shop.example/", "collections": ["road-bikes"]}
    assert parse_shop(good).url == "https://shop.example"
    with pytest.raises(ConfigError):
        parse_shop(good | bad)
