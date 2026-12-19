"""SQLite state: which listings we've seen, price history, evaluations, blocks, unsent alerts."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .sites.base import Listing

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    site         TEXT NOT NULL,
    id           TEXT NOT NULL,
    search       TEXT,
    url          TEXT,
    title        TEXT,
    location     TEXT,
    price        REAL,
    first_price  REAL,
    first_seen   TEXT,
    last_seen    TEXT,
    evaluated_at TEXT,
    score        REAL,
    verdict      TEXT,
    evaluation   TEXT,
    notified_at  TEXT,       -- alert sent, or queued in pending_alerts
    description  TEXT,
    PRIMARY KEY (site, id)
);
CREATE TABLE IF NOT EXISTS price_history (   -- one row per price change, never updated
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    site       TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    at         TEXT NOT NULL,
    price      REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_alerts (  -- removed once ntfy accepts the alert
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    site    TEXT,
    search  TEXT,
    kind    TEXT NOT NULL,   -- 'search', 'blocked', 'error'
    detail  TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class SeenResult:
    status: str               # 'new', 'price_drop', 'seen'
    old_price: float | None
    evaluated: bool
    score: float | None
    notified: bool


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._upgrade()

    def _upgrade(self) -> None:
        """Bring a database made before price_history existed up to date."""
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(listings)")}
        if "description" in columns:
            return
        with self.db:
            self.db.execute("BEGIN")
            self.db.execute("ALTER TABLE listings ADD COLUMN description TEXT")
            # The old schema kept only the first and latest price, so those are all we can recover.
            self.db.execute(
                """INSERT INTO price_history (site, listing_id, at, price)
                   SELECT site, id, first_seen, first_price FROM listings WHERE first_price IS NOT NULL"""
            )
            self.db.execute(
                """INSERT INTO price_history (site, listing_id, at, price)
                   SELECT site, id, last_seen, price FROM listings
                   WHERE price IS NOT NULL AND price IS NOT first_price"""
            )

    def scratch_copy(self) -> Store:
        """In-memory copy for dry runs: same contents, but nothing written to it is kept."""
        copy = Store(":memory:")
        self.db.backup(copy.db)
        return copy

    def close(self) -> None:
        self.db.close()

    def upsert(self, l: Listing) -> SeenResult:
        row = self.db.execute(
            "SELECT price, evaluated_at, score, notified_at FROM listings WHERE site=? AND id=?",
            (l.site, l.id),
        ).fetchone()
        ts = now()
        if row is None:
            self.db.execute(
                """INSERT INTO listings
                   (site, id, search, url, title, location, price, first_price, first_seen, last_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (l.site, l.id, l.search, l.url, l.title, l.location, l.price, l.price, ts, ts),
            )
            self._record_price(l, ts)
            self.db.commit()
            return SeenResult("new", None, False, None, False)

        old = row["price"]
        dropped = old is not None and l.price is not None and l.price <= old - 1
        self.db.execute(
            "UPDATE listings SET last_seen=?, price=?, title=?, url=?, location=? WHERE site=? AND id=?",
            (ts, l.price if l.price is not None else old, l.title, l.url, l.location, l.site, l.id),
        )
        if l.price != old:
            self._record_price(l, ts)
        notified = row["notified_at"] is not None
        rescore = dropped and not notified
        if rescore:
            # The old score was for a higher price. Clearing it here, not once there is a new one,
            # keeps the listing waiting if this run hits a cap or Claude fails.
            self.db.execute(
                """UPDATE listings SET evaluated_at=NULL, score=NULL, verdict=NULL, evaluation=NULL
                   WHERE site=? AND id=?""",
                (l.site, l.id),
            )
        self.db.commit()
        return SeenResult(
            "price_drop" if dropped else "seen",
            old,
            row["evaluated_at"] is not None and not rescore,
            None if rescore else row["score"],
            notified,
        )

    def _record_price(self, l: Listing, ts: str) -> None:
        if l.price is not None:
            self.db.execute(
                "INSERT INTO price_history (site, listing_id, at, price) VALUES (?,?,?,?)",
                (l.site, l.id, ts, l.price),
            )

    def save_description(self, l: Listing) -> None:
        if not l.description:
            return  # keep an earlier description over an empty one
        self.db.execute(
            "UPDATE listings SET description=? WHERE site=? AND id=?", (l.description, l.site, l.id)
        )
        self.db.commit()

    def save_evaluation(self, l: Listing, evaluation: dict | None) -> None:
        score = verdict = None
        if evaluation:
            score = evaluation.get("score")
            verdict = evaluation.get("verdict")
        self.db.execute(
            "UPDATE listings SET evaluated_at=?, score=?, verdict=?, evaluation=? WHERE site=? AND id=?",
            (now(), score, verdict, json.dumps(evaluation) if evaluation else None, l.site, l.id),
        )
        self.db.commit()

    def mark_notified(self, l: Listing) -> None:
        self.db.execute(
            "UPDATE listings SET notified_at=? WHERE site=? AND id=?", (now(), l.site, l.id)
        )
        self.db.commit()

    def queue_alert(self, payload: dict) -> int:
        cur = self.db.execute(
            "INSERT INTO pending_alerts (at, payload) VALUES (?,?)", (now(), json.dumps(payload))
        )
        self.db.commit()
        return cur.lastrowid

    def pending_alerts(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM pending_alerts ORDER BY id").fetchall()

    def remove_alert(self, alert_id: int) -> None:
        self.db.execute("DELETE FROM pending_alerts WHERE id=?", (alert_id,))
        self.db.commit()

    def log_event(self, kind: str, site: str = "", search: str = "", detail: str = "") -> None:
        self.db.execute(
            "INSERT INTO events (at, site, search, kind, detail) VALUES (?,?,?,?,?)",
            (now(), site, search, kind, detail),
        )
        self.db.commit()

    def in_cooldown(self, site: str, hours: float) -> bool:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
        row = self.db.execute(
            "SELECT 1 FROM events WHERE site=? AND kind='blocked' AND at >= ? LIMIT 1",
            (site, cutoff),
        ).fetchone()
        return row is not None

    def searched_within(self, site: str, hours: float) -> bool:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
        row = self.db.execute(
            "SELECT 1 FROM events WHERE site=? AND kind='search' AND at >= ? LIMIT 1", (site, cutoff)
        ).fetchone()
        return row is not None

    def last_blocks(self) -> dict[str, str]:
        rows = self.db.execute("SELECT site, MAX(at) AS at FROM events WHERE kind='blocked' GROUP BY site")
        return {r["site"]: r["at"] for r in rows}

    def last_search(self) -> str | None:
        return self.db.execute("SELECT MAX(at) FROM events WHERE kind='search'").fetchone()[0]

    def rename_search(self, old: str, new: str) -> None:
        with self.db:
            self.db.execute("UPDATE listings SET search=? WHERE search=?", (new, old))
            self.db.execute("UPDATE events SET search=? WHERE search=?", (new, old))

    def listing(self, site: str, id_: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM listings WHERE site=? AND id=?", (site, id_)).fetchone()

    def price_history(self, site: str | None = None, id_: str | None = None) -> list[sqlite3.Row]:
        """Oldest first, for one listing or for all of them."""
        where, args = ("", ()) if site is None else (" WHERE site=? AND listing_id=?", (site, id_))
        return self.db.execute(f"SELECT * FROM price_history{where} ORDER BY id", args).fetchall()

    def recent(self, limit: int = 20, min_score: float | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM listings"
        args: list = []
        if min_score is not None:
            sql += " WHERE score >= ?"
            args.append(min_score)
        sql += " ORDER BY first_seen DESC LIMIT ?"
        args.append(limit)
        return self.db.execute(sql, args).fetchall()
