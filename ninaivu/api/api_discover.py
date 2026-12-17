"""Discovery on Home (5.8): people, trips, places, older photographs and what
the family has been doing lately; and an edited copy beside its original.

``GET /api/discover`` is one small answer Home draws its discovery shelves
from. Nothing in it is new information: each shelf is an existing list
(:func:`db.list_people`, :func:`db.list_occasions`, :func:`geo.places`,
:func:`db.list_albums`, the stories told) narrowed by the viewer's own gate,
the same check every gallery listing goes through. So a person, a trip, a
place pin or an activity card only ever leads to photographs this viewer may
open, and a shelf whose metadata is absent (no faces named, no GPS, nothing
older than three years) is simply empty, which Home takes as "leave it out".

A guest is never told who is in a photograph or where it was taken (see
``_public`` and the faces routes), so a guest's answer has no people, no
places, no trip names and no family activity: only the older photographs.

``GET /api/asset/<id>/edits`` says what an edited copy was made from (or the
copies made of an original), for the viewer's Before and after. Every edited
copy is recorded in ``edit_sources`` when it is saved; a copy saved before
5.8 is found once by its caption and folder and recorded then. The original
is never written to, so an accepted edit is undone by putting the copy in the
bin, which itself can be undone.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import date
from typing import Any

from flask import abort, jsonify

from ..media import media
from ..server import visibility
from ..server.auth import VIS_HIDDEN, current_user, require_family
from ..storage import db, edits
from .api import _asset_file, _conn, _gate, _recipe, _swatch, _viewing_copy, bp

#: How many of each shelf Home is sent.
SHELF = 12

#: Photographs at least this many years old are "from years ago".
OLDER_YEARS = 3

#: How far back "lately" reaches for family activity, in days.
ACTIVITY_DAYS = 30

#: Columns read for an older-photograph candidate: what scoring needs, and
#: what the card shows.
_OLDER_COLUMNS = ("id", "kind", "date_key", "captured_at", "city", "country", "sharpness",
                  "brightness", "quality", "dup_group", "thumb", "indexed_at", "rotation")


def _older(conn: sqlite3.Connection, gate: visibility.Viewer, today: date,
           guest: bool) -> list[dict[str, Any]]:
    """Photographs from years ago worth seeing again: the best of a day's
    shuffle, one from each year first, never this day (On this day has it),
    never a screenshot, a document, a blurred or a badly exposed frame."""
    try:
        cutoff = today.replace(year=today.year - OLDER_YEARS)
    except ValueError:                                     # 29 February
        cutoff = today.replace(year=today.year - OLDER_YEARS, day=28)
    gate_sql, gate_params = gate.sql("a")

    def compute() -> list[dict[str, Any]]:
        rows, _ = db.query_assets(
            conn, gate=gate, kinds=["picture"], no_screens=True, date_to=cutoff.isoformat(),
            sort="random", seed=int(today.strftime("%Y%m%d")), limit=360,
            columns=_OLDER_COLUMNS, with_total=False)
        md = f"{today.month:02d}-{today.day:02d}"
        rows = [r for r in rows if r.get("thumb") and str(r.get("date_key") or "")[5:10] != md
                and str(r.get("date_key") or "")[:4].isdigit()]
        faces = _face_counts(conn, [int(r["id"]) for r in rows])
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            probe = dict(row, year=str(row["date_key"])[:4], face_count=faces.get(int(row["id"]), 0))
            score = db._pick_score(probe)                  # noqa: SLF001
            if score is not None:
                scored.append((score, row))
        scored.sort(key=lambda pair: -pair[0])
        picked: list[dict[str, Any]] = []
        years: dict[str, int] = {}
        bursts: set[str] = set()
        # One from each year, then a second from each, and so on: a library
        # that is mostly one wedding should not be all wedding.
        for allowed in (1, 2, 3):
            for _, row in scored:
                if len(picked) >= SHELF:
                    break
                year = str(row["date_key"])[:4]
                burst = row.get("dup_group") or ""
                if row in picked or years.get(year, 0) >= allowed or (burst and burst in bursts):
                    continue
                picked.append(row)
                years[year] = years.get(year, 0) + 1
                if burst:
                    bursts.add(burst)
        picked.sort(key=lambda row: str(row["date_key"]), reverse=True)
        recipe = _recipe()
        return [{"id": int(row["id"]), "v": media.thumb_version(row, recipe),
                 "date": str(row["date_key"])[:10],
                 "years_ago": today.year - int(str(row["date_key"])[:4]),
                 "place": "" if guest else (row.get("city") or row.get("country") or "")}
                for row in picked]

    # The same shuffle all day, worked out once a day for each viewer's limits
    # until the library changes.
    return db.cached_aggregate(conn, ("discover-older", gate_sql, tuple(gate_params),
                                      today.isoformat(), guest), compute, max_age=6 * 3600)


def _face_counts(conn: sqlite3.Connection, ids: list[int]) -> dict[int, int]:
    found: dict[int, int] = {}
    for start in range(0, len(ids), 500):
        piece = ids[start:start + 500]
        try:
            for row in conn.execute(
                    "SELECT asset_id, COUNT(*) FROM faces WHERE asset_id IN "
                    f"({','.join('?' * len(piece))}) GROUP BY asset_id", piece):
                found[int(row[0])] = int(row[1])
        except sqlite3.OperationalError:
            return {}
    return found


def _people(conn: sqlite3.Connection, gate: visibility.Viewer) -> list[dict[str, Any]]:
    people = db.list_people(conn, gate=gate)
    return [{"id": int(p["id"]), "name": p["name"], "face": p.get("cover_face_id"),
             "count": int(p.get("photo_count") or 0)}
            for p in people if (p.get("name") or "").strip()][:SHELF]


def _trips(conn: sqlite3.Connection, gate: visibility.Viewer, guest: bool) -> list[dict[str, Any]]:
    """Occasions that look like going somewhere: a place, or more than a day.
    An afternoon at home is a run of photographs, not a trip."""
    found = db.list_occasions(conn, gate=gate, limit=80, with_place=not guest)
    trips = [o for o in found if o.get("cover_id") and int(o.get("count") or 0) >= 3
             and (o.get("place") or int(o.get("days") or 1) > 1)]
    return [{"id": int(o["id"]), "place": o.get("place") or "", "title": o.get("title") or "",
             "started_at": o.get("started_at"), "ended_at": o.get("ended_at"),
             "days": int(o.get("days") or 1), "count": int(o["count"]),
             "cover": int(o["cover_id"])} for o in trips[:SHELF]]


def _places(conn: sqlite3.Connection, gate: visibility.Viewer) -> list[dict[str, Any]]:
    from ..storage import geo                              # noqa: PLC0415

    found = geo.places(conn, None, gate=gate).get("places") or []
    return [{"city": p["city"], "country": p["country"], "count": p["count"],
             "cover": p["cover"], "bounds": p["bounds"]}
            for p in found if p.get("city") or p.get("country")][:SHELF]


def _activity(conn: sqlite3.Connection, gate: visibility.Viewer, user: Any,
              now: float) -> list[dict[str, Any]]:
    """What the family has been doing lately that this viewer may see: new
    albums with something in them they can open, and stories told about
    photographs they can open. Nothing else is said about either."""
    since = now - ACTIVITY_DAYS * 86400
    names = {int(r[0]): r[1] for r in conn.execute("SELECT id, display_name FROM users")}
    cards: list[dict[str, Any]] = []
    for album in db.list_albums(conn, gate=gate, viewer_id=user.id, is_admin=user.is_admin):
        if float(album.get("created_at") or 0) < since or not int(album.get("n") or 0):
            continue
        cards.append({"kind": "album", "id": int(album["id"]), "name": album["name"],
                      "count": int(album["n"]), "cover": album.get("cover_id"),
                      "by": names.get(int(album.get("created_by") or 0), ""),
                      "at": float(album["created_at"])})
    gate_sql, gate_params = gate.sql("a")
    try:
        told = conn.execute(
            "SELECT s.id, s.asset_id, s.speaker, s.created_by, s.created_at "
            "FROM stories s JOIN assets a ON a.id = s.asset_id "
            f"WHERE s.created_at >= ? AND a.trashed = 0 AND a.nsfw = 0 AND {gate_sql} "
            "ORDER BY s.created_at DESC LIMIT ?", (since, *gate_params, SHELF)).fetchall()
    except sqlite3.OperationalError:
        told = []
    seen: set[int] = set()
    for story in told:
        if int(story["asset_id"]) in seen:
            continue
        seen.add(int(story["asset_id"]))
        cards.append({"kind": "story", "id": int(story["asset_id"]),
                      "by": story["speaker"] or names.get(int(story["created_by"] or 0), ""),
                      "cover": int(story["asset_id"]), "at": float(story["created_at"])})
    cards.sort(key=lambda card: -card["at"])
    return cards[:SHELF]


@bp.get("/api/discover")
def discover():
    """Home's discovery shelves for whoever is asking; see the module's notes."""
    user = current_user()
    gate = visibility.current()
    conn = _conn()
    guest = bool(user.is_guest)
    today = date.today()
    out: dict[str, Any] = {"people": [], "trips": [], "places": [], "older": [], "activity": []}
    out["older"] = _older(conn, gate, today, guest)
    if not guest:
        out["trips"] = _trips(conn, gate, guest)
        out["people"] = _people(conn, gate)
        out["places"] = _places(conn, gate)
        out["activity"] = _activity(conn, gate, user, time.time())
    return jsonify(out)


#: How many photographs Home's date-diverse sample holds (plan NIN-009).
SPREAD = 24

#: Columns read for a sample photograph: what the cover needs and nothing more.
_SPREAD_COLUMNS = ("id", "width", "height", "kind", "thumb", "visibility", "date_key",
                   "indexed_at", "rotation", "color")


def _spread(conn: sqlite3.Connection, gate: visibility.Viewer, today: date,
            size: int = SPREAD) -> list[dict[str, Any]]:
    """A small sample of this viewer's photographs drawn across the whole
    timeline: months evenly spaced from the first to the last, one photograph
    from each. Home's first page is the newest 120 items, and in a library
    with thousands of recent imports every one of those can be from the same
    afternoon; this gives the covers other years for company.

    Only what the gallery would show this viewer: the gate, no bin, nothing
    explicit, no screenshots or documents, nothing hidden, only photographs
    with a thumbnail. A video-only or empty view gets an empty list."""
    gate_sql, gate_params = gate.sql("a")

    def compute() -> list[dict[str, Any]]:
        try:
            months = [str(row[0]) for row in conn.execute(
                "SELECT DISTINCT substr(a.date_key, 1, 7) AS m FROM assets a "
                "WHERE a.trashed = 0 AND a.nsfw = 0 AND a.kind = 'picture' "
                f"AND a.thumb IS NOT NULL AND a.visibility != ? AND {gate_sql} "
                "AND a.date_key GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]*' ORDER BY m",
                (VIS_HIDDEN, *gate_params))]
        except sqlite3.OperationalError:
            return []
        if not months:
            return []
        if len(months) > size:
            step = (len(months) - 1) / (size - 1) if size > 1 else 0
            months = sorted({months[round(i * step)] for i in range(size)})
        recipe = _recipe()
        seed = int(today.strftime("%Y%m%d"))
        picked: list[dict[str, Any]] = []
        for month in months:
            rows, _ = db.query_assets(
                conn, gate=gate, kinds=["picture"], no_screens=True,
                date_from=month + "-00", date_to=month + "-99", sort="random", seed=seed,
                limit=4, columns=_SPREAD_COLUMNS, with_total=False)
            for row in rows:
                if not row.get("thumb") or row.get("visibility") == VIS_HIDDEN:
                    continue
                width, height = row.get("width") or 0, row.get("height") or 0
                aspect = round(width / height * 100) if width and height else 100
                picked.append({"id": int(row["id"]), "aspect": max(30, min(400, aspect)),
                               "v": media.thumb_version(row, recipe),
                               "swatch": _swatch(row.get("color")) if row.get("color") else "",
                               "day": str(row.get("date_key") or "")[:10]})
                break
        picked.sort(key=lambda shot: shot["day"], reverse=True)
        return picked

    return db.cached_aggregate(conn, ("discover-spread", gate_sql, tuple(gate_params),
                                      today.isoformat(), size), compute, max_age=6 * 3600)


@bp.get("/api/discover/spread")
def discover_spread():
    """Home's date-diverse sample for whoever is asking; see :func:`_spread`."""
    return jsonify({"items": _spread(_conn(), visibility.current(), date.today())})


def _may_see(conn: sqlite3.Connection, asset_id: int | None) -> bool:
    if not asset_id:
        return False
    row = db.get_asset(conn, int(asset_id), current_user().id)
    if not row or row.get("trashed"):
        return False
    try:
        _gate(row)
    except Exception:                                      # noqa: BLE001 - a 404 or 403
        return False
    return True


@bp.get("/api/asset/<int:asset_id>/edits")
@require_family
def asset_edits(asset_id: int):
    """The original an edited copy was made from, and the edited copies made
    of an original, each only where this viewer may open it."""
    conn = _conn()
    row = _gate(db.get_asset(conn, asset_id, current_user().id))
    if row.get("kind") != "picture":
        return jsonify({"source": None, "copies": [], "before": None})
    source = edits.source_of(conn, row)
    source = source if _may_see(conn, source) else None
    copies = [c for c in edits.copies_of(conn, asset_id) if _may_see(conn, c)]
    return jsonify({"source": source, "copies": copies,
                    "before": f"/api/asset/{source}/upright" if source else None})


@bp.get("/api/asset/<int:asset_id>/upright")
@require_family
def asset_upright(asset_id: int):
    """A photograph as the browser sees it, turned upright and with no
    metadata: the original's half of Before and after (an edited copy is
    upright already)."""
    row = _gate(db.get_asset(_conn(), asset_id, current_user().id))
    if row.get("kind") != "picture" or row.get("trashed"):
        abort(404)
    return _viewing_copy(row, _asset_file(row), max_age=3600, turned=True)
