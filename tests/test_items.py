import difflib
import shutil
import sqlite3
from pathlib import Path

import pytest

from deal_finder.config import load_config
from deal_finder.items import ItemError, remove_item, save_item
from deal_finder.lock import hold_lock
from deal_finder.sites.base import Listing
from deal_finder.store import Store
from deal_finder.web import item_info, typical_price

EXAMPLE = Path(__file__).parent.parent / "config.example.yaml"


@pytest.fixture
def path(tmp_path):
    return Path(shutil.copy(EXAMPLE, tmp_path / "config.yaml"))


def form(path, of="Roubaix", **changes):
    """What the page sends back when only `changes` were edited."""
    search = next(s for s in load_config(path).searches if s.name == of)
    info = item_info(search, [])
    del info["typical"]
    return info | changes


def save(path, was, fields, **kw):
    save_item(path, path.parent / "deals.db", was, fields, **kw)
    return {s.name: s for s in load_config(path).searches}


def changed_lines(path):
    diff = difflib.unified_diff(EXAMPLE.read_text().splitlines(), path.read_text().splitlines(), lineterm="", n=0)
    return [l for l in diff if l[0] in "+-" and not l.startswith(("+++", "---"))]


def test_saving_without_changes_leaves_the_file_alone(path):
    for name in ("Roubaix", "Domane", "Giant Defy"):
        save(path, name, form(path, name))
    assert path.read_text() == EXAMPLE.read_text()


def test_small_edit_touches_only_its_line(path):
    save(path, "Roubaix", form(path, max_price=2500))
    assert changed_lines(path) == ["-    max_price: 2000", "+    max_price: 2500"]


def test_criteria_can_change_for_one_item_or_for_all_that_share_it(path):
    before = load_config(path).searches[0].criteria
    one = save(path, "Roubaix", form(path, criteria="58 cm only.\n\nDisc brakes."))
    assert one["Roubaix"].criteria.strip() == "58 cm only.\n\nDisc brakes."
    assert {one[n].criteria for n in ("Domane", "Synapse", "Giant Defy")} == {before}

    every = save(path, "Domane", form(path, "Domane", criteria="60 cm."), share_criteria=True)
    assert [every[n].criteria.strip() for n in ("Domane", "Synapse", "Giant Defy")] == ["60 cm."] * 3
    assert every["Roubaix"].criteria.strip() == "58 cm only.\n\nDisc brakes."
    assert path.read_text().count("60 cm.") == 1  # still one shared copy


def test_add_then_remove(path):
    new = form(path, name="Scope: 4 channel", query="rigol ds1054z", min_price=None, max_price=300,
               include_any=["no", "58", "rigol"], exclude_any=[], criteria="", craigslist_category="sss")
    items = save(path, None, new)
    added = items["Scope: 4 channel"]
    assert (added.query, added.min_price, added.max_price) == ("rigol ds1054z", None, 300)
    assert added.include_any == ["no", "58", "rigol"]  # not read as false and a number
    assert len(items) == 5
    remove_item(path, "Scope: 4 channel")
    assert path.read_text() == EXAMPLE.read_text()


def test_removing_the_item_that_holds_shared_criteria_keeps_it_for_the_rest(path):
    before = load_config(path).searches[0].criteria
    remove_item(path, "Roubaix")
    left = load_config(path).searches
    assert [s.name for s in left] == ["Domane", "Synapse", "Giant Defy"]
    assert {s.criteria for s in left} == {before}


def test_last_item_stays(path):
    for name in ("Roubaix", "Domane", "Synapse"):
        remove_item(path, name)
    with pytest.raises(ItemError, match="only item"):
        remove_item(path, "Giant Defy")


def test_rename_takes_the_listings_along_but_not_during_a_run(path):
    s = Store(path.parent / "deals.db")
    s.upsert(Listing("craigslist", "1", "https://x/1.html", "Roubaix", 900.0, search="Roubaix"))
    s.close()
    with hold_lock(path.parent), pytest.raises(ItemError, match="in progress"):
        save(path, "Roubaix", form(path, name="Road bike"))
    assert path.read_text() == EXAMPLE.read_text()
    save(path, "Roubaix", form(path, name="Road bike"))
    db = sqlite3.connect(path.parent / "deals.db")
    assert db.execute("SELECT search FROM listings").fetchall() == [("Road bike",)]
    db.close()


@pytest.mark.parametrize("changes, message", [
    ({"name": " "}, "name"),
    ({"name": "Domane"}, "already"),
    ({"query": ""}, "search words"),
    ({"sites": []}, "site"),
    ({"min_price": 900, "max_price": 100}, "above"),
    ({"min_price": -1}, "negative"),
    ({"max_price": "2000"}, "wrong type"),
    ({"craigslist_regions": ["evil.example/"]}, "region"),
    ({"craigslist_regions": []}, "region"),
    ({"craigslist_category": "../x"}, "category"),
])
def test_bad_input_is_explained_and_changes_nothing(path, changes, message):
    with pytest.raises(ItemError, match=message):
        save(path, "Roubaix", form(path, **changes))
    assert path.read_text() == EXAMPLE.read_text()


def test_unknown_item(path):
    with pytest.raises(ItemError, match="Reload"):
        remove_item(path, "Gone")


def test_typical_price_ignores_excluded_words_but_not_the_price_range(path, tmp_path):
    search = load_config(path).searches[0]  # 500 to 2000, excludes "frame only"
    s = Store(tmp_path / "t.db")
    def see(id_, price, title="Roubaix"):
        s.upsert(Listing("craigslist", id_, "https://x/1.html", title, price, search="Roubaix"))
    for i, price in enumerate([1000.0, 1200.0, 1400.0, 3000.0]):
        see(str(i), price)
    see("frame", 100.0, "Roubaix frame only")
    see("unpriced", None)
    assert typical_price(s.recent(-1), search) == {"count": 4, "median": None, "low": None, "high": None}
    see("4", 3400.0)
    see("4", 3200.0)  # a price change is still one listing
    assert typical_price(s.recent(-1), search) == {"count": 5, "median": 1400, "low": 1200, "high": 3000}
    s.close()


def test_shops_item_gets_no_craigslist_settings(path):
    new = form(path, name="From shops", sites=["shops"], shop_sizes=["61"])
    assert save(path, None, new)["From shops"].shop_sizes == ["61"]
    assert not [l for l in changed_lines(path) if "craigslist" in l]


def test_shops_need_a_list_of_shops(path):
    text = path.read_text()
    path.write_text(text[: text.index("shops_every_hours")] + text[text.index("searches:"):])
    with pytest.raises(ItemError, match="config.example.yaml"):
        save(path, "Roubaix", form(path, sites=["shops"]))
