"""Discovery on Home (5.8): people, trips, places, older photographs, family
activity, a TV slideshow of one of them, and an edited copy beside its
original.

The plan's exit criterion is that suggestions respect visibility: every shelf
is narrowed by the viewer's own gate, so a hidden photograph never becomes a
person's count, a trip, a place, an older photograph or an activity card for
a family member, and a guest is told nothing of who or where.
"""

from __future__ import annotations

import time
from datetime import date

import pytest

from ninaivu.storage import edits


@pytest.fixture()
def dressed(app, people):
    """The fixture library dated years ago, with a named person in two
    photographs, a trip, a town, an album and a story told this week; and a
    hidden photograph in every one of them."""
    conn = people["conn"]
    ids = [int(r[0]) for r in conn.execute(
        "SELECT id FROM assets WHERE kind='picture' AND trashed=0 ORDER BY id")]
    assert len(ids) >= 4
    shown, hidden = ids[:3], ids[3]
    year = date.today().year - 6
    conn.execute("UPDATE assets SET sharpness=200, brightness=0.5, visibility=1, quality='[]', "
                 "occasion_id=NULL, city=NULL, country=NULL, gps_lat=NULL, gps_lon=NULL")
    conn.execute("DELETE FROM occasions")
    for n, asset_id in enumerate(ids):
        conn.execute("UPDATE assets SET date_key=?, captured_at=? WHERE id=?",
                     (f"{year - n}-03-0{1 + n % 8}", time.time() - (6 + n) * 365 * 86400,
                      asset_id))
    conn.execute("UPDATE assets SET visibility=2 WHERE id=?", (hidden,))
    # Somebody named, in two photographs the family sees and one it does not;
    # and somebody named only in the hidden one.
    now = time.time()
    conn.execute("INSERT INTO people_clusters(id, name, created_at) VALUES (1, 'Paati', ?)", (now,))
    conn.execute("INSERT INTO people_clusters(id, name, created_at) VALUES (2, 'Secret', ?)", (now,))
    for asset_id, person in ((shown[0], 1), (shown[1], 1), (hidden, 1), (hidden, 2)):
        conn.execute("INSERT INTO faces(asset_id, person_id, source, bbox, embedding) "
                     "VALUES (?, ?, 'confirmed', '[0,0,10,10]', x'00')", (asset_id, person))
    # A trip to Ooty (the visible ones) and one only the hidden photograph is in.
    conn.execute("INSERT INTO occasions(id, root, key, title, place, started_at, ended_at, days, "
                 "count) VALUES (1, (SELECT root FROM assets LIMIT 1), 'ooty', 'Ooty, March', "
                 "'Ooty', ?, ?, 3, 3)", (now - 86400 * 3, now))
    conn.execute("INSERT INTO occasions(id, root, key, title, place, started_at, ended_at, days, "
                 "count) VALUES (2, (SELECT root FROM assets LIMIT 1), 'away', 'Hideaway', "
                 "'Hideaway', ?, ?, 2, 1)", (now - 86400 * 9, now))
    conn.execute(f"UPDATE assets SET occasion_id=1, city='Ooty', country='India', gps_lat=11.4, "
                 f"gps_lon=76.7 WHERE id IN ({','.join('?' * 3)})", shown)
    conn.execute("UPDATE assets SET occasion_id=2, city='Hideaway', country='Nowhere', "
                 "gps_lat=1.0, gps_lon=1.0 WHERE id=?", (hidden,))
    # An album made this week, and one holding only the hidden photograph.
    admin = people["admin"].id
    conn.execute("INSERT INTO albums(id, name, created_at, created_by) VALUES (1, 'Pongal', ?, ?)",
                 (now, admin))
    conn.execute("INSERT INTO albums(id, name, created_at, created_by) VALUES (2, 'Private', ?, ?)",
                 (now, admin))
    conn.execute("INSERT INTO album_items(album_id, asset_id, added_at) VALUES (1, ?, ?)",
                 (shown[0], now))
    conn.execute("INSERT INTO album_items(album_id, asset_id, added_at) VALUES (2, ?, ?)",
                 (hidden, now))
    # A story told about a visible photograph and one about the hidden one.
    for asset_id, who in ((shown[1], "Amma"), (hidden, "Appa")):
        conn.execute("INSERT INTO stories(asset_id, file, mime, speaker, created_at) "
                     "VALUES (?, 'x.webm', 'audio/webm', ?, ?)", (asset_id, who, now))
    conn.commit()
    return {"conn": conn, "shown": shown, "hidden": hidden, "all": ids}


def test_every_shelf_is_what_the_family_member_may_open(as_family, dressed):
    found = as_family.get("/api/discover").get_json()
    shown, hidden = set(dressed["shown"]), dressed["hidden"]
    people = {p["name"]: p for p in found["people"]}
    assert set(people) == {"Paati"}, "somebody only in a hidden photograph is not named"
    assert people["Paati"]["count"] == 2
    assert [t["place"] for t in found["trips"]] == ["Ooty"]
    assert {t["cover"] for t in found["trips"]} <= shown
    assert [p["city"] for p in found["places"]] == ["Ooty"]
    assert all(p["cover"] in shown for p in found["places"])
    older = [o["id"] for o in found["older"]]
    assert older and hidden not in older and set(older) <= set(dressed["all"]) - {hidden}
    assert all(o["years_ago"] >= 3 for o in found["older"])
    cards = found["activity"]
    assert {(c["kind"], c.get("name") or c.get("by")) for c in cards} == {
        ("album", "Pongal"), ("story", "Amma")}
    assert all(c["cover"] != hidden for c in cards)


def test_an_admin_sees_everything(as_admin, dressed):
    found = as_admin.get("/api/discover").get_json()
    assert {p["name"] for p in found["people"]} == {"Paati", "Secret"}
    assert {t["place"] for t in found["trips"]} == {"Ooty"}, \
        "a one-photograph occasion is not a trip"
    assert {p["city"] for p in found["places"]} == {"Ooty", "Hideaway"}
    assert {c.get("name") or c.get("by") for c in found["activity"]} >= {"Pongal", "Private",
                                                                         "Amma", "Appa"}


def test_a_guest_is_not_told_who_or_where(as_guest, dressed):
    found = as_guest.get("/api/discover").get_json()
    assert found["people"] == found["places"] == found["trips"] == found["activity"] == []
    assert all(o["place"] == "" for o in found["older"])
    assert dressed["hidden"] not in [o["id"] for o in found["older"]]


def test_a_shelf_with_no_metadata_is_empty(as_family, people):
    found = as_family.get("/api/discover").get_json()
    # The fixture library is dated today and has no faces, places or trips.
    assert found["people"] == found["places"] == found["trips"] == []


# --- the TV slideshow of one album, trip, person or place --------------------

@pytest.fixture()
def frame_on(app, dressed):
    app.config["MV_CONFIG"].photo_frame = True
    return dressed


def _batch(client, query):
    response = client.get("/api/frame/next?n=12&" + query)
    return response.status_code, [i["id"] for i in (response.get_json() or {}).get("items", [])]


def test_a_slideshow_of_one_thing_shows_only_that(as_family, frame_on):
    shown, hidden = frame_on["shown"], frame_on["hidden"]
    status, ids = _batch(as_family, "album=1")
    assert status == 200 and set(ids) == {shown[0]}
    status, ids = _batch(as_family, "person=1")
    # One frame of a burst is shown, so the two may be one.
    assert status == 200 and ids and set(ids) <= {shown[0], shown[1]}
    status, ids = _batch(as_family, "occasion=1")
    assert status == 200 and set(ids) <= set(shown) and ids
    status, ids = _batch(as_family, "place=Ooty")
    assert status == 200 and set(ids) <= set(shown) and ids
    assert hidden not in ids


def test_a_slideshow_never_opens_what_the_gallery_would_not(as_family, as_guest, frame_on):
    assert _batch(as_family, "album=2")[0] == 404, "an album of only hidden photographs"
    assert _batch(as_family, "album=99")[0] == 404
    status, ids = _batch(as_family, "occasion=2")
    assert status == 200 and ids == []
    assert _batch(as_guest, "person=1")[0] == 404
    assert _batch(as_guest, "place=Ooty")[0] == 404


# --- editing comparisons ---------------------------------------------------------

def test_an_edited_copy_knows_its_original_and_the_original_its_copies(as_family, dressed):
    conn = dressed["conn"]
    original, copy = dressed["shown"][0], dressed["shown"][2]
    edits.record(conn, copy, original)
    conn.commit()
    found = as_family.get(f"/api/asset/{copy}/edits").get_json()
    assert found["source"] == original
    assert found["before"] == f"/api/asset/{original}/upright"
    assert as_family.get(f"/api/asset/{original}/edits").get_json()["copies"] == [copy]
    response = as_family.get(f"/api/asset/{original}/upright")
    assert response.status_code == 200 and response.mimetype.startswith("image/")


def test_an_original_the_viewer_may_not_see_is_not_offered(as_family, dressed):
    conn = dressed["conn"]
    copy = dressed["shown"][2]
    edits.record(conn, copy, dressed["hidden"])
    conn.commit()
    found = as_family.get(f"/api/asset/{copy}/edits").get_json()
    assert found["source"] is None and found["before"] is None
    assert as_family.get(f"/api/asset/{dressed["hidden"]}/upright").status_code in (403, 404)


def test_a_copy_saved_before_5_8_is_found_by_its_caption(as_family, dressed):
    conn = dressed["conn"]
    original, copy = dressed["shown"][0], dressed["shown"][2]
    name = conn.execute("SELECT filename, folder FROM assets WHERE id=?", (original,)).fetchone()
    conn.execute("UPDATE assets SET caption=?, filename=?, folder=? WHERE id=?",
                 (f"Edited copy of {name[0]}", "x-edited-0a1b.jpg", name[1], copy))
    conn.commit()
    assert as_family.get(f"/api/asset/{copy}/edits").get_json()["source"] == original
    assert conn.execute("SELECT source_id FROM edit_sources WHERE asset_id=?",
                        (copy,)).fetchone()[0] == original


def test_saving_an_edit_records_its_original(as_admin, dressed):
    import io

    from PIL import Image

    original = dressed["shown"][0]
    picture = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 120, 40)).save(picture, "JPEG")
    response = as_admin.post(f"/api/asset/{original}/edited-copy", data=picture.getvalue(),
                             content_type="image/jpeg")
    assert response.status_code == 201, response.get_json()
    copy = response.get_json()["id"]
    assert as_admin.get(f"/api/asset/{copy}/edits").get_json()["source"] == original


# --- Home's date-diverse sample (plan NIN-009) --------------------------------

def _spread(client):
    response = client.get("/api/discover/spread")
    assert response.status_code == 200
    return response.get_json()["items"]


def test_the_sample_reaches_across_years_past_a_large_recent_import(app, as_family, people):
    """Thousands of photographs from one afternoon do not crowd the older
    years out: the newest page is all that afternoon, the sample is not."""
    conn = people["conn"]
    root, folder = conn.execute("SELECT root, folder FROM assets LIMIT 1").fetchone()
    old = [int(r[0]) for r in conn.execute(
        "SELECT id FROM assets WHERE kind='picture' AND trashed=0 ORDER BY id")]
    for n, asset_id in enumerate(old):
        conn.execute("UPDATE assets SET date_key=?, captured_at=?, visibility=1, thumb='t' "
                     "WHERE id=?", (f"{2001 + n}-06-15", 1e9 + n * 3e7, asset_id))
    today = date.today().isoformat()
    now = time.time()
    conn.executemany(
        "INSERT INTO assets(root, rel_path, folder, filename, ext, kind, size, mtime, captured_at, "
        "date_key, width, height, thumb, visibility, indexed_at, added_at) "
        "VALUES (?, ?, ?, ?, '.jpg', 'picture', 10, ?, ?, ?, 4000, 3000, 't', 1, ?, ?)",
        [(root, f"recent/{i}.jpg", folder, f"{i}.jpg", now, now - i, today, now, now)
         for i in range(3000)])
    conn.commit()
    newest = as_family.get("/api/segments?limit=60").get_json()
    assert {s["key"] for s in newest["segments"]} == {today}
    items = _spread(as_family)
    years = {item["day"][:4] for item in items}
    assert len(items) <= 24
    assert years >= {str(2001 + n) for n in range(len(old))}, years
    assert {"id", "aspect", "v", "swatch", "day"} <= set(items[0])
    assert [i["day"] for i in items] == sorted((i["day"] for i in items), reverse=True)


def test_the_sample_leaves_out_what_the_viewer_may_not_open(as_family, as_admin, as_guest, dressed):
    hidden = dressed["hidden"]
    assert hidden not in {i["id"] for i in _spread(as_family)}
    # Hidden is not a cover even for an admin, as on Home's first page.
    assert hidden not in {i["id"] for i in _spread(as_admin)}
    assert _spread(as_guest) == [], "nothing in the fixture is public"


def test_a_profile_with_only_videos_or_nothing_gets_an_empty_sample(as_family, people):
    conn = people["conn"]
    conn.execute("UPDATE assets SET visibility=2 WHERE kind='picture'")
    conn.commit()
    assert _spread(as_family) == []
