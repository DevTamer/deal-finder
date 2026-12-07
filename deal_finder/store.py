"""SQLite state: which listings we've seen, price history, evaluations, blocks."""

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
    notified_at  TEXT,
    PRIMARY KEY (site, id)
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
            self.db.commit()
            return SeenResult("new", None, False, None, False)

        old = row["price"]
        dropped = old is not None and l.price is not None and l.price <= old - 1
        self.db.execute(
            "UPDATE listings SET last_seen=?, price=?, title=?, url=?, location=? WHERE site=? AND id=?",
            (ts, l.price if l.price is not None else old, l.title, l.url, l.location, l.site, l.id),
        )
        self.db.commit()
        return SeenResult(
            "price_drop" if dropped else "seen",
            old,
            row["evaluated_at"] is not None,
            row["score"],
            row["notified_at"] is not None,
        )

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

    def recent(self, limit: int = 20, min_score: float | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM listings"
        args: list = []
        if min_score is not None:
            sql += " WHERE score >= ?"
            args.append(min_score)
        sql += " ORDER BY first_seen DESC LIMIT ?"
        args.append(limit)
        return self.db.execute(sql, args).fetchall()
