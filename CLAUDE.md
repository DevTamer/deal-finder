# deal-finder: notes for Claude Code

Personal tool that watches Craigslist, OfferUp and bike shops for good deals, has Claude
judge each new listing against the owner's criteria, and pushes the good ones to
ntfy. One person, low volume, their own signed-in browser profile.

## Layout

- `deal_finder/cli.py`: commands `login`, `run`, `ui`, `schedule`, `snapshot`, `recent`, `test-notify`; the run loop
- `deal_finder/browser.py`: Playwright persistent context on the dedicated profile (`.chrome-profile/`), page loading, pauses, block detection
- `deal_finder/sites/`: one adapter per site (`search_urls`, `parse_results`, `detail_text`); registry in `sites/__init__.py`
- `deal_finder/sites/shops.py`: shop stock over plain HTTP (Shopify `products.json`, plus Lebel's pages). Shops come from `shops` in `config.yaml`; each is blocked, paused and logged under its own name. `ShopStock` in `cli.py` downloads each at most once per run and every `shops_every_hours`
- `deal_finder/evaluate.py`: keyword/price/size prefilter, `promise` (which titles to judge first), Claude prompt and JSON parsing. A run searches every site first (`triage`), then judges what is left in that order (`judge`), both in `cli.py`
- `deal_finder/store.py`: SQLite (`listings`, `price_history`, `pending_alerts`, `events`); new / seen / price-drop logic and block cooldowns. A dry run works on `scratch_copy()`, never the real file
- `deal_finder/notify.py`: ntfy JSON publish. Alerts are queued in `pending_alerts` first and removed once sent (`deliver`, `retry_alerts` in `cli.py`)
- `deal_finder/web.py` and `deal_finder/ui/`: local page for browsing listings, standard library server and plain JS, no build step. Listing text is untrusted: insert it with `textContent` only
- `deal_finder/items.py`: adds, changes and removes `searches` in `config.yaml` for the page. Uses ruamel.yaml so comments, layout and shared criteria text survive; `config.yaml` is the only record of what is tracked
- `deal_finder/runner.py`: "Check now" on the page. Starts `run` as its own process, no sooner than 15 minutes after the last search (hard rule 3)
- `deal_finder/schedule.py`: reads and changes the launchd interval; the installed plist is the only record of it
- `config.yaml` (git-ignored) from `config.example.yaml`; secrets in `.env`
- `launchd/` and `scripts/install_launchd.sh`: macOS scheduling

## Commands

```bash
scripts/setup.sh                                  # venv + deps + config files
.venv/bin/pytest -q                               # tests, no network
.venv/bin/deal-finder run --dry-run --no-claude   # print instead of notify
.venv/bin/deal-finder snapshot --site offerup     # save HTML + PNG to snapshots/
.venv/bin/deal-finder recent --min-score 7
```

## Hard rules (do not change without the owner asking)

1. Never add stealth or fingerprint spoofing: no hiding `navigator.webdriver`, no
   stealth plugins, no fake user agents, no removing Playwright's automation flags.
2. Never solve, bypass or outsource CAPTCHAs. On a block page the site is put in
   cooldown and an ntfy alert is sent. Keep it that way.
3. Keep volume low: random pauses between every page load, small per-run caps
   (`max_detail_pages_per_run`, `max_evaluations_per_run`), schedule no tighter than 15 min.
4. Do not add proxies, IP rotation, or multiple accounts.
5. Never commit `.chrome-profile/`, `config.yaml`, `.env`, or `*.db`.

## When a site stops returning listings

Sites change their markup. Workflow:

1. `deal-finder snapshot --site <site> --search <name>` saves `snapshots/<site>-<ts>.html` and `.png`.
2. Look at the PNG first. If it is a login wall, CAPTCHA or block page, stop and tell the
   owner; do not try to work around it.
3. Otherwise read the HTML, find the result cards, and update the adapter. Prefer
   anchoring on stable things (posting URL patterns, `aria-label`, `data-*` attributes)
   over generated class names.
4. Copy a trimmed card or two into a fixture string in `tests/test_parsers.py`, add a test,
   run `pytest -q`.

## Adding a site

Create `deal_finder/sites/<name>.py` with a class exposing `name`, `search_urls(search)`,
`parse_results(html, page_url)`, `detail_text(page)`. Register it in `sites/__init__.py`
and `KNOWN_SITES` in `config.py`, add any per-site search fields to `SearchConfig`, and add
parser tests. Check the site's terms first and tell the owner if it forbids automated access.
Facebook Marketplace is intentionally not included: it ties activity to a real account and is
quick to restrict it.

A Shopify shop needs no code: add it under `shops` in `config.yaml`. The same goes for its terms: check
them, tell the owner, and leave it `enabled: false` until the owner decides.

## Conventions

- Python 3.11+, type hints, no new dependencies without a reason.
- `bs4` parsing on `page.content()`; keep parsers pure functions of HTML so they are testable.
- Imports of `playwright`, `anthropic`, `httpx` stay lazy inside functions so tests run without them.
- Written text (README, notifications, prompts) uses plain punctuation, no em dashes.
