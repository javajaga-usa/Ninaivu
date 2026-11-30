"""Thumbnails in bulk, for an app that keeps its own copy of them.

The Mac app (installers/macos/viewer) keeps every small picture the viewer
may see on its own disk, so the gallery's tiles come from there instead of
across the network one round trip at a time. It fills that store quietly
with two reads:

``GET /api/thumbs/index?before=<id>&limit=<n>``
    The items this caller may see that have a thumbnail, newest id first, as
    ``{"items": [[id, thumb_v], ...], "next": <id or null>, "sizes": [...],
    "format": "webp"}``. ``thumb_v`` is the same token the gallery puts in a
    thumbnail's address, so a stored copy is found by the very URL the page
    asks for, and a rewritten thumbnail is simply a new one.

``GET /api/thumbs/pack?s=<size>&ids=1,2,3``
    Up to :data:`MOST_PACKED` thumbnails in one answer: for each id in the
    order asked, four bytes of id, four bytes of length (big-endian) and that
    many bytes of picture, or a length of zero for an item with none or one
    the caller may not see. One request instead of a few hundred is what
    makes the fill quick over Tailscale.

Both decide what may be given out exactly as ``/api/thumb/<id>`` does, row by
row, with the visibility gate; nothing in the trash is listed.
"""

from __future__ import annotations

import struct

from flask import current_app, jsonify, request

from ..media import media
from ..server import visibility
from ..storage import db
from .api import _cfg, _conn, _ids_from_csv, _int_arg, _recipe, bp

#: The most items one index page lists.
MOST_LISTED = 5000
#: The most thumbnails one pack carries: a few megabytes at 640 px.
MOST_PACKED = 200


@bp.get("/api/thumbs/index")
def thumb_store_index():
    cfg = _cfg()
    limit = max(1, min(MOST_LISTED, _int_arg("limit", 2000)))
    before = _int_arg("before", 0)
    viewer = visibility.current()
    recipe = _recipe()
    columns = ", ".join(db.BRIEF_COLUMNS)
    where = "thumb IS NOT NULL AND thumb != '' AND trashed = 0"
    params: list[int] = []
    if before > 0:
        where += " AND id < ?"
        params.append(before)
    rows = [dict(r) for r in _conn().execute(
        f"SELECT {columns} FROM assets WHERE {where} ORDER BY id DESC LIMIT ?",
        (*params, limit))]
    items = [[int(r["id"]), media.thumb_version(r, recipe)]
             for r in rows if viewer.may_see(r)]
    # The cursor follows the rows read, not the rows kept: a page the gate
    # thinned out still moves on, and a short page means the end.
    following = int(rows[-1]["id"]) if len(rows) == limit else None
    response = jsonify({
        "items": items, "next": following,
        "sizes": sorted(int(s) for s in cfg.thumb_sizes),
        "format": str(cfg.thumb_format).lower(),
    })
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/api/thumbs/pack")
def thumb_store_pack():
    cfg = _cfg()
    ids = _ids_from_csv(request.args.get("ids"), MOST_PACKED)
    size = _int_arg("s", cfg.thumb_sizes[0])
    size = min(cfg.thumb_sizes, key=lambda s: abs(s - size))
    viewer = visibility.current()
    found: dict[int, bytes] = {}
    if ids:
        marks = ",".join("?" * len(ids))
        rows = _conn().execute(
            f"SELECT {', '.join(db.BRIEF_COLUMNS)} FROM assets WHERE id IN ({marks})", ids)
        for row in map(dict, rows):
            if not row.get("thumb") or not viewer.may_see(row):
                continue
            path = cfg.thumbs_dir / media.thumb_file(row["thumb"], size, cfg.thumb_format)
            try:
                found[int(row["id"])] = path.read_bytes()
            except OSError:
                continue              # not made yet: the app asks again later
    body = b"".join(
        struct.pack(">II", i, len(found.get(i, b""))) + found.get(i, b"")
        for i in ids)
    response = current_app.response_class(body, mimetype="application/octet-stream")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Thumb-Size"] = str(size)
    return response
