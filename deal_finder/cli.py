"""Command line entry point: deal-finder {login,run,ui,schedule,snapshot,recent,test-notify}."""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import webbrowser
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import notify, schedule
from .browser import get_page, load, open_browser, pause
from .config import Config, ConfigError, SearchConfig, ShopConfig, load_config
from .evaluate import Evaluator, prefilter, promise
from .lock import Busy, hold_lock
from .sites import SITES, BlockedError, Listing
from .sites.base import Site
from .sites.shops import fetch_products, to_listing
from .store import SeenResult, Store

LOGIN_URLS = [
    "https://accounts.craigslist.org/login",
    "https://offerup.com/",
]

ALERT_MAX_AGE = timedelta(days=3)  # stop retrying an unsent alert after this; the deal is stale


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


@contextmanager
def run_lock(base: Path):
    """Only one process may use the Chrome profile at a time."""
    try:
        with hold_lock(base):
            yield
    except Busy:
        log("Another deal-finder process is running (or the login window is open). Exiting.")
        sys.exit(0)


# --------------------------------------------------------------------------- login

def cmd_login(cfg: Config, args) -> int:
    with run_lock(cfg.base_dir), open_browser(cfg.browser, headless=False) as ctx:
        page = get_page(ctx)
        page.goto(LOGIN_URLS[0])
        for url in LOGIN_URLS[1:]:
            ctx.new_page().goto(url)
        print(
            "\nA Chrome window opened with the deal-finder profile.\n"
            "  1. Sign in to Craigslist and OfferUp (optional for Craigslist).\n"
            "  2. On OfferUp, set your location and search radius.\n"
            "  3. Accept any cookie banners.\n"
            "Sessions are saved in the profile folder. Press Enter here when done."
        )
        try:
            input()
        except EOFError:
            pass
    return 0


# --------------------------------------------------------------------------- run

class Budget:
    def __init__(self, details: int, evals: int):
        self.details = details
        self.evals = evals


def fetch_search(page, cfg: Config, site, search: SearchConfig) -> list[Listing]:
    results: dict[str, Listing] = {}
    for i, url in enumerate(site.search_urls(search)):
        if i:
            pause(cfg.browser)
        html = load(page, url, cfg.browser)
        for l in site.parse_results(html, url):
            l.search = search.name
            results.setdefault(l.id, l)
    return list(results.values())


class ShopStock:
    """What the shops have, downloaded at most once per run and only every shops_every_hours."""

    def __init__(self, cfg: Config, store: Store, force: bool):
        self.cfg = cfg
        self.due = [s for s in cfg.shops if force or not store.searched_within(s.name, cfg.shops_every_hours)]
        self.products: dict[str, list] = {}

    def listings(self, shop: ShopConfig, search: SearchConfig) -> list[Listing]:
        if shop.name not in self.products:
            self.products[shop.name] = fetch_products(shop, lambda: pause(self.cfg.browser))
        found = (to_listing(p, shop, search) for p in self.products[shop.name])
        return [l for l in found if l]


@dataclass
class Waiting:
    """A listing that passed the cheap checks and needs a verdict."""

    listing: Listing
    seen: SeenResult
    search: SearchConfig
    site_name: str  # the shop's own name for a shop
    site: Site
    position: int   # in its site's results


def triage(l, seen, search, cfg, store, dry_run) -> str | None:
    """Everything that needs no page load and no Claude. Returns an outcome, or None if it needs judging."""
    if seen.status == "price_drop" and seen.notified:
        if not cfg.ntfy.notify_price_drops:
            return "drop-ignored"
        if l.price is not None and search.max_price is not None and l.price > search.max_price:
            return "drop-above-max"
        payload = notify.deal_payload(cfg.ntfy.topic, l, None, "price_drop", seen.old_price)
        deliver(cfg, store, payload, dry_run)
        return "notified-drop"
    if seen.evaluated:
        return "already-evaluated"
    ok, _ = prefilter(l, search)
    return None if ok else "filtered"


def judge(w: Waiting, page, cfg, store, evaluator, budget, dry_run) -> str:
    """Read the listing's page, ask Claude, and alert if it is good. Returns an outcome."""
    l, search = w.listing, w.search
    if evaluator is not None and budget.evals <= 0:
        return "deferred"  # picked up next run; opening its page now would be wasted
    if search.fetch_details and not l.description:
        if budget.details <= 0:
            return "deferred"  # judged with its description next run, not on the title alone
        budget.details -= 1  # a page that fails to load counts too
        pause(cfg.browser, scale=0.6)
        load(page, l.url, cfg.browser, scroll_steps=1)
        l.description = w.site.detail_text(page)
        store.save_description(l)
        ok, why = prefilter(l, search)  # description may reveal an exclude term
        if not ok:
            store.save_evaluation(l, {"score": 0, "verdict": "filtered", "reason": why, "is_match": False})
            return "filtered"

    evaluation = None
    if evaluator is not None:
        try:
            evaluation = evaluator.evaluate(l, search)
        except Exception as e:  # network/API problems should not kill the run
            log(f"  evaluation failed for {l.url}: {e}")
            return "eval-error"
        budget.evals -= 1

    store.save_evaluation(l, evaluation)
    score = evaluation.get("score", 0) if evaluation else None
    if evaluation is None or score >= cfg.ntfy.min_score:
        payload = notify.deal_payload(cfg.ntfy.topic, l, evaluation, w.seen.status, w.seen.old_price)
        deliver(cfg, store, payload, dry_run)
        store.mark_notified(l)
        return "notified"
    return "below-threshold"


def deliver(cfg: Config, store: Store, payload: dict, dry_run: bool) -> None:
    """Queue the alert, then try to send it. If that fails, the next run retries it."""
    if dry_run:
        log(f"  [dry-run] {payload['title']}\n    " + payload["message"].replace("\n", "\n    "))
        return
    send_queued(cfg, store, store.queue_alert(payload), payload)


def send_queued(cfg: Config, store: Store, alert_id: int, payload: dict) -> bool:
    """Returns False if the ntfy server gave no answer at all, so trying more alerts is pointless."""
    try:
        notify.send(cfg.ntfy, payload)
    except Exception as e:
        log(f"  ntfy failed, will retry next run: {e}")
        return getattr(e, "response", None) is not None
    store.remove_alert(alert_id)
    log(f"  notified: {payload['title']}")
    return True


def retry_alerts(cfg: Config, store: Store) -> None:
    """Send alerts that earlier runs could not deliver."""
    cutoff = (datetime.now(timezone.utc) - ALERT_MAX_AGE).isoformat(timespec="seconds")
    reachable = True
    for row in store.pending_alerts():
        payload = json.loads(row["payload"])
        if row["at"] < cutoff:
            log(f"  giving up on an alert unsent since {row['at']}: {payload['title']}")
            store.remove_alert(row["id"])
        elif reachable:
            payload["topic"] = cfg.ntfy.topic  # may have been fixed in config.yaml since
            reachable = send_queued(cfg, store, row["id"], payload)


def cmd_run(cfg: Config, args) -> int:
    if args.jitter:
        delay = random.uniform(0, args.jitter)
        log(f"Jitter: sleeping {delay:.0f}s")
        time.sleep(delay)

    searches = [s for s in cfg.searches if not args.search or s.name in args.search]
    if not searches:
        log(f"No searches match {args.search}")
        return 1

    evaluator = None
    if cfg.claude.enabled and not args.no_claude:
        if cfg.claude.api_key:
            evaluator = Evaluator(cfg.claude)
        else:
            log("ANTHROPIC_API_KEY not set; notifying on keyword/price matches only.")

    db = Store(cfg.database)
    # A dry run must not use up listings or price drops that a real run should alert on.
    store = db.scratch_copy() if args.dry_run else db
    budget = Budget(cfg.max_detail_pages_per_run, cfg.claude.max_evaluations_per_run)
    blocked: set[str] = set()
    tally: Counter[str] = Counter()
    waiting: dict[tuple[str, str], Waiting] = {}  # by listing, so two searches cannot both judge it
    stock = ShopStock(cfg, store, force=bool(args.site and "shops" in args.site))
    if len(stock.due) < len(cfg.shops) and any("shops" in s.sites for s in searches):
        log(f"Shops checked in the last {cfg.shops_every_hours:g}h are skipped. Use --site shops to check now.")
    loads = 0

    def on_block(site_name: str, search: SearchConfig, e: BlockedError) -> None:
        blocked.add(site_name)
        # Always the real database: a block seen in a dry run still needs the cooldown.
        db.log_event("blocked", site_name, search.name, str(e))
        log(f"BLOCKED: {e}")
        text = (
            f"{site_name} showed a CAPTCHA or block page. Skipping it for {cfg.block_cooldown_hours:.0f}h. "
            f"Open it in the deal-finder profile (deal-finder login) to check."
        )
        deliver(cfg, store, notify.alert_payload(cfg.ntfy.topic, f"deal-finder paused {site_name}", text), args.dry_run)

    def on_error(site_name: str, search: SearchConfig, e: Exception) -> None:
        store.log_event("error", site_name, search.name, repr(e))
        log(f"ERROR {site_name} / {search.name}: {e!r}")

    with run_lock(cfg.base_dir), open_browser(cfg.browser) as ctx:
        if not args.dry_run:
            retry_alerts(cfg, store)
        page = get_page(ctx)
        for search in searches:
            # A shop is blocked, paused and logged under its own name.
            sources = [
                source for s in search.sites if not args.site or s in args.site
                for source in ([(shop.name, shop) for shop in stock.due] if s == "shops" else [(s, None)])
            ]
            for site_name, shop in sources:
                if site_name in blocked:
                    continue
                if store.in_cooldown(site_name, cfg.block_cooldown_hours):
                    log(f"{site_name}: in cooldown after a recent block, skipping")
                    blocked.add(site_name)
                    continue
                site = SITES["shops" if shop else site_name]
                if loads:
                    pause(cfg.browser)
                loads += 1
                try:
                    listings = stock.listings(shop, search) if shop else fetch_search(page, cfg, site, search)
                    log(f"{site_name} / {search.name}: {len(listings)} listings")
                    store.log_event("search", site_name, search.name, str(len(listings)))
                    if not listings and not shop:
                        log(f"  0 results. If the site changed its markup, run: deal-finder snapshot --site {site_name}")
                    for position, l in enumerate(listings):
                        seen = store.upsert(l)
                        store.save_description(l)
                        if l.key in waiting:
                            continue
                        outcome = triage(l, seen, search, cfg, store, args.dry_run)
                        if outcome is None:
                            waiting[l.key] = Waiting(l, seen, search, site_name, site, position)
                        else:
                            tally[outcome] += 1
                except BlockedError as e:
                    on_block(site_name, search, e)
                except Exception as e:
                    on_error(site_name, search, e)

        # Only now, so the capped page loads go to the likeliest listings of all the sites.
        # Equally likely ones take turns by site, top results first.
        for w in sorted(waiting.values(), key=lambda w: (promise(w.listing, w.search), w.position)):
            if w.site_name in blocked:
                tally["deferred"] += 1
                continue
            try:
                tally[judge(w, page, cfg, store, evaluator, budget, args.dry_run)] += 1
            except BlockedError as e:
                on_block(w.site_name, w.search, e)
                tally["deferred"] += 1
            except Exception as e:
                on_error(w.site_name, w.search, e)
                tally["page-error"] += 1

    store.close()
    db.close()
    summary = ", ".join(f"{k}={v}" for k, v in sorted(tally.items())) or "nothing new"
    log(f"Done. {summary}. Detail pages left {budget.details}, evaluations left {budget.evals}.")
    return 0


# --------------------------------------------------------------------------- snapshot

def cmd_snapshot(cfg: Config, args) -> int:
    """Save the raw search page so selectors can be fixed (by you or Claude Code)."""
    search = next((s for s in cfg.searches if not args.search or s.name == args.search), None)
    if search is None:
        print(f"No search named {args.search!r}")
        return 1
    site = SITES[args.site]
    url = site.search_urls(search)[0]
    out_dir = cfg.base_dir / "snapshots"
    out_dir.mkdir(exist_ok=True)
    stem = out_dir / f"{args.site}-{datetime.now():%Y%m%d-%H%M%S}"
    with run_lock(cfg.base_dir), open_browser(cfg.browser) as ctx:
        page = get_page(ctx)
        try:
            html = load(page, url, cfg.browser)
        except BlockedError as e:
            print(f"Blocked: {e}")
            html = page.content()
        Path(f"{stem}.html").write_text(html)
        page.screenshot(path=f"{stem}.png", full_page=False)
    listings = site.parse_results(html, url)
    print(f"Saved {stem}.html and {stem}.png from {url}")
    print(f"Parser found {len(listings)} listings")
    for l in listings[:10]:
        print(f"  {l.price!s:>8}  {l.title[:70]}  ({l.location})  {l.url}")
    return 0


# --------------------------------------------------------------------------- ui and schedule

def cmd_ui(cfg: Config, args) -> int:
    from .web import make_server

    try:
        server = make_server(cfg.path, args.port, cfg.ui_allowed_hosts)
    except OSError as e:
        print(f"Could not use port {args.port} ({e.strerror}). Is the page already open? "
              f"Try http://127.0.0.1:{args.port} or pass --port.", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"deal-finder is at {url} (Ctrl-C to stop)", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def interval(text: str) -> int | str:
    return text if text == "off" else int(text)


def cmd_schedule(cfg: Config, args) -> int:
    if args.every is not None:
        try:
            schedule.set_minutes(None if args.every == "off" else args.every, cfg.base_dir)
        except schedule.ScheduleError as e:
            print(e, file=sys.stderr)
            return 1
    minutes = schedule.current_minutes()
    print(f"Runs every {minutes} minutes." if minutes else "Not scheduled.")
    return 0


# --------------------------------------------------------------------------- misc

def cmd_recent(cfg: Config, args) -> int:
    store = Store(cfg.database)
    rows = store.recent(args.limit, args.min_score)
    for r in rows:
        score = f"{r['score']:.0f}" if r["score"] is not None else "-"
        price = f"${r['price']:,.0f}" if r["price"] is not None else "?"
        print(f"{r['first_seen'][:16]}  {score:>2}  {price:>7}  {r['site']:<10} {r['title'][:60]}\n    {r['url']}")
    store.close()
    return 0


def cmd_test_notify(cfg: Config, args) -> int:
    l = Listing(
        site="test", id="0", url="https://ntfy.sh", title="deal-finder test notification",
        price=123, location="Orange County", search="test",
    )
    notify.send(cfg.ntfy, notify.deal_payload(cfg.ntfy.topic, l, {
        "score": 8, "verdict": "good deal", "reason": "If you can read this, ntfy works.",
        "is_match": True,
    }))
    print(f"Sent to {cfg.ntfy.server}/{cfg.ntfy.topic}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="deal-finder", description=__doc__)
    p.add_argument("-c", "--config", default="config.yaml", help="path to config.yaml")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("login", help="open the dedicated Chrome profile to sign in and set location")

    r = sub.add_parser("run", help="run all searches once")
    r.add_argument("--search", action="append", help="only this search name (repeatable)")
    r.add_argument("--site", action="append", choices=sorted(SITES), help="only this site (repeatable)")
    r.add_argument("--dry-run", action="store_true", help="print notifications instead of sending; saves nothing")
    r.add_argument("--no-claude", action="store_true", help="skip Claude evaluation")
    r.add_argument("--jitter", type=float, default=0, help="sleep up to N seconds before starting")

    u = sub.add_parser("ui", help="browse listings in a local web page")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-open", action="store_true", help="do not open the browser")

    sc = sub.add_parser("schedule", help="show or change how often it runs")
    sc.add_argument("every", nargs="?", type=interval, metavar="MINUTES|off",
                    help=f"whole minutes, {schedule.MIN_MINUTES} or more, or off")

    s = sub.add_parser("snapshot", help="save a search page's HTML and screenshot for debugging")
    s.add_argument("--site", required=True, choices=sorted(set(SITES) - {"shops"}))
    s.add_argument("--search", help="search name (default: first)")

    rc = sub.add_parser("recent", help="show recently seen listings")
    rc.add_argument("--limit", type=int, default=20)
    rc.add_argument("--min-score", type=float)

    sub.add_parser("test-notify", help="send a test ntfy notification")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    handlers = {
        "login": cmd_login,
        "run": cmd_run,
        "ui": cmd_ui,
        "schedule": cmd_schedule,
        "snapshot": cmd_snapshot,
        "recent": cmd_recent,
        "test-notify": cmd_test_notify,
    }
    return handlers[args.cmd](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
