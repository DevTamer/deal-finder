import pytest

from deal_finder.config import load_config, parse_search
from deal_finder.evaluate import Promise, parse_evaluation, prefilter, promise, require_discount
from deal_finder.notify import deal_payload
from deal_finder.sites.base import Listing
from deal_finder.store import Store


def L(**kw):
    base = dict(site="craigslist", id="1", url="https://x/1.html", title="Specialized Roubaix 58", price=1200.0)
    base.update(kw)
    return Listing(**base)


SEARCH = parse_search({
    "name": "Roubaix", "query": "roubaix", "sites": ["craigslist"],
    "min_price": 500, "max_price": 2000,
    "exclude_any": ["wanted", "frame only", "e-bike"],
})


def test_prefilter_price_and_terms():
    assert prefilter(L(), SEARCH)[0]
    assert not prefilter(L(price=300), SEARCH)[0]
    assert not prefilter(L(price=2500), SEARCH)[0]
    assert not prefilter(L(title="WANTED: Roubaix"), SEARCH)[0]
    assert not prefilter(L(title="Roubaix", description="Selling frame only, no wheels"), SEARCH)[0]
    # word boundaries: "unwanted" should not trip "wanted"
    assert prefilter(L(title="Roubaix, unwanted gift"), SEARCH)[0]
    # unknown price passes so Claude can look at it
    assert prefilter(L(price=None), SEARCH)[0]


def test_store_new_seen_drop(tmp_path):
    s = Store(tmp_path / "t.db")
    assert s.upsert(L()).status == "new"
    assert s.upsert(L()).status == "seen"
    r = s.upsert(L(price=1000.0))
    assert r.status == "price_drop" and r.old_price == 1200
    assert not r.evaluated
    s.save_evaluation(L(), {"score": 8, "verdict": "good deal"})
    s.mark_notified(L())
    r = s.upsert(L(price=1000.0))
    assert r.status == "seen" and r.evaluated and r.notified and r.score == 8


def test_store_cooldown(tmp_path):
    s = Store(tmp_path / "t.db")
    assert not s.in_cooldown("offerup", 12)
    s.log_event("blocked", "offerup", "Roubaix", "captcha")
    assert s.in_cooldown("offerup", 12)
    assert not s.in_cooldown("craigslist", 12)


def test_parse_evaluation():
    text = 'Here you go:\n{"is_match": true, "score": "8.5", "verdict": "good deal", "reason": "ok"}'
    e = parse_evaluation(text)
    assert e["score"] == 8.5 and e["is_match"]
    e = parse_evaluation('{"is_match": false, "score": 9}')
    assert e["score"] == 4  # non-matches are capped
    with pytest.raises(ValueError):
        parse_evaluation("no json here")


def test_deal_payload():
    p = deal_payload("topic", L(search="Roubaix", location="Irvine"), {
        "score": 9, "verdict": "great deal", "model": "2020 Roubaix Sport", "size": "58",
        "estimated_fair_price": 1600, "reason": "Under market.", "questions_for_seller": ["Any crashes?"],
    })
    assert p["topic"] == "topic"
    assert p["title"] == "$1,200 Specialized Roubaix 58"
    assert p["priority"] == 5 and "fire" in p["tags"]
    assert p["click"] == "https://x/1.html"
    assert "Est. fair price: $1,600" in p["message"]
    assert "Ask: Any crashes?" in p["message"]

    drop = deal_payload("topic", L(price=999.0), None, "price_drop", 1200.0)
    assert drop["title"].startswith("Price drop $1,200 to $999")


def test_example_config_loads():
    from pathlib import Path

    cfg = load_config(Path(__file__).parent.parent / "config.example.yaml")
    assert {s.name for s in cfg.searches} >= {"Roubaix"}
    assert cfg.browser.profile_dir.name == ".chrome-profile"
    assert "58-61" in cfg.searches[0].criteria


def test_full_price_is_not_a_deal():
    def score(price, fair, score=8):
        return require_discount({"score": score, "verdict": "good deal", "estimated_fair_price": fair}, price, 10)

    assert score(2499.99, 2500)["score"] == 6 and score(2499.99, 2500)["verdict"] == "fair"
    assert score(2251, 2500)["score"] == 6
    assert score(2250, 2500)["score"] == 8 and score(2250, 2500)["verdict"] == "good deal"
    assert score(2500, 2500, score=3) == {"score": 3, "verdict": "good deal", "estimated_fair_price": 2500}
    assert score(None, 2500)["score"] == score(2500, None)["score"] == score(2500, "?")["score"] == 8


SIZED = parse_search({"name": "R", "query": "specialized roubaix", "sites": ["offerup", "shops"], "sizes": [61]})


@pytest.mark.parametrize("title, size", [
    ("Specialized Roubaix 2015 54cm", "54"), ("Roubaix SL2 48Cm Shimano 105", "48"), ("Roubaix Pro (52cm)", "52"),
    ("Roubaix size \u201c52\u201d", "52"), ("Roubaix, Size - 58cm, 2025", "58"), ("Roubaix Size 54 LARGE", "54"),
    ("Roubaix elite 56.5 cm", "56.5"),
])
def test_prefilter_skips_titles_with_another_size(title, size):
    assert prefilter(L(title=title), SIZED) == (False, f"title says size {size}")


@pytest.mark.parametrize("title", [
    "2020 Specialized Roubaix Comp - 61cm Road Bike", "Roubaix size 61", "Roubaix 58cm and 61cm, pick one",
    "Specialized Roubaix", "Roubaix X-Large", "2021 56 Specialized Roubaix",  # a bare number could be anything
    "Roubaix with 42cm bars", "Roubaix 172.5mm cranks", "Roubaix 6061 aluminum",
])
def test_prefilter_keeps_titles_that_might_be_the_right_size(title):
    assert prefilter(L(title=title), SIZED)[0]


def test_size_check_needs_wanted_sizes_in_numbers():
    title = L(title="Roubaix 54cm")
    assert prefilter(title, SEARCH)[0]
    assert prefilter(title, parse_search({"name": "R", "query": "roubaix", "sizes": ["M"]}))[0]
    assert prefilter(L(site="shops", title="Roubaix 54cm"), SIZED)[0]  # the shop was asked for 61 already


def test_promise_orders_titles():
    titles = ["2021 56 Specialized Roubaix", "Specialized Bike", "Specialized Roubaix", "Roubaix 61cm"]
    assert [promise(L(title=t), SIZED) for t in titles] == [
        Promise.MAYBE_OTHER_SIZE, Promise.UNCLEAR, Promise.RIGHT_NAME, Promise.RIGHT_SIZE,
    ]
    assert promise(L(site="shops", title="Specialized Roubaix SL8"), SIZED) == Promise.RIGHT_SIZE


def test_old_name_for_sizes_is_refused():
    with pytest.raises(ValueError, match="now called sizes"):
        parse_search({"name": "R", "query": "roubaix", "shop_sizes": ["61"]})
