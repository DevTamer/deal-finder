"""Whole runs through cli.main, with the browser, Claude and ntfy faked."""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from deal_finder import cli
from deal_finder.sites.base import BlockedError, Listing
from deal_finder.sites.shops import Offer, Product
from deal_finder.store import Store


class FakeSite:
    name = "craigslist"

    def __init__(self):
        self.price = 1500.0

    def search_urls(self, search):
        return ["https://x/search"]

    def parse_results(self, html, page_url):
        return [Listing("craigslist", "1", "https://x/1.html", "Roubaix 58", self.price)]

    def detail_text(self, page):
        return "58cm, 105, disc"


class NoReply(Exception):
    """Like httpx.ConnectError: no response attribute."""


class Rejected(Exception):
    """Like httpx.HTTPStatusError: the server answered."""

    response = object()


class World:
    """What a run sees outside the process, and what it did."""

    def __init__(self, path):
        self.config = path / "config.yaml"
        self.db_path = path / "deals.db"
        self.site = FakeSite()
        self.score = 9
        self.blocked = False
        self.ntfy_error = None
        self.attempts = 0
        self.sent = []

    def run(self, *flags):
        assert cli.main(["--config", str(self.config), "run", *flags]) == 0

    def rows(self, sql):
        db = sqlite3.connect(self.db_path)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.config.write_text(
        "ntfy: {topic: t}\nsearches:\n"
        "  - {name: Roubaix, query: roubaix, sites: [craigslist], min_price: 500, max_price: 2000}\n"
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    @contextmanager
    def fake_browser(cfg, headless=None):
        yield None

    def fake_load(page, url, cfg, scroll_steps=3):
        if w.blocked:
            raise BlockedError("captcha")
        return ""

    class FakeEvaluator:
        def __init__(self, cfg):
            pass

        def evaluate(self, l, s):
            return {"score": w.score, "is_match": True, "verdict": "good deal"}

    def fake_send(cfg, payload):
        w.attempts += 1
        if w.ntfy_error:
            raise w.ntfy_error
        w.sent.append((payload["topic"], payload["title"]))

    monkeypatch.setattr(cli, "open_browser", fake_browser)
    monkeypatch.setattr(cli, "get_page", lambda ctx: None)
    monkeypatch.setattr(cli, "load", fake_load)
    monkeypatch.setattr(cli, "pause", lambda *a, **k: None)
    monkeypatch.setattr(cli, "Evaluator", FakeEvaluator)
    monkeypatch.setattr(cli.notify, "send", fake_send)
    monkeypatch.setitem(cli.SITES, "craigslist", w.site)
    return w


NEW = ("t", "$1,500 Roubaix 58")
DROP = ("t", "Price drop $1,500 to $1,000: Roubaix 58")


def test_dry_run_does_not_use_up_a_new_listing(world):
    world.run("--dry-run")
    assert world.sent == []
    assert world.rows("SELECT * FROM listings") == []
    world.run()
    world.run()
    assert world.sent == [NEW]


def test_dry_run_does_not_use_up_a_price_drop(world):
    world.run()
    world.site.price = 1000.0
    world.run("--dry-run")
    assert world.sent == [NEW]
    world.run()
    assert world.sent == [NEW, DROP]


def test_block_in_dry_run_still_starts_cooldown(world):
    world.blocked = True
    world.run("--dry-run")
    assert world.sent == []
    world.blocked = False
    world.run()
    assert world.sent == []  # site skipped
    assert world.rows("SELECT kind FROM events") == [("blocked",)]


def test_failed_alerts_are_retried_once_ntfy_is_back(world):
    world.ntfy_error = NoReply("down")
    world.run()
    world.site.price = 1000.0
    world.run()
    assert world.sent == []
    world.run("--dry-run")  # must not send or drop the queue
    world.ntfy_error = None
    world.run()
    world.run()
    assert world.sent == [NEW, DROP]
    assert world.rows("SELECT * FROM pending_alerts") == []


def test_retry_stops_early_only_when_the_server_is_unreachable(world):
    store = Store(world.db_path)
    for title in ("a", "b", "c"):
        store.queue_alert({"topic": "old", "title": title})
    store.close()
    world.score = 1  # this run adds no alert of its own

    world.ntfy_error = NoReply("down")
    world.run()
    assert world.attempts == 1
    world.ntfy_error = Rejected("400")
    world.run()
    assert world.attempts == 1 + 3
    world.ntfy_error = None
    world.run()
    assert world.sent == [("t", "a"), ("t", "b"), ("t", "c")]  # current topic, oldest first


def test_stale_alerts_are_dropped(world, capsys):
    store = Store(world.db_path)
    store.queue_alert({"topic": "t", "title": "old bike"})
    old = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat(timespec="seconds")
    store.db.execute("UPDATE pending_alerts SET at=?", (old,))
    store.db.commit()
    store.close()
    world.score = 1
    world.run()
    assert world.sent == []
    assert world.rows("SELECT * FROM pending_alerts") == []
    assert "giving up" in capsys.readouterr().out


def test_listing_waits_when_no_detail_page_is_left(world):
    with world.config.open("a") as fh:
        fh.write("max_detail_pages_per_run: 0\n")
    world.run()
    assert world.sent == []
    assert world.rows("SELECT evaluated_at FROM listings") == [(None,)]


@pytest.mark.parametrize("held_back_by", ["evaluation cap", "detail page cap", "claude error"])
def test_price_drop_is_rescored_even_if_the_first_try_is_held_back(world, monkeypatch, held_back_by):
    world.score = 3
    world.run()
    world.site.price = 1000.0
    world.score = 9
    config = world.config.read_text()
    with monkeypatch.context() as m:
        if held_back_by == "evaluation cap":
            world.config.write_text(config + "claude: {max_evaluations_per_run: 0}\n")
        elif held_back_by == "detail page cap":
            world.config.write_text(config + "max_detail_pages_per_run: 0\n")
        else:
            def fail(*args):
                raise RuntimeError("overloaded")
            m.setattr(cli.Evaluator, "evaluate", fail)
        world.run()
    assert world.sent == []
    assert world.rows("SELECT evaluated_at, score, verdict, evaluation FROM listings") == [(None,) * 4]

    world.config.write_text(config)
    world.run()
    world.run()
    assert world.sent == [("t", "$1,000 Roubaix 58")]


def test_run_records_price_changes_and_description(world):
    for price in (1500.0, 1500.0, 1000.0, None, 1000.0, 1200.0):
        world.site.price = price
        world.run()
    assert world.rows("SELECT site, listing_id, price FROM price_history ORDER BY id") == [
        ("craigslist", "1", 1500.0), ("craigslist", "1", 1000.0), ("craigslist", "1", 1200.0),
    ]
    assert world.rows("SELECT description FROM listings") == [("58cm, 105, disc",)]


def test_old_database_is_upgraded_once(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute(
        """CREATE TABLE listings (site TEXT NOT NULL, id TEXT NOT NULL, search TEXT, url TEXT, title TEXT,
           location TEXT, price REAL, first_price REAL, first_seen TEXT, last_seen TEXT, evaluated_at TEXT,
           score REAL, verdict TEXT, evaluation TEXT, notified_at TEXT, PRIMARY KEY (site, id))"""
    )
    db.executemany(
        "INSERT INTO listings (site, id, price, first_price, first_seen, last_seen) VALUES ('craigslist',?,?,?,'d1','d2')",
        [("same", 900, 900), ("dropped", 800, 1000), ("unpriced", None, None), ("priced-later", 700, None)],
    )
    db.commit()
    db.close()
    for _ in range(2):
        s = Store(path)
        rows = s.db.execute("SELECT listing_id, at, price FROM price_history ORDER BY listing_id, id").fetchall()
        s.close()
        assert [tuple(r) for r in rows] == [
            ("dropped", "d1", 1000), ("dropped", "d2", 800), ("priced-later", "d2", 700), ("same", "d1", 900),
        ]


SHOP_CONFIG = """
ntfy: {topic: t}
shops:
  - {name: Good Shop, url: "https://good.example", collections: [bikes]}
  - {name: Bad Shop, url: "https://bad.example", collections: [bikes]}
  - {name: Off, url: "https://off.example", collections: [bikes], enabled: false}
searches:
  - {name: A, query: roubaix, sites: [shops], sizes: [61], max_price: 3000}
  - {name: B, query: roubaix, sites: [shops], sizes: [58], max_price: 3000}
"""


def test_shops_are_fetched_once_and_blocked_one_by_one(world, monkeypatch):
    fetched = []

    def fake_fetch(shop, pause):
        fetched.append(shop.name)
        if shop.name == "Bad Shop":
            raise BlockedError("429")
        return [Product("7", "Roubaix SL8", "Turbo tires", [Offer("61", 2500.0, 3000.0, "https://good.example/7")])]

    world.config.write_text(SHOP_CONFIG)
    monkeypatch.setattr(cli, "fetch_products", fake_fetch)
    world.run()
    assert fetched == ["Good Shop", "Bad Shop"]  # two searches, one download each, and not the disabled one
    assert world.sent == [("t", "deal-finder paused Bad Shop"), ("t", "$2,500 Roubaix SL8 (61)")]
    assert world.rows("SELECT site, id, location FROM listings") == [("shops", "7-61", "Good Shop")]

    world.run()
    assert len(fetched) == 2  # checked recently
    world.run("--site", "shops")
    assert fetched[2:] == ["Good Shop"]  # asked for by name, but the blocked one stays paused


class ManySite(FakeSite):
    """A site with several listings, which notes the pages opened."""

    def __init__(self, name, titles):
        self.name, self.titles = name, titles

    def search_urls(self, search):
        return [f"https://{self.name}/search"]

    def parse_results(self, html, page_url):
        return [Listing(self.name, str(i), f"https://{self.name}/{i}", t, 1000.0) for i, t in enumerate(self.titles)]


@pytest.fixture
def two_sites(world, monkeypatch):
    world.score = 1
    world.config.write_text(
        "ntfy: {topic: t}\nmax_detail_pages_per_run: 3\nsearches:\n"
        "  - {name: A, query: specialized roubaix, sites: [craigslist, offerup], sizes: [61]}\n"
        "  - {name: B, query: roubaix, sites: [craigslist]}\n"
    )
    monkeypatch.setitem(cli.SITES, "craigslist", ManySite(
        "craigslist", ["Specialized Roubaix 54cm", "Specialized bike", "Specialized Roubaix", "Specialized Roubaix Pro"]))
    monkeypatch.setitem(cli.SITES, "offerup", ManySite(
        "offerup", ["Specialized Roubaix", "Road bike", "Roubaix 61cm"]))
    world.opened, world.fail = [], {}

    def fake_load(page, url, cfg, scroll_steps=3):
        if not url.endswith("/search"):
            world.opened.append(url.removeprefix("https://"))
            if error := world.fail.get(url.removeprefix("https://")):
                raise error
        return ""

    monkeypatch.setattr(cli, "load", fake_load)
    return world


def test_pages_go_to_the_likeliest_listings_of_all_sites(two_sites):
    two_sites.run("--search", "A")
    assert two_sites.opened == ["offerup/2", "offerup/0", "craigslist/2"]
    two_sites.run("--search", "A")
    assert two_sites.opened[3:] == ["craigslist/3", "craigslist/1", "offerup/1"]
    two_sites.run("--search", "A")
    assert len(two_sites.opened) == 6  # the 54cm one is never opened


def test_a_listing_found_by_two_searches_is_judged_once(two_sites):
    two_sites.score = 9
    two_sites.config.write_text(two_sites.config.read_text().replace("per_run: 3", "per_run: 20"))
    two_sites.run()
    assert sorted(two_sites.opened) == sorted(set(two_sites.opened))
    assert len(two_sites.sent) == 7  # one each; the 54cm one through B, which takes any size


def test_a_block_while_judging_stops_only_that_site(two_sites):
    two_sites.fail["offerup/2"] = BlockedError("captcha")
    two_sites.run("--search", "A")
    assert two_sites.opened == ["offerup/2", "craigslist/2", "craigslist/3"]
    assert two_sites.sent == [("t", "deal-finder paused offerup")]
    two_sites.run("--search", "A")
    assert two_sites.opened[3:] == ["craigslist/1"]


def test_a_page_that_fails_counts_towards_the_cap_and_is_tried_again(two_sites):
    two_sites.fail["offerup/2"] = TimeoutError("slow")
    two_sites.run("--search", "A")
    assert two_sites.opened == ["offerup/2", "offerup/0", "craigslist/2"]
    two_sites.fail.clear()
    two_sites.run("--search", "A")
    assert two_sites.opened[3] == "offerup/2"


def test_no_page_is_opened_once_the_evaluations_are_used_up(two_sites):
    two_sites.config.write_text(two_sites.config.read_text() + "claude: {max_evaluations_per_run: 1}\n")
    two_sites.run("--search", "A")
    assert two_sites.opened == ["offerup/2"]
