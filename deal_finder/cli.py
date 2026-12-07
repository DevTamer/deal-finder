"""Command line entry point: deal-finder {login,run,snapshot,recent,test-notify}."""

from __future__ import annotations

import argparse
import fcntl
import random
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import notify
from .browser import get_page, load, open_browser, pause
from .config import Config, ConfigError, SearchConfig, load_config
from .evaluate import Evaluator, prefilter
from .sites import SITES, BlockedError, Listing
from .store import Store

LOGIN_URLS = [
    "https://accounts.craigslist.org/login",
    "https://offerup.com/",
]


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


@contextmanager
def run_lock(base: Path):
    """Only one process may use the Chrome profile at a time."""
    lock_path = base / ".deal-finder.lock"
    fh = open(lock_path, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        log("Another deal-finder process is running (or the login window is open). Exiting.")
        sys.exit(0)
    try:
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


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


def handle_listing(l, seen, search, site, page, cfg, store, evaluator, budget, dry_run) -> str:
    """Returns a short outcome label for the run summary."""
    if seen.status == "price_drop" and seen.notified:
        if not cfg.ntfy.notify_price_drops:
            return "drop-ignored"
        if l.price is not None and search.max_price is not None and l.price > search.max_price:
            return "drop-above-max"
        payload = notify.deal_payload(cfg.ntfy.topic, l, None, "price_drop", seen.old_price)
        deliver(cfg, payload, dry_run)
        return "notified-drop"

    if seen.evaluated and seen.status != "price_drop":
        return "already-evaluated"

    ok, why = prefilter(l, search)
    if not ok:
        return "filtered"

    if search.fetch_details and budget.details > 0 and not l.description:
        pause(cfg.browser, scale=0.6)
        load(page, l.url, cfg.browser, scroll_steps=1)
        l.description = site.detail_text(page)
        budget.details -= 1
        ok, why = prefilter(l, search)  # description may reveal an exclude term
        if not ok:
            store.save_evaluation(l, {"score": 0, "verdict": "filtered", "reason": why, "is_match": False})
            return "filtered"

    evaluation = None
    if evaluator is not None:
        if budget.evals <= 0:
            return "deferred"  # picked up next run
        try:
            evaluation = evaluator.evaluate(l, search)
        except Exception as e:  # network/API problems should not kill the run
            log(f"  evaluation failed for {l.url}: {e}")
            return "eval-error"
        budget.evals -= 1

    store.save_evaluation(l, evaluation)
    score = evaluation.get("score", 0) if evaluation else None
    if evaluation is None or score >= cfg.ntfy.min_score:
        payload = notify.deal_payload(cfg.ntfy.topic, l, evaluation, seen.status, seen.old_price)
        deliver(cfg, payload, dry_run)
        store.mark_notified(l)
        return "notified"
    return "below-threshold"


def deliver(cfg: Config, payload: dict, dry_run: bool) -> None:
    if dry_run:
        log(f"  [dry-run] {payload['title']}\n    " + payload["message"].replace("\n", "\n    "))
        return
    try:
        notify.send(cfg.ntfy, payload)
        log(f"  notified: {payload['title']}")
    except Exception as e:
        log(f"  ntfy failed: {e}")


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

    store = Store(cfg.database)
    budget = Budget(cfg.max_detail_pages_per_run, cfg.claude.max_evaluations_per_run)
    blocked: set[str] = set()
    tally: dict[str, int] = {}
    loads = 0

    with run_lock(cfg.base_dir), open_browser(cfg.browser) as ctx:
        page = get_page(ctx)
        for search in searches:
            sites = [s for s in search.sites if not args.site or s in args.site]
            for site_name in sites:
                if site_name in blocked:
                    continue
                if store.in_cooldown(site_name, cfg.block_cooldown_hours):
                    log(f"{site_name}: in cooldown after a recent block, skipping")
                    blocked.add(site_name)
                    continue
                site = SITES[site_name]
                if loads:
                    pause(cfg.browser)
                loads += 1
                try:
                    listings = fetch_search(page, cfg, site, search)
                    log(f"{site_name} / {search.name}: {len(listings)} listings")
                    store.log_event("search", site_name, search.name, str(len(listings)))
                    if not listings:
                        log(f"  0 results. If the site changed its markup, run: deal-finder snapshot --site {site_name}")
                    for l in listings:
                        seen = store.upsert(l)
                        outcome = handle_listing(
                            l, seen, search, site, page, cfg, store, evaluator, budget, args.dry_run
                        )
                        tally[outcome] = tally.get(outcome, 0) + 1
                except BlockedError as e:
                    blocked.add(site_name)
                    store.log_event("blocked", site_name, search.name, str(e))
                    log(f"BLOCKED: {e}")
                    deliver(
                        cfg,
                        notify.alert_payload(
                            cfg.ntfy.topic,
                            f"deal-finder paused {site_name}",
                            f"{site_name} showed a CAPTCHA or block page. Skipping it for "
                            f"{cfg.block_cooldown_hours:.0f}h. Open it in the deal-finder profile "
                            f"(deal-finder login) to check.",
                        ),
                        args.dry_run,
                    )
                except Exception as e:
                    store.log_event("error", site_name, search.name, repr(e))
                    log(f"ERROR {site_name} / {search.name}: {e!r}")

    store.close()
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
    r.add_argument("--dry-run", action="store_true", help="print notifications instead of sending")
    r.add_argument("--no-claude", action="store_true", help="skip Claude evaluation")
    r.add_argument("--jitter", type=float, default=0, help="sleep up to N seconds before starting")

    s = sub.add_parser("snapshot", help="save a search page's HTML and screenshot for debugging")
    s.add_argument("--site", required=True, choices=sorted(SITES))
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
        "snapshot": cmd_snapshot,
        "recent": cmd_recent,
        "test-notify": cmd_test_notify,
    }
    return handlers[args.cmd](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
