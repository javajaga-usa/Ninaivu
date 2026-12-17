"""The living photo frame (features/frame/media.py, static/js/frame.js).

Two routes, both off until ``photo_frame`` is switched on, when they answer
404 as if they did not exist. The batch is whatever the viewer may see, for
whoever the frame is signed in as, guests included: a frame in the hall shows
what that profile would see in the gallery, and nothing else.
"""

from __future__ import annotations

from flask import abort, jsonify, request

from ...server.auth import current_user
from ...server import visibility
from ...storage import db
from ...api.api import (_asset_file, _cfg, _conn, _gate, _ids_from_csv, _int_arg,
                    _viewing_copy, bp)
from . import media as frame


def _switched_on() -> None:
    if not _cfg().photo_frame:
        abort(404)


@bp.get("/api/frame/next")
def frame_next():
    """The next photographs to show: ``n`` of them (12), shuffled with
    ``seed``, avoiding the ids in ``shown`` (the frame's recent history)."""
    _switched_on()
    shown = _ids_from_csv(request.args.get("shown", ""), 400)
    gate = visibility.current()
    found = frame.batch(_conn(), gate.roots, gate.limits(), count=_int_arg("n", frame.BATCH),
                        seed=_int_arg("seed", 0), shown=shown, within=_within())
    user = current_user()
    if user.is_guest:
        # A guest, or a visitor with open browsing on, is never told who is in
        # a photograph or where it was taken anywhere else (the faces routes
        # need family, the gallery leaves the town out), so not here either
        # (audit C-09). The focus comes from the faces, so it goes too.
        for item in found["items"]:
            item.update(people=[], more_people=0, place="", focus=None)
    found["signed_in"] = bool(user.id)
    return jsonify(found)


def _within() -> dict:
    """The TV slideshow of one album, trip, person or place (5.8): the frame
    asked for ``album``, ``occasion``, ``person`` or ``place``. Each is
    refused as not there (404) where the gallery would not open it for this
    viewer: an album with nothing they may see, and for a guest a person or
    a place, which a guest is never told."""
    within: dict = {}
    user = current_user()
    if album := _int_arg("album", 0):
        from ...api.api import _visible_ids                      # noqa: PLC0415
        found = db.get_album(_conn(), album)
        if not found or not visibility.current().in_dates(found) \
                or not _visible_ids(found.get("item_ids", [])):
            abort(404)
        within["album"] = album
    if occasion := _int_arg("occasion", 0):
        within["occasion"] = occasion
    if person := _int_arg("person", 0):
        if user.is_guest:
            abort(404)
        within["person"] = person
    if place := (request.args.get("place") or "").strip()[:200]:
        if user.is_guest:
            abort(404)
        within["place"] = place
    return within


@bp.get("/api/frame/picture/<int:asset_id>")
def frame_picture(asset_id: int):
    """One photograph at the size a screen needs, upright and with no
    metadata in it: the viewing copy the share page shows (at most 2560 px)."""
    _switched_on()
    row = _gate(db.get_asset(_conn(), asset_id))
    if (row.get("kind") or "") != "picture":
        abort(404)
    response = _viewing_copy(row, _asset_file(row), max_age=86400, turned=True)
    response.headers["Vary"] = "Cookie"
    return response
