"""The dates worked out for undated photographs, and what became of each.

One row per photograph a date was found for. ``state`` is ``waiting`` until
an administrator answers, then ``accepted`` (the photograph now shows under
this date, ``date_source='estimated'``) or ``declined`` (never offered
again until somebody asks to start over). An accepted row keeps the date the
photograph had before, which is what undo puts back.

Only the index changes. The photograph's file, its EXIF and its folder are
never touched: the library's ``YYYY/MM/DD`` layout stays as it is.
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Iterable

__all__ = ["SCHEMA", "WAITING", "ACCEPTED", "DECLINED", "ESTIMATED", "create", "keep",
           "accept", "decline", "undo", "counts", "listing", "forget_waiting"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS date_guesses (
    asset_id        INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    date_key        TEXT NOT NULL,
    captured_at     REAL NOT NULL,
    precision       TEXT NOT NULL DEFAULT 'year',
    confidence      REAL NOT NULL DEFAULT 0,
    method          TEXT NOT NULL DEFAULT '',
    reasons         TEXT NOT NULL DEFAULT '[]',
    state           TEXT NOT NULL DEFAULT 'waiting',
    was_date_key    TEXT,
    was_captured_at REAL,
    was_source      TEXT,
    found_at        REAL NOT NULL DEFAULT 0,
    decided_by      INTEGER,
    decided_at      REAL
);
CREATE INDEX IF NOT EXISTS idx_date_guesses_state ON date_guesses(state, confidence);
"""

WAITING, ACCEPTED, DECLINED = "waiting", "accepted", "declined"
#: ``assets.date_source`` of a photograph showing under an accepted estimate.
#: Kept through every rescan, as a date set by hand is (storage/db_assets.py).
ESTIMATED = "estimated"


def create(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _lock():
    from ...storage import db                                  # noqa: PLC0415
    return db._write_lock                                       # noqa: SLF001


def forget_waiting(conn: sqlite3.Connection) -> None:
    """Drop every unanswered date before a new look; answered ones stay."""
    with _lock():
        conn.execute("DELETE FROM date_guesses WHERE state=?", (WAITING,))
        conn.commit()


def keep(conn: sqlite3.Connection, guesses: Iterable[dict[str, Any]]) -> int:
    """Store what a look found, with the date each photograph had then. A
    photograph already answered is left as it was answered. Returns how many
    were stored."""
    now = time.time()
    rows = [(int(g["asset_id"]), g["date_key"], float(g["captured_at"]), g["precision"],
             round(float(g["confidence"]), 3), g["method"],
             json.dumps(g.get("reasons") or [], ensure_ascii=False),
             g.get("was_date_key") or "", g.get("was_captured_at"), g.get("was_source") or "",
             now) for g in guesses]
    with _lock():
        before = conn.total_changes
        conn.executemany(
            "INSERT INTO date_guesses(asset_id, date_key, captured_at, precision, confidence, "
            "method, reasons, was_date_key, was_captured_at, was_source, state, found_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,'waiting',?) "
            "ON CONFLICT(asset_id) DO UPDATE SET date_key=excluded.date_key, "
            "captured_at=excluded.captured_at, precision=excluded.precision, "
            "confidence=excluded.confidence, method=excluded.method, reasons=excluded.reasons, "
            "was_date_key=excluded.was_date_key, was_captured_at=excluded.was_captured_at, "
            "was_source=excluded.was_source, found_at=excluded.found_at "
            "WHERE date_guesses.state='waiting'", rows)
        conn.commit()
        return conn.total_changes - before


def _ids(conn, state: str, ids: Iterable[int] | None, min_confidence: float | None) -> list[int]:
    if ids is not None:
        wanted = [int(i) for i in ids]
        if not wanted:
            return []
        found = []
        for start in range(0, len(wanted), 500):
            part = wanted[start:start + 500]
            found += [int(r[0]) for r in conn.execute(
                f"SELECT asset_id FROM date_guesses WHERE state=? AND asset_id IN "
                f"({','.join('?' * len(part))})", (state, *part))]
        return found
    floor = float(min_confidence or 0.0)
    return [int(r[0]) for r in conn.execute(
        "SELECT asset_id FROM date_guesses WHERE state=? AND confidence>=?", (state, floor))]


def accept(conn: sqlite3.Connection, ids: Iterable[int] | None = None, *,
           min_confidence: float | None = None, user_id: int | None = None) -> int:
    """Show these photographs under the dates found for them. A photograph
    whose date has changed since it was looked at (set by hand, or a camera
    date found by a rescan) is left alone: what is known beats a guess."""
    done = 0
    now = time.time()
    with _lock():
        for asset_id in _ids(conn, WAITING, ids, min_confidence):
            cur = conn.execute(
                "UPDATE assets SET date_key=(SELECT date_key FROM date_guesses WHERE asset_id=?), "
                "captured_at=(SELECT captured_at FROM date_guesses WHERE asset_id=?), "
                "date_source=? WHERE id=? AND date_source NOT IN ('manual', ?) AND EXISTS ("
                "SELECT 1 FROM date_guesses g WHERE g.asset_id=? AND g.was_source=assets.date_source "
                "AND g.was_date_key=assets.date_key)",
                (asset_id, asset_id, ESTIMATED, asset_id, ESTIMATED, asset_id))
            if not cur.rowcount:
                continue
            conn.execute("UPDATE date_guesses SET state=?, decided_by=?, decided_at=? "
                         "WHERE asset_id=?", (ACCEPTED, user_id, now, asset_id))
            done += 1
        conn.commit()
    return done


def decline(conn: sqlite3.Connection, ids: Iterable[int], *, user_id: int | None = None) -> int:
    """Leave these photographs at the dates they have, and stop offering these."""
    found = _ids(conn, WAITING, ids, None)
    with _lock():
        for start in range(0, len(found), 500):
            part = found[start:start + 500]
            conn.execute(f"UPDATE date_guesses SET state=?, decided_by=?, decided_at=? "
                         f"WHERE asset_id IN ({','.join('?' * len(part))})",
                         (DECLINED, user_id, time.time(), *part))
        conn.commit()
    return len(found)


def undo(conn: sqlite3.Connection, ids: Iterable[int] | None = None) -> int:
    """Put back the date each accepted photograph had before, and offer the
    estimate again. One whose date was changed since (set by hand, or a
    camera date found) keeps that date; only the estimate is let go."""
    done = 0
    with _lock():
        for asset_id in _ids(conn, ACCEPTED, ids, None):
            guess = conn.execute("SELECT * FROM date_guesses WHERE asset_id=?",
                                 (asset_id,)).fetchone()
            cur = conn.execute(
                "UPDATE assets SET date_key=?, captured_at=?, date_source=? "
                "WHERE id=? AND date_source=? AND date_key=?",
                (guess["was_date_key"] or "", guess["was_captured_at"],
                 guess["was_source"] or "mtime", asset_id, ESTIMATED, guess["date_key"]))
            done += cur.rowcount
            if cur.rowcount:
                conn.execute("UPDATE date_guesses SET state=?, decided_by=NULL, decided_at=NULL "
                             "WHERE asset_id=?", (WAITING, asset_id))
            else:
                conn.execute("DELETE FROM date_guesses WHERE asset_id=?", (asset_id,))
        conn.commit()
    return done


def again(conn: sqlite3.Connection) -> int:
    """Offer every declined estimate again."""
    with _lock():
        cur = conn.execute("UPDATE date_guesses SET state=?, decided_by=NULL, decided_at=NULL "
                           "WHERE state=?", (WAITING, DECLINED))
        conn.commit()
    return cur.rowcount


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    try:
        rows = conn.execute("SELECT state, COUNT(*) n FROM date_guesses GROUP BY state").fetchall()
    except sqlite3.OperationalError:
        return {}
    return {str(r["state"]): int(r["n"]) for r in rows}


def listing(conn: sqlite3.Connection, state: str, *, limit: int, offset: int,
            min_confidence: float = 0.0, method: str = "") -> tuple[list[dict[str, Any]], int]:
    """One page of *state*, most certain first, with the photographs' rows."""
    where = "g.state=? AND g.confidence>=? AND a.trashed=0"
    params: list[Any] = [state, float(min_confidence)]
    if method:
        where += " AND g.method=?"
        params.append(method)
    total = conn.execute(f"SELECT COUNT(*) FROM date_guesses g JOIN assets a ON a.id=g.asset_id "
                         f"WHERE {where}", params).fetchone()[0]
    rows = conn.execute(
        "SELECT g.*, a.filename, a.folder, a.date_key AS now_date_key, "
        "a.date_source AS now_source, a.thumb, a.width, a.height, a.rotation, a.indexed_at, "
        "a.mtime, a.kind FROM date_guesses g JOIN assets a ON a.id=g.asset_id "
        f"WHERE {where} ORDER BY g.confidence DESC, g.asset_id LIMIT ? OFFSET ?",
        (*params, int(limit), int(offset))).fetchall()
    return [dict(r) for r in rows], int(total)
