"""Which photograph an edited copy was made from (5.8, editing comparisons).

The photo editor, colour and every other edit save a *copy* beside the
original and never write to the original (api.save_edited_copy). Until 5.8
nothing said which original a copy came from but its caption, so the viewer
could compare a colour copy with its original (features/colour_copies) and
nothing else. Every edited copy is now recorded here when it joins the
library, directly or once an administrator approves it.

A copy saved before this table existed is found once by its caption,
"Edited copy of NAME" or "Colour copy of NAME", among the photographs in the
same library folder and sub-folder, and recorded then.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS edit_sources (
    asset_id   INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    source_id  INTEGER NOT NULL,
    made_by    INTEGER,
    made_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_edit_sources_source ON edit_sources(source_id);
CREATE TRIGGER IF NOT EXISTS edit_sources_follow_asset AFTER DELETE ON assets
BEGIN DELETE FROM edit_sources WHERE asset_id = OLD.id OR source_id = OLD.id; END;
"""

#: The captions an edited copy is saved with (api.save_edited_copy).
_CAPTIONS = ("Edited copy of ", "Colour copy of ")


def create(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def record(conn: sqlite3.Connection, asset_id: int, source_id: int,
           made_by: int | None = None) -> None:
    """Note that *asset_id* is an edited copy of *source_id* (not committed)."""
    if int(asset_id) == int(source_id):
        return
    conn.execute("INSERT OR REPLACE INTO edit_sources(asset_id, source_id, made_by, made_at) "
                 "VALUES (?,?,?,?)", (int(asset_id), int(source_id), made_by, time.time()))


def source_of(conn: sqlite3.Connection, row: dict[str, Any]) -> int | None:
    """The original *row* (an asset) was edited from, or None."""
    asset_id = int(row["id"])
    found = conn.execute("SELECT source_id FROM edit_sources WHERE asset_id=?",
                         (asset_id,)).fetchone()
    if found:
        return int(found[0])
    try:
        found = conn.execute("SELECT source_id FROM colour_copies WHERE asset_id=?",
                             (asset_id,)).fetchone()
    except sqlite3.OperationalError:
        found = None
    if found:
        return int(found[0])
    caption = str(row.get("caption") or "")
    name = next((caption[len(p):] for p in _CAPTIONS if caption.startswith(p)), "")
    if not name or "-edited-" not in str(row.get("filename") or ""):
        return None
    found = conn.execute(
        "SELECT id FROM assets WHERE root=? AND COALESCE(folder,'')=? AND filename=? "
        "AND id<>? AND kind='picture' ORDER BY id LIMIT 1",
        (row.get("root"), row.get("folder") or "", name, asset_id)).fetchone()
    if not found:
        return None
    record(conn, asset_id, int(found[0]))
    conn.commit()
    return int(found[0])


def copies_of(conn: sqlite3.Connection, source_id: int) -> list[int]:
    """The edited copies recorded for *source_id*, newest first."""
    ids = [int(r[0]) for r in conn.execute(
        "SELECT asset_id FROM edit_sources WHERE source_id=? ORDER BY made_at DESC",
        (int(source_id),))]
    try:
        ids += [int(r[0]) for r in conn.execute(
            "SELECT asset_id FROM colour_copies WHERE source_id=? ORDER BY made_at DESC",
            (int(source_id),))]
    except sqlite3.OperationalError:
        pass
    return list(dict.fromkeys(ids))
