# deal-finder

Watches Craigslist, OfferUp and bike shops for listings that match your searches, has Claude
judge fit and value, and sends the good ones to your phone through ntfy.

It drives a real Google Chrome with a profile that belongs only to this tool. You
sign in to the sites once in that profile, and every run after that browses like a
normal person on your Mac: your IP, your cookies, a few page loads, random pauses.
It does not hide that it is automated and it does not touch CAPTCHAs. If a site
pushes back, the tool backs off for 12 hours and tells you.

## How a run works

1. For each search, open the search page on each site (Craigslist: one page per region).
2. Parse the results and compare with `deals.db`: new listing, price drop, or already seen.
3. New listings that pass the cheap filters (price range, excluded words, another size in the
   title) get their listing page opened so the description is available. At most 20 per run
   (`max_detail_pages_per_run`), likeliest titles first, whichever site they are on.
4. Claude scores the listing 0 to 10 against your `criteria` and estimates a fair price.
   Unless the price is at least `claude.min_discount_percent` (10) under that, the score is 6 at most.
5. Score at or above `ntfy.min_score` sends a notification with a tap-to-open link.
   Listings you were notified about send another alert when the price drops.
   Listings that scored too low are scored again when the price drops.
   If ntfy cannot be reached, the alert is kept and the next run tries again, for up to 3 days.

Anything over the per-run caps waits for the next run.

Every price change is kept in `deals.db` (table `price_history`), along with the text of each
listing page that was opened. Nothing uses the history for scoring yet; it is there so that
good prices can later be judged against what you have actually seen.

## Setup (each Mac)

Needs Python 3.11+ and Google Chrome. Put the folder outside `Desktop`, `Documents` and `Downloads`,
for example in `~/repos`: macOS does not let scheduled runs read those three.

```bash
git clone <your repo> deal-finder && cd deal-finder
scripts/setup.sh
```

Then:

1. Edit `config.yaml`: set `ntfy.topic` (and `ntfy.server` if you self-host), review searches.
2. Put your Anthropic API key in `.env` as `ANTHROPIC_API_KEY=...`
   (and `NTFY_TOKEN=...` if your topic needs auth).
3. `.venv/bin/deal-finder test-notify` and check your phone.
4. `.venv/bin/deal-finder login`. A Chrome window opens on the tool's own profile.
   Sign in to OfferUp, set your location and radius, accept cookie banners, press Enter.
   Craigslist sign-in is optional.
5. `.venv/bin/deal-finder run --dry-run` prints what it would send. It saves nothing, so the
   next real run scores the same listings again and alerts you.
6. `.venv/bin/deal-finder schedule 60` runs it every 60 minutes (plus up to 5 minutes of jitter)
   while you are logged in. Any whole number from 15 up works. `schedule off` stops it.
7. `.venv/bin/deal-finder ui` opens a page for browsing listings. You can change the schedule there too.

Schedule it on one Mac only. Each Mac has its own profile and database, so two
schedulers means duplicate alerts and double the traffic. The other Mac can still
run it by hand.

## Commands

| Command | What it does |
| --- | --- |
| `deal-finder login` | Open the dedicated profile to sign in and set location |
| `deal-finder run` | Run every search once (`--search NAME`, `--site offerup`, `--dry-run`, `--no-claude`) |
| `deal-finder ui` | Browse listings in a local web page (`--port 8765`, `--no-open`). "Check now" there starts a run, at most every 15 minutes |
| `deal-finder schedule` | Show how often it runs; `schedule 60` or `schedule off` changes it |
| `deal-finder recent` | List recently seen listings (`--min-score 7`, `--limit 50`) |
| `deal-finder snapshot --site craigslist` | Save the search page HTML and a screenshot to `snapshots/` |
| `deal-finder test-notify` | Send a test notification |

Logs from scheduled runs and from "Check now" go to `logs/deal-finder.log`.

### From your phone

The page listens on this Mac only. With Tailscale you can put it in front of your own devices:

1. In `config.yaml`, set `ui.allowed_hosts` to this Mac's tailnet name, like
   `my-mac.my-tailnet.ts.net` (`tailscale status --json` shows it as `DNSName`).
   Requests for any other host name are refused.
2. Keep `.venv/bin/deal-finder ui --no-open --port 8770` running. Restart it after changing `ui`.
3. `tailscale serve --bg 8770`, then open `https://my-mac.my-tailnet.ts.net` on the phone.
   `tailscale serve reset` takes it down.

Every device on the tailnet can then start runs and change searches and the schedule. Do not use
`tailscale funnel`: it would put the page on the public internet, and there is no password.

## Searches

The page (`deal-finder ui`) lists them as items. You can add, edit, rename and remove them there;
it writes to `config.yaml` and keeps your comments. Editing the file by hand works just as well.

For each item the page shows a typical asking price: the median over every listing seen for it,
each counted once at its latest price. Listings with an excluded word are left out. Listings
outside your price range are included, which is why the range is not sent to Craigslist but
checked locally. These are asking prices, for all sizes and versions together, and Claude does
not use them for scoring.

Each entry in `searches` has a `query`, `sites`, a price range, `exclude_any` words and
free-text `criteria` that Claude reads. Put hard requirements (frame size, brakes,
condition) in `criteria`. Craigslist regions are subdomains (`orangecounty`,
`losangeles`, `inlandempire`); category `bia` is bicycles, `sss` is everything.
OfferUp uses the location saved in the profile.

`sizes: ["61"]` skips listings whose title plainly gives another size, like `54cm` or `Size 54`, and
judges titles that say 61 first. A title without a size still gets its page opened, so keep the size
in `criteria` too.

### Shops

Put `shops` in a search's `sites` to look through the stock of the shops listed under `shops` in
`config.yaml`. With `sizes`, only bikes with one of those sizes in stock are kept; a bike that comes
in many sizes and colors is one listing, at its cheapest match. Excluded words are checked against
the title only, because shop descriptions are full of marketing text.

Shops are checked every `shops_every_hours` (6), not on every run; `run --site shops` checks them
now. Each shop has `enabled: false` until you turn it on. Four of the five in the example forbid
automated access in their terms, so read those first.

There is no Google search: Google closed its search API to new users and shuts it down on
January 1, 2027, and this tool does not scrape Google's result pages.

## Things to know

- A Chrome window appears during each run. `browser.headless: true` hides it; if sites
  start showing challenges, switch it back.
- Only one process can use the profile at a time. A run started while the login window is
  open exits right away.
- Craigslist's terms of use prohibit automated access. Keeping the volume low and
  personal keeps the practical risk to an IP or account block, which the cooldown
  handles. Use it with that in mind.
- If a site returns 0 results for a while, its markup probably changed. Run `snapshot`
  and ask Claude Code to fix the parser; `CLAUDE.md` has the steps.

## Tests

```bash
.venv/bin/pytest -q
```

Parsers are tested against saved HTML fixtures, so tests never touch the network.
