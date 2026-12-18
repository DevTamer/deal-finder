from deal_finder.config import parse_search
from deal_finder.sites.base import looks_blocked, parse_price
from deal_finder.sites.craigslist import Craigslist
from deal_finder.sites.offerup import OfferUp, own_text

CL_STATIC = """
<ol class="cl-static-search-results">
  <li class="cl-static-search-result" title="Specialized Roubaix Comp 58cm">
    <a href="https://orangecounty.craigslist.org/bik/d/irvine-specialized-roubaix/7801234567.html">
      <div class="title">Specialized Roubaix Comp 58cm</div>
      <div class="details">
        <div class="price">$1,350</div>
        <div class="location">Irvine</div>
      </div>
    </a>
  </li>
  <li class="cl-static-search-result" title="WANTED roubaix">
    <a href="/bik/d/anaheim-wanted/7801234568.html">
      <div class="title">WANTED roubaix</div>
      <div class="details"><div class="price">$0</div><div class="location">Anaheim</div></div>
    </a>
  </li>
</ol>
"""

CL_JS = """
<div class="results">
  <div class="cl-search-result cl-search-view-mode-list" data-pid="7809999999" title="Roubaix Sport 61">
    <div class="result-node">
      <a class="main" href="https://losangeles.craigslist.org/lgb/bik/d/long-beach-roubaix/7809999999.html"><img alt=""></a>
      <a class="cl-app-anchor text-only posting-title" href="https://losangeles.craigslist.org/lgb/bik/d/long-beach-roubaix/7809999999.html">
        <span class="label">Roubaix Sport 61</span>
      </a>
      <span class="priceinfo">$1,100</span>
      <div class="meta">12/3<span class="separator">·</span>Long Beach</div>
    </div>
  </div>
</div>
"""

# Gallery view with the www.craigslist.org/view/d/ links, as served in December 2026.
CL_VIEW = """
<div class="cl-search-result cl-search-view-mode-gallery" data-pid="8008236276" title="Specialized Roubaix Elite SL2 APEX">
  <div class="gallery-card">
    <a class="main" href="https://www.craigslist.org/view/d/oceano-specialized-roubaix-elite-sl2/2mHLxDHiSgDUQ5P8T7koxK"><img alt=""></a>
    <a class="cl-app-anchor cl-search-anchor text-only posting-title" href="https://www.craigslist.org/view/d/oceano-specialized-roubaix-elite-sl2/2mHLxDHiSgDUQ5P8T7koxK">
      <span class="label">Specialized Roubaix Elite SL2 APEX</span>
    </a>
    <div class="meta"><span class="result-posted-date">12/16</span><span class="separator"></span><span class="result-location">Arroyo Grande</span></div>
    <span class="priceinfo">$300</span>
  </div>
</div>
<div class="cl-search-result cl-search-view-mode-gallery" data-pid="8008000001" title="Road Bike 2019">
  <div class="gallery-card">
    <a class="posting-title" href="https://www.craigslist.org/view/d/la-quinta-road-bike-2019/1ZdWJ8R6fohFe3qYWJ61oj"><span class="label">Road Bike 2019</span></a>
    <div class="meta"><span class="result-posted-date">11/29</span><span class="separator"></span></div>
  </div>
</div>
"""

# Labels as served in December 2026: no commas, "in" before the place, "Promoted" on ads.
OU_LABELS = """
<a href="/item/detail/aaa-1" title="2010 Specialized Roubaix SL2 58cm"
   aria-label="2010 Specialized Roubaix SL2 58cm $400  in Los Angeles, CA Promoted"><span>Promoted</span></a>
<a href="/item/detail/bbb-2" title="2022 Specialized Roubaix $2,000"
   aria-label="2022 Specialized Roubaix $2,000 $1,900  in Costa Mesa, CA "></a>
"""

OU_HTML = """
<div>
  <a href="/item/detail/abc123-def" aria-label="Specialized Roubaix Elite 58cm, $900, Fullerton, CA">
    <img alt="Specialized Roubaix Elite 58cm">
  </a>
  <a href="https://offerup.com/item/detail/999888?ref=search">
    <img alt="Trek Domane SL5">
    <span>$1,200</span><span>$1,400</span>
    <span>Trek Domane SL5 disc 58</span>
    <span>Anaheim, CA</span>
  </a>
  <a href="/item/detail/abc123-def"><span>duplicate anchor</span></a>
  <a href="/profile/123">not a listing</a>
</div>
"""


def test_parse_price():
    assert parse_price("$1,350") == 1350
    assert parse_price("Price: $ 900.50 obo") == 900.5
    assert parse_price("no price") is None


def test_craigslist_static():
    ls = Craigslist().parse_results(CL_STATIC, "https://orangecounty.craigslist.org/search/bia")
    assert [l.id for l in ls] == ["7801234567", "7801234568"]
    first = ls[0]
    assert first.title == "Specialized Roubaix Comp 58cm"
    assert first.price == 1350
    assert first.location == "Irvine"
    assert ls[1].url.startswith("https://orangecounty.craigslist.org/bik/d/")


def test_craigslist_js_markup():
    ls = Craigslist().parse_results(CL_JS, "https://losangeles.craigslist.org/search/bia")
    assert len(ls) == 1
    l = ls[0]
    assert (l.id, l.title, l.price, l.location) == ("7809999999", "Roubaix Sport 61", 1100, "Long Beach")


def test_craigslist_view_links():
    ls = Craigslist().parse_results(CL_VIEW, "https://orangecounty.craigslist.org/search/bia")
    assert [(l.id, l.title, l.price, l.location) for l in ls] == [
        ("8008236276", "Specialized Roubaix Elite SL2 APEX", 300, "Arroyo Grande"),
        ("8008000001", "Road Bike 2019", None, ""),
    ]
    assert ls[0].url.endswith("/2mHLxDHiSgDUQ5P8T7koxK")


def test_craigslist_urls():
    s = parse_search({
        "name": "r", "query": "roubaix", "sites": ["craigslist"],
        "craigslist_regions": ["orangecounty", "losangeles"], "craigslist_category": "bia",
        "min_price": 500, "max_price": 2000,
    })
    urls = Craigslist().search_urls(s)
    assert urls[0] == "https://orangecounty.craigslist.org/search/bia?query=roubaix&sort=date"  # price limits are checked locally
    assert urls[1].startswith("https://losangeles.craigslist.org/")


def test_offerup():
    ls = OfferUp().parse_results(OU_HTML, "https://offerup.com/search?q=roubaix")
    by_id = {l.id: l for l in ls}
    assert set(by_id) == {"abc123-def", "999888"}
    a = by_id["abc123-def"]
    assert (a.title, a.price, a.location) == ("Specialized Roubaix Elite 58cm", 900, "Fullerton, CA")
    b = by_id["999888"]
    assert b.price == 1200  # first price, not the struck-through one
    assert b.location == "Anaheim, CA"
    assert b.title == "Trek Domane SL5 disc 58"
    assert b.url == "https://offerup.com/item/detail/999888"


def test_offerup_labels():
    ls = OfferUp().parse_results(OU_LABELS, "https://offerup.com/search?q=roubaix")
    assert [(l.title, l.price, l.location) for l in ls] == [
        ("2010 Specialized Roubaix SL2 58cm", 400, "Los Angeles, CA"),
        ("2022 Specialized Roubaix $2,000", 1900, "Costa Mesa, CA"),
    ]


def test_offerup_detail_stops_before_other_listings():
    page = (
        "Specialized Roubaix SL4\nDescription\n\nSize 61. Similar items sold for more.\n\n"
        "Item location map\n\nRelated searches\nKids bikes\nSimilar items\nRoubaix frameset\n$575"
    )
    assert own_text(page) == "Specialized Roubaix SL4\nDescription\n\nSize 61. Similar items sold for more."
    assert own_text("Size 61") == "Size 61"


def test_block_detection():
    assert looks_blocked("Just a moment", "Please verify you are human")
    assert looks_blocked("blocked", "This IP has been automatically blocked.")
    assert not looks_blocked("roubaix - craigslist", "Specialized Roubaix $1,200 Irvine")
