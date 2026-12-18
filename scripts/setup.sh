#!/usr/bin/env bash
# One-time setup on a Mac. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"
"$PY" -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11+ required"'

[[ -d .venv ]] || "$PY" -m venv .venv
.venv/bin/pip install --upgrade pip >/dev/null
.venv/bin/pip install -e ".[dev]"

if [[ ! -d "/Applications/Google Chrome.app" ]]; then
  echo "Google Chrome not found; installing Playwright's Chromium instead."
  echo "Set browser.channel: chromium in config.yaml."
  .venv/bin/playwright install chromium
fi

[[ -f config.yaml ]] || { cp config.example.yaml config.yaml; echo "Created config.yaml (edit the ntfy topic)."; }
[[ -f .env ]] || { cp .env.example .env; echo "Created .env (add ANTHROPIC_API_KEY)."; }

cat <<'EOF'

Next:
  1. Edit config.yaml (ntfy topic, searches) and .env (ANTHROPIC_API_KEY).
  2. .venv/bin/deal-finder test-notify
  3. .venv/bin/deal-finder login          # sign in, set OfferUp location
  4. .venv/bin/deal-finder run --dry-run
  5. .venv/bin/deal-finder schedule 60    # on ONE Mac only; any number from 15 up
  6. .venv/bin/deal-finder ui             # browse listings
EOF
