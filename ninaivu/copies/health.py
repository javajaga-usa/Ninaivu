"""Backup health: is every photograph kept, where, and how sure are we?

The Health page already says how many photographs are in two places
(ledger.headline) and what the last backup drill found (copies/drill.py).
That is two numbers. A household deciding whether it can let a disk go, or
whether last month's cloud upload ever finished, needs to see each place a
copy is kept on its own, and to tell three different things apart that the
word "backed up" hides:

* **uploaded** — the copy's engine sent it and the other end took it;
* **verified** — somebody compared the copy's *contents* with the
  photograph since: the second disk reads every file back, the Secondary
  confirms each fingerprint. Google Drive and the off-site bucket only say
  they received the right number of bytes, and that is said, not dressed up;
* **recovered** — a sample was actually restored from it and matched
  (the backup drill, into a scratch folder of its own).

Evidence goes out of date. A check older than :data:`STALE_DAYS`, a drill
older than its schedule allows, or a destination that cannot be reached right
now is shown as *unknown*, never as the good news it once was.

The places are kept apart: the **library** itself (where the originals live),
the **second disk**, **Google Drive** (cloud upload), the **off-site copy**
(encrypted, in a bucket or folder away from home) and the **Secondary**
computer. A photograph is one fingerprint, however many files in the library
have its bytes, and it may be kept at several places at once.

Beside each place: what is still owed and, from the pace of the transfers it
recorded recently, roughly how long that will take; whether a run that is
under way has stopped making progress (*stalled*) or one that should have run
has not got anywhere for days; and when it was last tried again after
trouble.

Then the gaps: the photographs with no confirmed copy anywhere, and those
with only one, against the household's protection policy
(``backup_policy_copies``, copies besides the library; two by default). And,
before a delete that would leave a photograph below that policy, a warning
(:func:`before_delete`).

Everything here reads the ledger and the engines' own records. Nothing is
sent, checked or changed by asking. The totals are built so that they add
up: for every place, kept plus owed is the number of photographs in the
library; no copy plus one copy plus more is that number too; and the
photographs not fingerprinted yet are counted on their own (``reconciles``).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import ledger

log = logging.getLogger(__name__)

__all__ = ["PLACES", "CONTENT_CHECKED", "STALE_DAYS", "STALL_AFTER", "OVERDUE_DAYS",
           "DEFAULT_POLICY", "policy", "library", "coverage", "gaps", "gap_items",
           "pace", "transfer", "evidence", "report", "before_delete", "stalled", "EVENT",
           "tell_if_stalled"]

#: Every place a copy may be kept, in the order the page shows them. The
#: library is where the originals are; the others are ledger destinations.
PLACES = ("library", "mirror", "drive", "offsite", "secondary")

#: The destinations whose own confirmation compares the copy's contents with
#: the photograph: the second disk reads each file back as it copies it and
#: the whole disk again on a schedule; the Secondary hashes what it holds
#: and the Primary holds that to the fingerprint. Drive and the off-site
#: bucket confirm only that they hold the right number of bytes.
CONTENT_CHECKED = frozenset({"mirror", "secondary"})

#: What each destination's own record actually proves, for the page to say.
CONFIRMS = {
    "mirror": "read_back",
    "secondary": "fingerprint",
    "drive": "accepted",
    "offsite": "size",
}

#: Evidence older than this many days is shown as unknown.
STALE_DAYS = 90

#: A drill this much older than its schedule (or older than STALE_DAYS when
#: it runs only when asked) no longer says what the copies are like now.
DRILL_GRACE_DAYS = 7

#: A run under way that has recorded nothing for this long is stalled.
STALL_AFTER = 3600.0

#: A destination with photographs owed, set to run by itself, that has not
#: confirmed anything for this many days is stalled too.
OVERDUE_DAYS = 3

#: Copies besides the library the household asks for, unless it says otherwise.
DEFAULT_POLICY = 2

#: Transfers further apart than this are two separate runs when the pace is
#: worked out.
SESSION_GAP = 15 * 60.0

#: How far back the pace is worked out from.
PACE_WINDOW = 7 * 86400.0

#: The notification event a stalled copy is sent as (utils/notify.py).
EVENT = "copies_stalled"

_HELD = ledger.HELD

#: What was seen of each destination's runs, to tell a stalled one: by
#: (state folder, destination), when it was first seen running and when it
#: last recorded a transfer.
_seen: dict[tuple[str, str], dict[str, float]] = {}
_seen_lock = threading.Lock()


def policy(cfg) -> int:
    """Copies besides the library the household wants of every photograph."""
    try:
        wanted = int(getattr(cfg, "backup_policy_copies", DEFAULT_POLICY))
    except (TypeError, ValueError):
        wanted = DEFAULT_POLICY
    return max(1, min(wanted, len(PLACES) - 1))


# -- the library and the ledger, photograph by photograph -------------------------

def _marks(roots: Sequence[str]) -> tuple[str, list[str]]:
    return ",".join("?" * len(roots)) or "''", [str(r) for r in roots]


def _ready(conn: sqlite3.Connection) -> bool:
    return (ledger._has_table(conn, "assets") and ledger._has_table(conn, "locations")  # noqa: SLF001
            and ledger._has_table(conn, "copies"))                                      # noqa: SLF001


def _photographs(roots: Sequence[str]) -> tuple[str, list[str]]:
    """One row per photograph in the library: its fingerprint, the first file
    with its bytes, and its size. A file in the bin is not in the library."""
    marks, args = _marks(roots)
    return (f"SELECT l.fingerprint AS fp, MIN(a.id) AS id, MAX(a.size) AS size, "
            f"COUNT(*) AS files FROM assets a {ledger._FINGERPRINTED} "        # noqa: SLF001
            f"WHERE a.trashed = 0 AND a.root IN ({marks}) GROUP BY l.fingerprint"), args


def _destinations() -> list[str]:
    return [p for p in PLACES if p != "library"]


def _held(cutoff: float) -> str:
    """One row per fingerprint the ledger says is kept somewhere: how many
    places keep it, and, for each destination, whether it does and whether
    its contents were checked there since *cutoff*."""
    flags = []
    for name in _destinations():
        flags.append(f"MAX(destination = '{name}') AS h_{name}")
        flags.append(f"MAX(destination = '{name}' AND verified_at >= {float(cutoff)!r}) "
                     f"AS f_{name}")
    return (f"SELECT fingerprint AS fp, COUNT(*) AS n, {', '.join(flags)} FROM copies "
            f"WHERE state IN ('{_HELD[0]}', '{_HELD[1]}') GROUP BY fingerprint")


def library(conn: sqlite3.Connection, roots: Sequence[str], *,
            present: Iterable[str] | None = None) -> dict[str, Any]:
    """The library's own row: photographs, files, bytes, how many are not
    fingerprinted yet, and how many are on a library drive that is not
    connected right now (*present*: the roots that are; all when None)."""
    out = {"name": "library", "photographs": 0, "files": 0, "bytes": 0,
           "unfingerprinted": 0, "unfingerprinted_bytes": 0, "unavailable": 0,
           "duplicate_files": 0, "roots": len(roots), "roots_away": 0}
    if not _ready(conn) or not roots:
        return out
    marks, args = _marks(roots)
    sql, params = _photographs(roots)
    row = conn.execute(f"SELECT COUNT(*), COALESCE(SUM(size), 0), COALESCE(SUM(files), 0) "
                       f"FROM ({sql})", params).fetchone()
    bare = conn.execute(
        f"SELECT COUNT(*), COALESCE(SUM(a.size), 0) FROM assets a WHERE a.trashed = 0 "
        f"AND a.root IN ({marks}) AND a.id NOT IN (SELECT l.asset_id FROM locations l "
        "WHERE l.place = 'library' AND l.fingerprint IS NOT NULL)", args).fetchone()
    out.update(photographs=int(row[0]) + int(bare[0]), bytes=int(row[1]) + int(bare[1]),
               files=int(row[2]) + int(bare[0]), unfingerprinted=int(bare[0]),
               unfingerprinted_bytes=int(bare[1]),
               duplicate_files=int(row[2]) - int(row[0]))
    if present is not None:
        here = {str(r) for r in present}
        away = [str(r) for r in roots if str(r) not in here]
        out["roots_away"] = len(away)
        if away:
            gone, gone_args = _marks(away)
            # A photograph is out of reach only when every file with its
            # bytes is on a drive that is not connected.
            out["unavailable"] = int(conn.execute(
                f"SELECT COUNT(*) FROM ({sql}) p WHERE NOT EXISTS (SELECT 1 FROM assets a "
                f"{ledger._FINGERPRINTED} WHERE l.fingerprint = p.fp AND a.trashed = 0 "  # noqa: SLF001
                f"AND a.root IN ({marks}) AND a.root NOT IN ({gone}))",
                [*params, *args, *gone_args]).fetchone()[0])
    return out


def coverage(conn: sqlite3.Connection, roots: Sequence[str], *, now: float,
             stale_days: float = STALE_DAYS) -> dict[str, Any]:
    """For every destination, the library's photographs it keeps and the ones
    still owed, in photographs and bytes; and how many photographs have no
    copy, one, and more. One pass over the library and the ledger."""
    names = _destinations()
    empty = {"photographs": 0, "bytes": 0, "copies": {"0": 0, "1": 0, "2+": 0},
             "copies_bytes": {"0": 0, "1": 0, "2+": 0},
             "places": {n: {"kept": 0, "kept_bytes": 0, "owed": 0, "owed_bytes": 0,
                            "checked": 0} for n in names}}
    if not _ready(conn) or not roots:
        return empty
    cutoff = now - stale_days * 86400
    sql, params = _photographs(roots)
    sums = ["COUNT(*)", "COALESCE(SUM(p.size), 0)",
            "COALESCE(SUM(COALESCE(h.n, 0) = 0), 0)",
            "COALESCE(SUM(CASE WHEN COALESCE(h.n, 0) = 0 THEN p.size END), 0)",
            "COALESCE(SUM(h.n = 1), 0)", "COALESCE(SUM(CASE WHEN h.n = 1 THEN p.size END), 0)",
            "COALESCE(SUM(h.n >= 2), 0)", "COALESCE(SUM(CASE WHEN h.n >= 2 THEN p.size END), 0)"]
    for name in names:
        sums += [f"COALESCE(SUM(h.h_{name}), 0)",
                 f"COALESCE(SUM(CASE WHEN h.h_{name} THEN p.size END), 0)",
                 f"COALESCE(SUM(h.f_{name}), 0)"]
    row = conn.execute(f"SELECT {', '.join(sums)} FROM ({sql}) p "
                       f"LEFT JOIN ({_held(cutoff)}) h ON h.fp = p.fp", params).fetchone()
    total, total_bytes = int(row[0]), int(row[1])
    out = {"photographs": total, "bytes": total_bytes,
           "copies": {"0": int(row[2]), "1": int(row[4]), "2+": int(row[6])},
           "copies_bytes": {"0": int(row[3]), "1": int(row[5]), "2+": int(row[7])},
           "places": {}}
    for index, name in enumerate(names):
        kept, kept_bytes, checked = (int(v) for v in row[8 + 3 * index: 11 + 3 * index])
        out["places"][name] = {"kept": kept, "kept_bytes": kept_bytes,
                               "owed": total - kept, "owed_bytes": total_bytes - kept_bytes,
                               "checked": checked}
    return out


def gaps(conn: sqlite3.Connection, roots: Sequence[str], wanted: int) -> dict[str, int]:
    """Photographs kept nowhere but the library, kept at one place only, and
    kept at fewer places than the household asks for (*wanted*)."""
    out = {"none": 0, "one": 0, "below_policy": 0, "policy": int(wanted)}
    if not _ready(conn) or not roots:
        return out
    sql, params = _photographs(roots)
    row = conn.execute(
        f"SELECT COALESCE(SUM(COALESCE(h.n, 0) = 0), 0), COALESCE(SUM(h.n = 1), 0), "
        f"COALESCE(SUM(COALESCE(h.n, 0) < ?), 0) FROM ({sql}) p "
        f"LEFT JOIN ({_held(0)}) h ON h.fp = p.fp", [int(wanted), *params]).fetchone()
    out.update(none=int(row[0]), one=int(row[1]), below_policy=int(row[2]))
    return out


def gap_items(conn: sqlite3.Connection, roots: Sequence[str], *, copies: int,
              limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """The photographs kept at exactly *copies* places besides the library
    (0 or 1), largest first, with the places that keep them."""
    if not _ready(conn) or not roots:
        return {"total": 0, "items": []}
    limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
    sql, params = _photographs(roots)
    holders = ("SELECT fingerprint AS fp, COUNT(*) AS n, GROUP_CONCAT(destination) AS places "
               f"FROM copies WHERE state IN ('{_HELD[0]}', '{_HELD[1]}') GROUP BY fingerprint")
    base = (f"FROM ({sql}) p LEFT JOIN ({holders}) h ON h.fp = p.fp "
            "JOIN assets a ON a.id = p.id WHERE COALESCE(h.n, 0) = ?")
    args = [*params, int(copies)]
    total = conn.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
    rows = conn.execute(
        f"SELECT a.id, a.filename, a.rel_path, a.root, p.size, a.kind, a.thumb, p.files, "
        f"h.places {base} ORDER BY p.size DESC, a.id LIMIT ? OFFSET ?",
        [*args, limit, offset]).fetchall()
    return {"total": int(total), "items": [{
        "id": int(r[0]), "name": r[1], "path": r[2], "size": int(r[4] or 0), "kind": r[5],
        "has_thumb": bool(r[6]), "files": int(r[7]),
        "places": sorted(p for p in str(r[8] or "").split(",") if p)} for r in rows]}


# -- the pace of each destination's transfers -------------------------------------

def _transfers(conn: sqlite3.Connection, name: str, since: float, *,
               state_dir: Path | str | None = None) -> list[tuple[float, int]]:
    """(when, bytes) of every file the destination's own record says it took
    since *since*, oldest first. Files that were already there, and so took
    no time, are left out."""
    try:
        if name == "mirror" and ledger._has_table(conn, "mirror_copies"):        # noqa: SLF001
            found = ("AND origin != 'found' " if "origin" in ledger._columns(conn, "mirror_copies")  # noqa: SLF001
                     else "")
            sql = ("SELECT copied_at, size FROM mirror_copies WHERE copied_at >= ? "
                   f"{found}ORDER BY copied_at")
        elif name == "offsite" and ledger._has_table(conn, "offsite_copies"):    # noqa: SLF001
            sql = ("SELECT uploaded_at, size FROM offsite_copies WHERE uploaded_at >= ? "
                   "ORDER BY uploaded_at")
        elif name == "drive" and ledger._has_table(conn, "cloud_uploads"):       # noqa: SLF001
            sql = ("SELECT done_at, size FROM cloud_uploads WHERE state = 'done' "
                   "AND done_at >= ? ORDER BY done_at")
        elif name == "secondary":
            folder = Path(state_dir) if state_dir else ledger.state_dir_of(conn)
            if folder is None or not (folder / ledger.SENT).is_file():
                return []
            with closing(sqlite3.connect(f"{(folder / ledger.SENT).as_uri()}?mode=ro",
                                         uri=True, timeout=5)) as sent:
                if not ledger._has_table(sent, "sent"):                          # noqa: SLF001
                    return []
                return [(float(t), int(s or 0)) for t, s in sent.execute(
                    "SELECT sent_at, size FROM sent WHERE sent_at >= ? ORDER BY sent_at",
                    (since,))]
        else:
            return []
        return [(float(t), int(s or 0)) for t, s in conn.execute(sql, (since,)) if t]
    except sqlite3.Error as exc:
        log.debug("could not read the transfers of %s: %s", name, exc)
        return []


def pace(transfers: Sequence[tuple[float, int]], *, gap: float = SESSION_GAP) -> float | None:
    """Bytes a second while the destination was taking files, from its
    recent transfers; None when there is too little to tell.

    Transfers further apart than *gap* are separate runs, and the time
    between runs is not counted. The first file of each run is left out of
    the bytes: its time is when it finished, and when it began is unknown.
    """
    seconds = 0.0
    moved = 0
    first = last = None
    for at, size in transfers:
        if last is not None and at - last <= gap:
            moved += size
            last = at
            continue
        if first is not None and last is not None:
            seconds += last - first
        first = last = at
    if first is not None and last is not None:
        seconds += last - first
    if seconds < 60 or moved <= 0:
        return None
    return moved / seconds


def _watch(key: tuple[str, str], *, running: bool, last_transfer: float,
           now: float) -> dict[str, float]:
    """Remember when a run was first seen under way, so one that records
    nothing for :data:`STALL_AFTER` can be told from one that just began."""
    with _seen_lock:
        seen = _seen.setdefault(key, {})
        if running:
            seen.setdefault("running_since", now)
        else:
            seen.pop("running_since", None)
        seen["last_transfer"] = max(seen.get("last_transfer", 0.0), last_transfer)
        return dict(seen)


def stalled(*, running: bool, automatic: bool, owed: int, last_transfer: float,
            running_since: float | None, last_success: float, now: float) -> dict[str, Any]:
    """Whether a destination has stopped getting anywhere, and since when.

    A run under way stalls when it has recorded nothing for
    :data:`STALL_AFTER` (counted from when it was first seen running, if
    later). A destination that runs by itself, with photographs owed, stalls
    when nothing has been confirmed there for :data:`OVERDUE_DAYS` days.
    """
    if owed <= 0:
        return {"stalled": False, "since": 0.0, "why": ""}
    if running:
        since = max(last_transfer, running_since or 0.0)
        if since and now - since >= STALL_AFTER:
            return {"stalled": True, "since": since, "why": "no_progress"}
        return {"stalled": False, "since": 0.0, "why": ""}
    if automatic:
        since = max(last_transfer, last_success)
        if since and now - since >= OVERDUE_DAYS * 86400:
            return {"stalled": True, "since": since, "why": "overdue"}
    return {"stalled": False, "since": 0.0, "why": ""}


def transfer(conn: sqlite3.Connection, name: str, status: dict[str, Any], owed_bytes: int,
             owed: int, *, now: float, state_dir: Path | str | None = None) -> dict[str, Any]:
    """What is still owed at one destination, about how long it takes at the
    recent pace, and whether it is stalled or being tried again."""
    moves = _transfers(conn, name, now - PACE_WINDOW, state_dir=state_dir)
    last_transfer = moves[-1][0] if moves else 0.0
    if not moves:
        # Nothing in the window: the newest transfer at all, for "since when".
        older = _transfers(conn, name, 0.0, state_dir=state_dir)
        last_transfer = older[-1][0] if older else 0.0
    speed = pace(moves)
    running = bool(status.get("running"))
    key = (str(state_dir or ledger.state_dir_of(conn) or id(conn)), name)
    seen = _watch(key, running=running, last_transfer=last_transfer, now=now)
    detail = status.get("detail") or {}
    schedule = status.get("schedule") or {}
    stall = stalled(running=running, automatic=bool(schedule.get("automatic")) and
                    bool(status.get("on")), owed=owed, last_transfer=last_transfer,
                    running_since=seen.get("running_since"),
                    last_success=float(status.get("last_finished") or 0), now=now)
    attempt = float(detail.get("last_attempt") or 0)
    retrying = bool(status.get("on")) and bool(status.get("error") or status.get("problems")) \
        and owed > 0
    return {"owed": int(owed), "owed_bytes": int(owed_bytes), "running": running,
            "pace_bytes_per_s": round(speed, 1) if speed else None,
            "eta_seconds": int(owed_bytes / speed) if speed and owed_bytes > 0 else
            (0 if owed_bytes <= 0 else None),
            "last_transfer": last_transfer, "stalled": stall["stalled"],
            "stalled_since": stall["since"], "stalled_why": stall["why"],
            "retrying": retrying, "last_attempt": attempt}


# -- uploaded, verified, recovered ------------------------------------------------

def _drill_for(history: Sequence[dict[str, Any]], name: str) -> dict[str, Any] | None:
    """The newest drill that checked *name* (not off), with when it ended."""
    for drill in history:
        for copy in drill.get("copies") or []:
            if copy.get("name") == name and copy.get("status") not in ("off", None):
                return {**copy, "ended_at": float(drill.get("ended_at") or 0)}
    return None


def evidence(name: str, status: dict[str, Any], place: dict[str, Any],
             history: Sequence[dict[str, Any]], *, now: float, drill_every_days: int,
             stale_days: float = STALE_DAYS) -> dict[str, Any]:
    """The three kinds of evidence for one destination, each ``known``,
    ``none`` (nothing yet) or ``unknown`` (out of date, or the destination
    cannot be reached now)."""
    away = bool(status.get("on")) and bool(status.get("problems"))
    stale = stale_days * 86400
    detail = status.get("detail") or {}
    ledger_row = status.get("ledger") or {}

    kept = int(place.get("kept") or 0)
    uploaded = {"count": kept, "bytes": int(place.get("kept_bytes") or 0),
                "at": float(ledger_row.get("verified_at") or 0),
                "unconfirmed": int(ledger_row.get("unconfirmed") or 0),
                "state": "known" if kept else "none"}

    verified: dict[str, Any] = {"how": CONFIRMS.get(name, ""), "count": None, "at": 0.0}
    if name not in CONTENT_CHECKED:
        # Drive and the bucket never compare contents: only a restore can.
        verified["state"] = "unknown"
        verified["why"] = "not_checked_there"
    else:
        checked = int(place.get("checked") or 0)
        verified["count"] = checked
        at = float(detail.get("last_verified") or 0) if name == "mirror" else 0.0
        verified["at"] = at or uploaded["at"]
        # Checked longer ago than STALE_DAYS: kept, but not known to be sound.
        verified["stale"] = max(0, kept - checked)
        if away:
            verified.update(state="unknown", why="unavailable")
        elif not kept:
            verified["state"] = "none"
        elif not checked:
            verified.update(state="unknown", why="stale")
        else:
            verified["state"] = "known"

    drill = _drill_for(history, name)
    recovered: dict[str, Any] = {"checked": 0, "passed": 0, "failed": 0, "at": 0.0,
                                 "status": "none", "state": "none", "files": []}
    if drill is not None:
        ended = float(drill.get("ended_at") or 0)
        limit = ((drill_every_days + DRILL_GRACE_DAYS) * 86400 if drill_every_days
                 else stale)
        recovered.update(checked=int(drill.get("checked") or 0),
                         passed=int(drill.get("passed") or 0),
                         failed=int(drill.get("failed") or 0), at=ended,
                         status=str(drill.get("status") or ""),
                         files=[{k: f.get(k) for k in ("path", "ok", "checked", "fingerprint",
                                                         "why") if k in f}
                                for f in (drill.get("files") or [])][:10])
        if recovered["status"] in ("passed", "failed"):
            recovered["state"] = "known"
        else:
            recovered["state"] = "unknown"
            recovered["why"] = "not_checked"
        if now - ended > limit:
            recovered.update(state="unknown", why="stale")
        elif away and recovered["state"] == "known" and recovered["status"] == "passed":
            recovered.update(state="unknown", why="unavailable")
    return {"uploaded": uploaded, "verified": verified, "recovered": recovered}


def _contact(status: dict[str, Any], last_transfer: float, *, now: float) -> dict[str, Any]:
    at = max(float(status.get("last_finished") or 0), last_transfer)
    if not status.get("on"):
        state = "off"
    elif status.get("problems"):
        state = "unavailable"
    elif not at:
        state = "none"
    elif now - at > STALE_DAYS * 86400:
        state = "stale"
    else:
        state = "ok"
    return {"at": at, "state": state}


# -- the whole page ---------------------------------------------------------------

def report(conn: sqlite3.Connection, roots: Sequence[str], statuses: Sequence[dict[str, Any]],
           *, history: Sequence[dict[str, Any]] = (), wanted: int = DEFAULT_POLICY,
           drill_every_days: int = 0, now: float | None = None,
           present: Iterable[str] | None = None,
           state_dir: Path | str | None = None) -> dict[str, Any]:
    """The backup health page: the library, each destination (from its
    *statuses*, copies.Destination.status() with its ``ledger``), the gaps
    against the policy, and whether the totals add up."""
    now = time.time() if now is None else float(now)
    lib = library(conn, roots, present=present)
    cover = coverage(conn, roots, now=now)
    places: list[dict[str, Any]] = [lib]
    by_name = {s.get("name"): s for s in statuses}
    for name in _destinations():
        status = by_name.get(name) or {"name": name, "on": False, "problems": [],
                                       "ledger": {}}
        place = cover["places"].get(name) or {}
        move = transfer(conn, name, status, int(place.get("owed_bytes") or 0),
                        int(place.get("owed") or 0), now=now, state_dir=state_dir)
        places.append({
            "name": name, "kind": status.get("kind", ""), "on": bool(status.get("on")),
            "encrypts": bool(status.get("encrypts")), "where": (status.get("detail") or {})
            .get("where", ""), "problems": list(status.get("problems") or []),
            "error": str(status.get("error") or ""), "confirms": CONFIRMS.get(name, ""),
            "coverage": {**place, "photographs": cover["photographs"],
                         "percent": round(100.0 * int(place.get("kept") or 0) /
                                          cover["photographs"], 1)
                         if cover["photographs"] else 0.0},
            "contact": _contact(status, move["last_transfer"], now=now),
            "evidence": evidence(name, status, place, history, now=now,
                                 drill_every_days=drill_every_days),
            "transfer": move,
        })
    gap = gaps(conn, roots, wanted)
    fingerprinted = cover["photographs"]
    checks = {
        "places": all(int(p["coverage"].get("kept", 0)) + int(p["coverage"].get("owed", 0))
                      == fingerprinted for p in places[1:]),
        "copies": sum(cover["copies"].values()) == fingerprinted,
        "library": fingerprinted + lib["unfingerprinted"] == lib["photographs"],
        "gaps": gap["none"] == cover["copies"]["0"] and gap["one"] == cover["copies"]["1"],
    }
    return {"at": now, "policy": wanted, "places": places,
            "photographs": lib["photographs"], "fingerprinted": fingerprinted,
            "copies": cover["copies"], "copies_bytes": cover["copies_bytes"], "gaps": gap,
            "reconciles": all(checks.values()), "checks": checks,
            "stalled": [p["name"] for p in places[1:] if p["transfer"]["stalled"]]}


# -- before a delete --------------------------------------------------------------

def before_delete(conn: sqlite3.Connection, roots: Sequence[str], *, wanted: int,
                  destination: str | None = None,
                  files: Sequence[tuple[str, str]] = (),
                  asset_ids: Sequence[int] = (),
                  bin_ids: Sequence[int] = ()) -> dict[str, Any]:
    """What a delete would do to the protection policy, before it is done.

    * Deleting copies at *destination* (*files*: ``(root, rel_path)`` of the
      library files whose copies go): the photographs that would then be kept
      at fewer places than *wanted*, and at none.
    * Moving library files to the bin (*asset_ids*) or erasing them from it
      for good (*bin_ids*): the photographs whose only copy is the library,
      or one other place, for which this is the last of them or nearly.
      A photograph with other files of the same bytes still in the library
      is not touched by the delete, and is not counted.
    """
    out = {"policy": int(wanted), "photographs": 0, "below_policy": 0, "no_copy": 0,
           "one_copy": 0, "unknown": 0}
    if not _ready(conn):
        return out
    marks, args = _marks(roots)
    held_sql = (f"SELECT COUNT(*) FROM copies WHERE fingerprint = ? AND state IN "
                f"('{_HELD[0]}', '{_HELD[1]}')")
    prints: dict[str, int] = {}
    unknown = 0
    if destination is not None:
        for root, rel in files:
            row = conn.execute(f"SELECT l.fingerprint FROM assets a {ledger._FINGERPRINTED} "  # noqa: SLF001
                               "WHERE a.root = ? AND a.rel_path = ? AND a.trashed = 0",
                               (str(root), str(rel))).fetchone()
            if row is None:
                continue                    # not in the library: no policy to keep
            fp = str(row[0])
            if prints.get(fp) is not None:
                continue
            here = conn.execute(held_sql + " AND destination != ?", (fp, destination)).fetchone()
            prints[fp] = int(here[0])
        out["photographs"] = len(prints)
        out["below_policy"] = sum(1 for n in prints.values() if n < wanted)
        out["no_copy"] = sum(1 for n in prints.values() if n == 0)
        out["one_copy"] = sum(1 for n in prints.values() if n == 1)
        return out

    leaving: dict[str, set[int]] = {}
    for asset_id in asset_ids:
        row = conn.execute(f"SELECT l.fingerprint, a.id FROM assets a {ledger._FINGERPRINTED} "  # noqa: SLF001
                           "WHERE a.id = ?", (int(asset_id),)).fetchone()
        if row is None:
            unknown += 1
            continue
        leaving.setdefault(str(row[0]), set()).add(int(row[1]))
    if bin_ids and ledger._has_table(conn, "recycled"):                     # noqa: SLF001
        for bin_id in bin_ids:
            row = conn.execute(
                "SELECT f.algo || ':' || f.digest FROM recycled r JOIN content_fingerprints f "
                "ON f.asset_id = r.asset_id WHERE r.id = ?", (int(bin_id),)).fetchone() \
                if ledger._has_table(conn, "content_fingerprints") else None          # noqa: SLF001
            if row is None or not row[0]:
                unknown += 1
                continue
            leaving.setdefault(str(row[0]), set())
    for fp, ids in leaving.items():
        others = conn.execute(
            f"SELECT COUNT(*) FROM assets a {ledger._FINGERPRINTED} "             # noqa: SLF001
            f"WHERE l.fingerprint = ? AND a.trashed = 0 AND a.root IN ({marks})"
            + (f" AND a.id NOT IN ({','.join('?' * len(ids))})" if ids else ""),
            [fp, *args, *ids]).fetchone()[0]
        if others:
            continue                        # other files of the same bytes stay
        prints[fp] = int(conn.execute(held_sql, (fp,)).fetchone()[0])
    out["photographs"] = len(prints)
    out["below_policy"] = sum(1 for n in prints.values() if n < wanted)
    out["no_copy"] = sum(1 for n in prints.values() if n == 0)
    out["one_copy"] = sum(1 for n in prints.values() if n == 1)
    out["unknown"] = unknown
    return out


# -- telling somebody ---------------------------------------------------------------

def tell_if_stalled(page: dict[str, Any], notify) -> list[str]:
    """Send one notification naming the copies that are stalled, in counts and
    copy names only (utils/notify.py promises no paths). Returns the names."""
    names = [p["name"] for p in page.get("places", [])[1:] if p["transfer"]["stalled"]]
    if not names or notify is None:
        return names
    lines = []
    for place in page["places"][1:]:
        move = place["transfer"]
        if not move["stalled"]:
            continue
        days = max(0, int((page["at"] - float(move["stalled_since"] or page["at"])) // 86400))
        how = ("a run has recorded nothing for over an hour" if move["stalled_why"] == "no_progress"
               else f"nothing confirmed for {days} days")
        lines.append(f"{_NAMES.get(place['name'], place['name'])}: {move['owed']:,} photographs "
                     f"owed, {how}")
    try:
        notify(EVENT, "A copy of the library has stopped making progress",
               "\n".join(lines + ["The console's Health page has the details."]))
    except Exception:                                               # noqa: BLE001
        log.debug("could not report a stalled copy", exc_info=True)
    return names


#: The destinations as the notification names them (English only: the
#: notifications are sent in English, utils/notify.py).
_NAMES = {"mirror": "Second disk", "drive": "Google Drive", "offsite": "Off-site copy",
          "secondary": "The Secondary"}
