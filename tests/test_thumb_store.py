"""Thumbnails in bulk for the Mac app's own store (api/api_thumb_store.py).

What is checked: the index lists, newest first and page by page, only what
the caller may see, with the same version token the gallery puts in a
thumbnail's address; a pack answers in the order asked with the very bytes
``/api/thumb/<id>`` serves, and nothing for an item the caller may not see.
"""
from __future__ import annotations

import struct

from ninaivu.storage import db


def _unpack(ids, body):
    out, at = {}, 0
    for asked in ids:
        got, length = struct.unpack_from(">II", body, at)
        assert got == asked
        out[asked] = bytes(body[at + 8:at + 8 + length])
        at += 8 + length
    assert at == len(body)
    return out


def _ids(conn):
    return [r[0] for r in conn.execute(
        "SELECT id FROM assets WHERE thumb IS NOT NULL AND thumb != '' "
        "AND trashed = 0 ORDER BY id DESC")]


def _hide_two(conn):
    ids = sorted(_ids(conn))
    hidden, explicit = ids[0], ids[1]
    with db._write_lock:
        conn.execute("UPDATE assets SET visibility=2 WHERE id=?", (hidden,))
        conn.execute("UPDATE assets SET nsfw=1 WHERE id=?", (explicit,))
        conn.commit()
    return hidden, explicit


def test_the_index_lists_what_the_caller_may_see_newest_first(people, as_admin, as_family):
    conn = people["conn"]
    hidden, explicit = _hide_two(conn)
    every = _ids(conn)

    admin = as_admin.get("/api/thumbs/index").get_json()
    assert [i for i, _ in admin["items"]] == every, "admins see everything"
    assert admin["next"] is None
    assert admin["sizes"] == sorted(admin["sizes"]) and admin["format"]

    family = as_family.get("/api/thumbs/index").get_json()
    listed = {i for i, _ in family["items"]}
    assert hidden not in listed and explicit not in listed
    assert listed == set(every) - {hidden, explicit}


def test_the_version_is_the_one_in_the_gallery_s_address(people, as_admin):
    first = _ids(people["conn"])[0]
    items = dict(as_admin.get("/api/thumbs/index").get_json()["items"])
    detail = as_admin.get(f"/api/asset/{first}").get_json()
    assert items[first] == detail["thumb_v"]


def test_the_index_goes_page_by_page(people, as_admin):
    every = _ids(people["conn"])
    seen, before = [], 0
    for _ in range(len(every) + 2):
        page = as_admin.get(f"/api/thumbs/index?limit=1&before={before}").get_json()
        seen += [i for i, _ in page["items"]]
        if page["next"] is None:
            break
        before = page["next"]
    assert seen == every


def test_a_pack_carries_the_thumbnails_in_the_order_asked(people, as_admin, as_family):
    conn = people["conn"]
    hidden, explicit = _hide_two(conn)
    plain = [i for i in _ids(conn) if i not in (hidden, explicit)][0]
    asked = [plain, hidden, explicit, 999999]
    query = "/api/thumbs/pack?s=256&ids=" + ",".join(map(str, asked))

    admin = as_admin.get(query)
    assert admin.status_code == 200
    assert "no-store" in admin.headers["Cache-Control"]
    got = _unpack(asked, admin.data)
    assert got[plain] == as_admin.get(f"/api/thumb/{plain}?s=256").data
    assert got[hidden] and got[explicit]
    assert got[999999] == b""

    family = _unpack(asked, as_family.get(query).data)
    assert family[plain] and family[hidden] == b"" and family[explicit] == b""


def test_an_empty_pack_is_empty(as_admin):
    assert as_admin.get("/api/thumbs/pack?ids=").data == b""
