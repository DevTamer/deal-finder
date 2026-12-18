"""Add, change and remove the searches in config.yaml, keeping its comments and layout.

config.yaml stays the only record of what is tracked, so editing it by hand keeps working.
"""

from __future__ import annotations

import io
import os
import re
import shutil
from pathlib import Path

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString, LiteralScalarString

from .config import KNOWN_SITES, ConfigError, SearchConfig, parse_search
from .lock import Busy, hold_lock
from .store import Store

TEXT = ("name", "query", "criteria", "craigslist_category")
LISTS = ("sites", "craigslist_regions", "include_any", "exclude_any", "shop_sizes")
PRICES = ("min_price", "max_price")
FIELDS = TEXT + LISTS + PRICES


class ItemError(ValueError):
    """Safe to show to the user as is."""


def save_item(path: Path, database: Path, was: str | None, fields: dict, share_criteria: bool = False) -> None:
    """Add an item (was=None) or change the one named `was`.

    share_criteria also gives the new criteria to every item that had the same text as this one.
    """
    fields = _clean(fields)
    doc = _read(path)
    if "shops" in fields["sites"] and not doc.get("shops"):
        raise ItemError("List the shops in config.yaml first. config.example.yaml shows how.")
    items = doc["searches"]
    if was is None:
        item = CommentedMap()
        items.append(item)
    else:
        item = _find(items, was)
    if any(other is not item and other["name"] == fields["name"] for other in items):
        raise ItemError(f"There is already an item called {fields['name']}.")

    old_criteria = item.get("criteria")
    sharing = [i for i in items if i is not item and old_criteria and i.get("criteria") == old_criteria]
    for key in FIELDS:
        if key.startswith("craigslist") and "craigslist" not in fields["sites"]:
            continue  # unused, so neither add the defaults nor drop what is there
        _assign(item, key, fields[key])
    if share_criteria:
        for other in sharing:
            # The same object, so YAML keeps one copy of the text and refers to it.
            _put(other, "criteria", item.get("criteria"))
        if sharing and "criteria" in item and (anchor := getattr(old_criteria, "anchor", None)) and anchor.value:
            item["criteria"].yaml_set_anchor(anchor.value)

    if was is None or was == fields["name"]:
        _write(path, doc, fields)
        return
    try:
        # A run in progress would go on saving listings under the old name.
        with hold_lock(path.parent):
            _write(path, doc, fields)
            store = Store(database)
            store.rename_search(was, fields["name"])
            store.close()
    except Busy:
        raise ItemError("A run is in progress. Rename this item when it finishes.") from None


def remove_item(path: Path, name: str) -> None:
    """Stop tracking an item. Its listings and prices stay in the database."""
    doc = _read(path)
    if len(doc["searches"]) == 1:
        raise ItemError("This is the only item. Add another one before you remove it.")
    doc["searches"].remove(_find(doc["searches"], name))
    _write(path, doc)


def _clean(raw: dict) -> dict:
    """Check what came from the form and bring it into the shape config.yaml uses."""
    try:
        out = {k: "\n".join(line.rstrip() for line in raw[k].strip().splitlines()) for k in TEXT}
        for k in LISTS:
            out[k] = list(dict.fromkeys(" ".join(v.split()) for v in raw[k] if v.strip()))
        for k in PRICES:
            if raw[k] is not None and type(raw[k]) not in (int, float):
                raise TypeError
            out[k] = raw[k]
    except (KeyError, TypeError, AttributeError):
        raise ItemError("Some fields are missing or have the wrong type.") from None

    for k, label in (("name", "a name"), ("query", "search words")):
        if not out[k] or "\n" in out[k]:
            raise ItemError(f"Give the item {label}, on one line.")
    if not out["sites"] or set(out["sites"]) - KNOWN_SITES:
        raise ItemError("Pick at least one site.")
    if any(p is not None and not 0 <= p < 1e9 for p in (out["min_price"], out["max_price"])):
        raise ItemError("Prices cannot be negative.")
    if None not in (out["min_price"], out["max_price"]) and out["min_price"] > out["max_price"]:
        raise ItemError("The lowest price is above the highest price.")
    if "craigslist" in out["sites"]:
        # Both become part of a web address.
        if not out["craigslist_regions"] or not all(re.fullmatch(r"[a-z0-9]+", r) for r in out["craigslist_regions"]):
            raise ItemError("Give at least one Craigslist region, like orangecounty.")
        if not re.fullmatch(r"[a-z]+", out["craigslist_category"]):
            raise ItemError("The Craigslist category is a short code, like bia or sss.")
    return out


def _read(path: Path):
    doc = _yaml().load(path.read_text())
    if not doc or not doc.get("searches"):
        raise ConfigError("config.yaml has no searches")
    return doc


def _write(path: Path, doc, expect: dict | None = None) -> None:
    """Replace the file in one step, after checking that the tool will read back what we meant."""
    out = io.StringIO()
    _yaml().dump(doc, out)
    searches = [parse_search(s) for s in yaml.safe_load(out.getvalue())["searches"]]
    if expect:
        saved = next(s for s in searches if s.name == expect["name"])
        if not _same(saved, expect):
            raise ItemError("config.yaml could not store this item exactly, so nothing was changed.")
    draft = path.with_name(path.name + ".new")
    draft.write_text(out.getvalue())
    shutil.copymode(path, draft)
    os.replace(draft, path)


def _same(saved: SearchConfig, expect: dict) -> bool:
    uses_craigslist = "craigslist" in expect["sites"]
    return all(
        (getattr(saved, k).strip() if k in TEXT else getattr(saved, k)) == expect[k]
        for k in FIELDS if uses_craigslist or not k.startswith("craigslist")
    )


def _yaml() -> YAML:
    y = YAML()
    y.indent(mapping=2, sequence=4, offset=2)
    y.preserve_quotes = True
    y.width = 4096  # never re-wrap long lines
    return y


def _find(items, name: str):
    for item in items:
        if item["name"] == name:
            return item
    raise ItemError(f"{name} is not in config.yaml any more. Reload the page.")


def _assign(item, key: str, value) -> None:
    """Touch the file only where the value really changed."""
    old = item.get(key)
    same = (str(old).strip() == value) if key in TEXT and old is not None else old == value
    if same:
        return
    if value in (None, "", []):
        item.pop(key, None)
    elif key in LISTS:
        seq = CommentedSeq(_plain_or_quoted(v) for v in value)
        seq.fa.set_flow_style()
        _put(item, key, seq)
    elif key == "criteria":
        _put(item, key, LiteralScalarString(value + "\n"))
    else:
        _put(item, key, _plain_or_quoted(value) if key in TEXT else value)


def _put(item, key: str, value) -> None:
    if value is None:
        item.pop(key, None)
    else:
        item[key] = value


def _plain_or_quoted(text: str):
    """Quote anything YAML could read as something else, such as no, 58 or a: b."""
    plain = re.fullmatch(r"[A-Za-z][A-Za-z0-9 ]*", text) and yaml.safe_load(text) == text
    return text if plain else DoubleQuotedScalarString(text)
