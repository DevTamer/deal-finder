#!/usr/bin/env bash
# Schedule deal-finder to run every N minutes while you're logged in on this Mac.
# Usage: scripts/install_launchd.sh [minutes]   (default 30)
#        scripts/install_launchd.sh --uninstall
set -euo pipefail

LABEL="com.deal-finder.run"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DOMAIN="gui/$(id -u)"

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl bootout "$DOMAIN" "$PLIST" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Removed $LABEL"
  exit 0
fi

MINUTES="${1:-30}"
if ! [[ "$MINUTES" =~ ^[0-9]+$ ]] || (( MINUTES < 15 )); then
  echo "Interval must be a whole number of minutes, 15 or more." >&2
  exit 1
fi

[[ -x "$PROJECT_DIR/.venv/bin/deal-finder" ]] || { echo "Run scripts/setup.sh first." >&2; exit 1; }
[[ -f "$PROJECT_DIR/config.yaml" ]] || { echo "Create config.yaml first." >&2; exit 1; }

mkdir -p "$HOME/Library/LaunchAgents" "$PROJECT_DIR/logs"
sed -e "s|__PROJECT_DIR__|$PROJECT_DIR|g" \
    -e "s|__INTERVAL__|$((MINUTES * 60))|g" \
    "$PROJECT_DIR/launchd/$LABEL.plist.template" > "$PLIST"

launchctl bootout "$DOMAIN" "$PLIST" 2>/dev/null || true
# bootout returns before the old job is fully gone, and bootstrap fails until it is.
for attempt in 1 2 3 4 5; do
  launchctl bootstrap "$DOMAIN" "$PLIST" && break
  (( attempt < 5 )) || { echo "launchd refused the schedule. Try again." >&2; exit 1; }
  sleep 1
done
echo "Installed $LABEL: every $MINUTES min (plus up to 5 min jitter)."
echo "Logs: $PROJECT_DIR/logs/deal-finder.log"
echo "Run now: launchctl kickstart $DOMAIN/$LABEL"
