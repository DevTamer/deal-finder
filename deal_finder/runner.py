"""Start a run from the page, as a separate process that outlives the page."""

from __future__ import annotations

import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from enum import StrEnum

from .config import Config, env_without_dotenv
from .lock import Busy, hold_lock
from .schedule import MIN_MINUTES
from .store import Store


class RunError(RuntimeError):
    """Safe to show to the user as is."""


class RunState(StrEnum):
    IDLE = "idle"        # nothing started from this page, or it finished
    RUNNING = "running"
    FAILED = "failed"    # the last one started here stopped with an error


def command(cfg: Config) -> list[str]:
    return [sys.executable, "-m", "deal_finder.cli", "--config", str(cfg.path), "run"]


class Runner:
    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None
        self._starting = threading.Lock()

    def state(self) -> RunState:
        if self._process is None:
            return RunState.IDLE
        code = self._process.poll()
        if code is None:
            return RunState.RUNNING
        return RunState.FAILED if code else RunState.IDLE

    def start(self, cfg: Config) -> None:
        with self._starting:
            if self.state() is RunState.RUNNING:
                raise RunError("A check is already running.")
            try:
                with hold_lock(cfg.base_dir):
                    pass
            except Busy:
                raise RunError("A run or the login window is using Chrome. Try again when it is done.") from None
            self._refuse_if_too_soon(cfg)
            log = cfg.base_dir / "logs" / "deal-finder.log"
            log.parent.mkdir(exist_ok=True)
            with open(log, "a") as out:
                self._process = subprocess.Popen(
                    command(cfg), cwd=cfg.base_dir, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                    start_new_session=True,
                    # This process may hold an API key that was since added or changed in .env.
                    env=env_without_dotenv(),
                )

    @staticmethod
    def _refuse_if_too_soon(cfg: Config) -> None:
        """The button keeps to the same shortest interval as the schedule."""
        store = Store(cfg.database)
        try:
            last = store.last_search()
        finally:
            store.close()
        if last is None:
            return
        wait = datetime.fromisoformat(last) + timedelta(minutes=MIN_MINUTES) - datetime.now(timezone.utc)
        if wait > timedelta(0):
            minutes = int(wait.total_seconds() // 60) + 1
            raise RunError(f"The last check was under {MIN_MINUTES} minutes ago. To avoid getting blocked, "
                           f"wait {minutes} more {'minute' if minutes == 1 else 'minutes'}.")
