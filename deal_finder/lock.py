"""One lock for everything that must not overlap with a run."""

from __future__ import annotations

import fcntl
from contextlib import contextmanager
from pathlib import Path


class Busy(RuntimeError):
    """Another deal-finder process holds the lock."""


@contextmanager
def hold_lock(base: Path):
    with open(base / ".deal-finder.lock", "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy from None
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
