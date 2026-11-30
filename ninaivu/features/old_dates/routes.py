"""The console's Dates tab (``static/js/old-dates.js``): look for dates for
undated photographs, and accept, turn down or undo each one.

Console only, administrators only: it changes where photographs show in
everybody's timeline. On the family app these paths do not exist.

``GET  /api/old-dates``           what was found, a page at a time, and the look's progress
``POST /api/old-dates/look``      look again (in the background)
``POST /api/old-dates/stop``      stop a look
``POST /api/old-dates/accept``    ``{"ids": [...]}`` or ``{"min_confidence": 0.8}``
``POST /api/old-dates/decline``   ``{"ids": [...]}``
``POST /api/old-dates/undo``      ``{"ids": [...]}``, or ``{}`` for every accepted one
``POST /api/old-dates/again``     offer every turned-down date again
"""
from __future__ import annotations

import json

from flask import jsonify, request

from ...api._body import json_object
from ...api.api import _cfg, _conn, _engine, _id_list, _int_arg, _recipe, _roots, admin_only
from ...media import media as media_mod
from ...server import auth
from ...server.auth import current_user, require_admin
from ...storage import db
from . import media, storage

STATES = (storage.WAITING, storage.ACCEPTED, storage.DECLINED)


def _float(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return min(1.0, max(0.0, number)) if number == number else default


@admin_only.get("/api/old-dates")
@require_admin
def old_dates_list():
    conn = _conn()
    storage.create(conn)
    state = request.args.get("state") or storage.WAITING
    if state not in STATES:
        state = storage.WAITING
    limit = min(max(_int_arg("limit", 60), 1), 200)
    offset = max(_int_arg("offset", 0), 0)
    rows, total = storage.listing(conn, state, limit=limit, offset=offset,
                                  min_confidence=_float(request.args.get("min_confidence")),
                                  method=str(request.args.get("method") or "")[:20])
    recipe = _recipe()
    return jsonify({
        "progress": media.status(),
        "counts": storage.counts(conn),
        "state": state, "total": total, "offset": offset,
        "items": [{
            "id": r["asset_id"], "filename": r["filename"], "folder": r["folder"],
            "date": r["date_key"], "precision": r["precision"],
            "confidence": round(float(r["confidence"]), 2), "method": r["method"],
            "reasons": json.loads(r["reasons"] or "[]"),
            "was": r["was_date_key"] or "", "was_source": r["was_source"] or "",
            "now": r["now_date_key"] or "", "now_source": r["now_source"] or "",
            "thumb": f"/api/thumb/{r['asset_id']}?s=320",
            "thumb_v": media_mod.thumb_version(r, recipe),
        } for r in rows],
    })


@admin_only.post("/api/old-dates/look")
@require_admin
def old_dates_look():
    cfg = _cfg()
    roots = list(_roots())
    started = media.start(lambda: db.connect(cfg.db_path), roots,
                          archive_db=cfg.state_dir / "archive.db", engine=_engine())
    if not started:
        return jsonify({"error": "Ninaivu is already looking for dates."}), 409
    auth.audit(_conn(), current_user().id, "old_dates", "looked for dates")
    return jsonify({"started": True, "progress": media.status()}), 202


@admin_only.post("/api/old-dates/stop")
@require_admin
def old_dates_stop():
    media.stop()
    return jsonify({"progress": media.status()})


@admin_only.post("/api/old-dates/accept")
@require_admin
def old_dates_accept():
    data = json_object()
    conn = _conn()
    storage.create(conn)
    user = current_user()
    if data.get("ids") is not None:
        done = storage.accept(conn, _id_list(data, limit=None), user_id=user.id)
    else:
        floor = _float(data.get("min_confidence"), 1.0)
        if floor < 0.5:
            return jsonify({"error": "Accept them one by one below a confidence of 0.5."}), 400
        done = storage.accept(conn, None, min_confidence=floor, user_id=user.id)
    auth.audit(conn, user.id, "old_dates", f"accepted {done} estimated dates")
    return jsonify({"accepted": done, "counts": storage.counts(conn)})


@admin_only.post("/api/old-dates/decline")
@require_admin
def old_dates_decline():
    data = json_object()
    conn = _conn()
    storage.create(conn)
    done = storage.decline(conn, _id_list(data, limit=None), user_id=current_user().id)
    return jsonify({"declined": done, "counts": storage.counts(conn)})


@admin_only.post("/api/old-dates/undo")
@require_admin
def old_dates_undo():
    data = json_object()
    conn = _conn()
    storage.create(conn)
    ids = _id_list(data, limit=None) if data.get("ids") is not None else None
    done = storage.undo(conn, ids)
    auth.audit(conn, current_user().id, "old_dates", f"put back {done} dates")
    return jsonify({"undone": done, "counts": storage.counts(conn)})


@admin_only.post("/api/old-dates/again")
@require_admin
def old_dates_again():
    conn = _conn()
    storage.create(conn)
    return jsonify({"again": storage.again(conn), "counts": storage.counts(conn)})
