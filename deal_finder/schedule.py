"""Read and change how often launchd starts a run.

The installed plist is the only record of the interval, so there is no second copy to drift.
"""

from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path

from .lock import Busy, hold_lock

MIN_MINUTES = 15  # also enforced by the script; see the hard rules in CLAUDE.md
PROJECT_DIR = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_DIR / "scripts" / "install_launchd.sh"
PLIST = Path.home() / "Library" / "LaunchAgents" / "com.deal-finder.run.plist"


class ScheduleError(RuntimeError):
    """Safe to show to the user as is."""


def current_minutes() -> int | None:
    """Minutes between runs, or None when nothing is scheduled."""
    try:
        with open(PLIST, "rb") as fh:
            return plistlib.load(fh)["StartInterval"] // 60
    except FileNotFoundError:
        return None


def why_locked(base_dir: Path) -> str | None:
    """launchd always runs the project's own config.yaml, so only that config may change it."""
    if base_dir == PROJECT_DIR:
        return None
    return f"Only the config.yaml in {PROJECT_DIR} can be scheduled."


def set_minutes(minutes: int | None, base_dir: Path) -> None:
    """Install the schedule, or remove it when minutes is None."""
    if reason := why_locked(base_dir):
        raise ScheduleError(reason)
    if minutes is not None and minutes < MIN_MINUTES:
        raise ScheduleError(f"The shortest interval is {MIN_MINUTES} minutes.")
    try:
        # Reinstalling stops a scheduled run that is under way, so wait for it instead.
        with hold_lock(base_dir):
            done = subprocess.run(
                [str(SCRIPT), "--uninstall" if minutes is None else str(minutes)],
                capture_output=True, text=True, timeout=60,
            )
    except Busy:
        raise ScheduleError("A run is in progress. Try again when it finishes.") from None
    except subprocess.TimeoutExpired:
        raise ScheduleError("launchd did not respond. Try again.") from None
    if done.returncode != 0:
        raise ScheduleError(done.stderr.strip() or "Could not change the schedule.")
