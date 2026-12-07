# deal-finder

Watches Craigslist and OfferUp for listings that match your searches, has Claude
judge fit and value, and sends the good ones to your phone through ntfy.

It drives a real Google Chrome with a profile that belongs only to this tool. You
sign in to the sites once in that profile, and every run after that browses like a
normal person on your Mac: your IP, your cookies, a few page loads, random pauses.
It does not hide that it is automated and it does not touch CAPTCHAs. If a site
pushes back, the tool backs off for 12 hours and tells you.

## How a run works

1. For each search, open the search page on each site (Craigslist: one page per region).
2. Parse the results and compare with `deals.db`: new listing, price drop, or already seen.
3. New listings that pass the cheap filters (price range, excluded words) get their
   listing page opened so the description is available (capped per run).
4. Claude scores the listing 0 to 10 against your `criteria` and estimates a fair price.
5. Score at or above `ntfy.min_score` sends a notification with a tap-to-open link.
   Listings you were notified about send another alert when the price drops.

Anything over the per-run caps waits for the next run.

## Setup (each Mac)

Needs Python 3.11+ and Google Chrome.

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
5. `.venv/bin/deal-finder run --dry-run` prints what it would send.
6. `scripts/install_launchd.sh 30` runs it every 30 minutes (plus up to 5 minutes of jitter)
   while you are logged in. `scripts/install_launchd.sh --uninstall` removes it.

Schedule it on one Mac only. Each Mac has its own profile and database, so two
schedulers means duplicate alerts and double the traffic. The other Mac can still
run it by hand.

## Commands

| Command | What it does |
| --- | --- |
| `deal-finder login` | Open the dedicated profile to sign in and set location |
| `deal-finder run` | Run every search once (`--search NAME`, `--site offerup`, `--dry-run`, `--no-claude`) |
| `deal-finder recent` | List recently seen listings (`--min-score 7`, `--limit 50`) |
| `deal-finder snapshot --site craigslist` | Save the search page HTML and a screenshot to `snapshots/` |
| `deal-finder test-notify` | Send a test notification |

Logs from scheduled runs go to `logs/deal-finder.log`.

## Searches

Each entry in `searches` has a `query`, `sites`, a price range, `exclude_any` words and
free-text `criteria` that Claude reads. Put hard requirements (frame size, brakes,
condition) in `criteria`. Craigslist regions are subdomains (`orangecounty`,
`losangeles`, `inlandempire`); category `bia` is bicycles, `sss` is everything.
OfferUp uses the location saved in the profile.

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
