"""Local web page for browsing listings: deal-finder ui.

Listens on this Mac only; a local proxy such as `tailscale serve` can pass on requests for the
host names in ui.allowed_hosts. Titles, descriptions and Claude's replies all contain text written by
strangers, so the page inserts everything as plain text and the CSP blocks inline scripts.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urlsplit

from . import schedule
from .config import Config, ConfigError, SearchConfig, load_config
from .evaluate import prefilter
from .items import ItemError, remove_item, save_item
from .runner import RunError, Runner
from .sites.base import Listing
from .store import Store

UI_DIR = Path(__file__).parent / "ui"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}

MIN_SAMPLE = 5  # fewer prices than this say nothing about what is typical


class State(StrEnum):
    ALERTED = "alerted"    # you got an alert, or one is queued
    SCORED = "scored"      # Claude judged it, below your minimum score
    FILTERED = "filtered"  # failed the price or word check
    WAITING = "waiting"    # passes the check, not judged yet


def listing_state(row, search: SearchConfig | None) -> tuple[State, str]:
    """The state, and for filtered listings the reason."""
    if row["notified_at"]:
        return State.ALERTED, ""
    if row["evaluated_at"]:
        if row["verdict"] == "filtered":
            return State.FILTERED, _evaluation(row).get("reason") or ""
        return State.SCORED, ""
    if search is None:
        return State.WAITING, ""
    ok, why = prefilter(_as_listing(row), search)
    return (State.WAITING, "") if ok else (State.FILTERED, why)


def _as_listing(row) -> Listing:
    return Listing(row["site"], row["id"], row["url"], row["title"], row["price"],
                   description=row["description"] or "")


def typical_price(rows, search: SearchConfig) -> dict:
    """What sellers ask for this item. Each listing counts once, at its latest price.

    Listings with excluded words are left out. Ones outside the price range are kept, because
    cutting them would pull the middle towards the range you happened to search. So are other
    sizes: they sell for about the same, and there are too few of one size to go by.
    """
    any_size = replace(search, sizes=[])
    prices = [
        r["price"] for r in rows
        if r["price"] and prefilter(replace(_as_listing(r), price=None), any_size)[0]
    ]
    if len(prices) < MIN_SAMPLE:
        return {"count": len(prices), "median": None, "low": None, "high": None}
    low, median, high = statistics.quantiles(prices, n=4, method="inclusive")
    return {"count": len(prices), "median": median, "low": low, "high": high}


def item_info(search: SearchConfig, rows) -> dict:
    return {
        "name": search.name, "query": search.query, "sites": search.sites,
        "min_price": search.min_price, "max_price": search.max_price,
        "include_any": search.include_any, "exclude_any": search.exclude_any,
        "criteria": search.criteria.strip(),
        "craigslist_regions": search.craigslist_regions, "craigslist_category": search.craigslist_category,
        "sizes": search.sizes,
        "typical": typical_price(rows, search),
    }


def _evaluation(row) -> dict:
    data = json.loads(row["evaluation"]) if row["evaluation"] else {}
    return data if isinstance(data, dict) else {}


def _positive(value) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return value if ok else None


def _web_url(url: str | None) -> str | None:
    return url if url and urlsplit(url).scheme in ("http", "https") else None


def summarize(row, search: SearchConfig | None, history: list[float]) -> dict:
    state, why = listing_state(row, search)
    return {
        "site": row["site"], "id": row["id"], "search": row["search"], "url": _web_url(row["url"]),
        "title": row["title"], "location": row["location"], "price": row["price"],
        "previousPrice": history[-2] if len(history) > 1 else None,
        "fairPrice": _positive(_evaluation(row).get("estimated_fair_price")),
        "score": row["score"] if state in (State.ALERTED, State.SCORED) else None,
        "verdict": row["verdict"], "state": state, "why": why,
        "firstSeen": row["first_seen"], "lastSeen": row["last_seen"],
    }


def overview(cfg: Config, store: Store) -> dict:
    searches = {s.name: s for s in cfg.searches}
    history = defaultdict(list)
    for h in store.price_history():
        history[h["site"], h["listing_id"]].append(h["price"])
    pause = timedelta(hours=cfg.block_cooldown_hours)
    paused = {site: datetime.fromisoformat(at) + pause for site, at in store.last_blocks().items()}
    rows = store.recent(limit=-1)
    by_item = defaultdict(list)
    for r in rows:
        by_item[r["search"]].append(r)
    return {
        "items": [item_info(s, by_item[s.name]) for s in cfg.searches],
        "listings": [summarize(r, searches.get(r["search"]), history[r["site"], r["id"]]) for r in rows],
        "shops": [s.name for s in cfg.shops],
        "minScore": cfg.ntfy.min_score,
        "lastCheck": store.last_search(),
        "paused": {s: until.isoformat() for s, until in paused.items() if until > datetime.now(until.tzinfo)},
        "unsentAlerts": len(store.pending_alerts()),
        "database": str(cfg.database),
        "schedule": schedule_info(cfg),
    }


def detail(cfg: Config, store: Store, site: str, id_: str) -> dict | None:
    row = store.listing(site, id_)
    if row is None:
        return None
    history = store.price_history(site, id_)
    search = next((s for s in cfg.searches if s.name == row["search"]), None)
    ev = _evaluation(row)
    questions = ev.get("questions_for_seller")
    return summarize(row, search, [h["price"] for h in history]) | {
        "description": row["description"] or "",
        "reason": ev.get("reason"), "model": ev.get("model"), "size": ev.get("size"),
        "questions": [str(q) for q in questions] if isinstance(questions, list) else [],
        "history": [{"at": h["at"], "price": h["price"]} for h in history],
    }


def schedule_info(cfg: Config) -> dict:
    return {
        "minutes": schedule.current_minutes(),
        "minMinutes": schedule.MIN_MINUTES,
        "locked": schedule.why_locked(cfg.base_dir),
    }


class Handler(BaseHTTPRequestHandler):
    config_path: Path  # set by make_server
    runner: Runner
    allowed_hosts: frozenset[str] = frozenset()

    def do_GET(self) -> None:
        if not self._is_local():
            return self._json(403, {"error": "Forbidden"})
        url = urlsplit(self.path)
        if url.path in FILES:
            name, kind = FILES[url.path]
            return self._send(200, kind, (UI_DIR / name).read_bytes())
        if url.path not in ("/api/overview", "/api/listing"):
            return self._json(404, {"error": "Not found"})
        # Read again each time, so edits to config.yaml show up without a restart.
        try:
            cfg = load_config(self.config_path)
        except ConfigError as e:
            return self._json(500, {"error": str(e)})
        store = Store(cfg.database)
        try:
            if url.path == "/api/overview":
                return self._json(200, overview(cfg, store) | {"run": self.runner.state()})
            q = parse_qs(url.query)
            found = detail(cfg, store, q.get("site", [""])[0], q.get("id", [""])[0])
        finally:
            store.close()
        return self._json(200, found) if found else self._json(404, {"error": "Listing not found"})

    def do_POST(self) -> None:
        # A JSON content type makes browsers ask first, so other sites cannot send this request.
        if not self._is_local() or self.headers.get("Content-Type") != "application/json":
            return self._json(403, {"error": "Forbidden"})
        action = {
            "/api/run": self._start_run,
            "/api/schedule": self._change_schedule,
            "/api/item/save": self._save_item,
            "/api/item/remove": self._remove_item,
        }.get(self.path)
        if action is None:
            return self._json(404, {"error": "Not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            result = action(load_config(self.config_path), body)
        except (RunError, schedule.ScheduleError, ItemError, ConfigError) as e:
            return self._json(409, {"error": str(e)})
        except (ValueError, KeyError, TypeError):
            return self._json(400, {"error": "The request was not understood."})
        return self._json(200, result)

    def _start_run(self, cfg: Config, body: dict) -> dict:
        self.runner.start(cfg)
        return {"run": self.runner.state()}

    def _change_schedule(self, cfg: Config, body: dict) -> dict:
        minutes = body["minutes"]
        if minutes is not None and type(minutes) is not int:
            raise TypeError
        schedule.set_minutes(minutes, cfg.base_dir)
        return schedule_info(cfg)

    def _save_item(self, cfg: Config, body: dict) -> dict:
        save_item(cfg.path, cfg.database, body["was"], body["item"], body["shareCriteria"] is True)
        return {}

    def _remove_item(self, cfg: Config, body: dict) -> dict:
        remove_item(cfg.path, body["name"])
        return {}

    def _is_local(self) -> bool:
        """Refuse other host names, so a web page cannot reach us through DNS rebinding."""
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{port}", f"localhost:{port}") or host in self.allowed_hosts

    def _json(self, status: int, data: dict) -> None:
        self._send(status, "application/json", json.dumps(data).encode())

    def _send(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args) -> None:
        pass  # keep the terminal quiet


def make_server(config_path: Path, port: int, allowed_hosts: Iterable[str] = ()) -> ThreadingHTTPServer:
    bound = {"config_path": config_path, "runner": Runner(), "allowed_hosts": frozenset(allowed_hosts)}
    return ThreadingHTTPServer(("127.0.0.1", port), type("BoundHandler", (Handler,), bound))
