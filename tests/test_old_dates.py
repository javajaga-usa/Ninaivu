"""Dates for old photographs (features/old_dates): a date worked out for a
photograph whose only date is the day it was copied, offered to an
administrator, written to the index only on a yes, and put back on undo."""

from __future__ import annotations

import os
import struct
import time
from datetime import date, datetime
from pathlib import Path

import pytest
from PIL import Image

from conftest import FAMILY, login
from ninaivu.archive import dates
from ninaivu.features.old_dates import media, storage
from ninaivu.media import media as media_mod


def tiff_bytes(order="<", make="Canon", model="Canon EOS 77D", modify="2019:01:02 03:04:05",
               original="2018:07:15 10:11:12", mark=42):
    """A RAW's TIFF header: IFD0 (Make, Model, DateTime, Exif pointer) and an Exif IFD."""
    def text(value):
        return value.encode() + b"\0"
    first = [(0x010F, text(make)), (0x0110, text(model)), (0x0132, text(modify))]
    inner = [(0x9003, text(original))] if original else []
    ifd0_at = 8
    exif_at = ifd0_at + 2 + 12 * (len(first) + 1) + 4
    data_at = exif_at + 2 + 12 * len(inner) + 4
    blob = bytearray()

    def entries(tags):
        out = b""
        for tag, value in tags:
            out += struct.pack(order + "HHII", tag, 2, len(value), data_at + len(blob))
            blob.extend(value)
        return out

    ifd0 = (struct.pack(order + "H", len(first) + 1) + entries(first)
            + struct.pack(order + "HHII", 0x8769, 4, 1, exif_at) + b"\0\0\0\0")
    ifd1 = struct.pack(order + "H", len(inner)) + entries(inner) + b"\0\0\0\0"
    head = (b"II" if order == "<" else b"MM") + struct.pack(order + "HI", mark, ifd0_at)
    return head + ifd0 + ifd1 + bytes(blob)


# -- reading what Ninaivu missed ---------------------------------------------------------

@pytest.mark.parametrize("order", ["<", ">"])
@pytest.mark.parametrize("mark", [42, 0x4F52, 0x55])
def test_a_raw_says_when_it_was_taken_in_its_own_header(tmp_path, order, mark):
    path = tmp_path / "IMG_0982.CR2"
    path.write_bytes(tiff_bytes(order, mark=mark))
    found = media_mod.raw_exif(path)
    assert found["camera"] == "Canon EOS 77D"
    assert datetime.fromtimestamp(found["captured_at"]) == datetime(2018, 7, 15, 10, 11, 12)


def test_a_raw_with_only_the_files_time_falls_back_to_it_and_a_broken_one_says_nothing(tmp_path):
    path = tmp_path / "a.nef"
    path.write_bytes(tiff_bytes(original=""))
    assert datetime.fromtimestamp(media_mod.raw_exif(path)["captured_at"]).year == 2019
    path.write_bytes(b"II*\0\xff\xff\xff\x7f")
    assert media_mod.raw_exif(path) == {}
    path.write_bytes(b"not a raw at all")
    assert media_mod.raw_exif(path) == {}


def test_facebook_names_say_when_they_were_saved_and_a_counter_does_not():
    assert dates.filename_date("FB_IMG_1589090906747.jpg").date() == date(2020, 5, 10)
    assert dates.filename_date("FB_IMG_158909.jpg") is None
    assert dates.filename_date("IMG_1589090906747.jpg") is None


# -- the evidence, one kind at a time ---------------------------------------------------------

def test_years_in_names_but_not_the_librarys_own_folders_nor_a_counter():
    assert media.name_years("2024/03/01/scan.jpg", layout=True) == []
    assert media.name_years("2024/03/01/Wedding 1987.jpg", layout=True) == [
        ("year", 1987, "Wedding 1987.jpg")]
    assert media.name_years("2024/03/01/IMG_1987.jpg", layout=True) == []
    assert media.name_years("2024/03/01/1987.jpg", layout=True) == []
    assert media.name_years("/Volumes/Old/Amma 80s/Kerala 1984/p.jpg", layout=False) == [
        ("year", 1984, "Kerala 1984"), ("decade", 1980, "Amma 80s")]


def test_a_cameras_counter():
    assert media.counter_of("IMG_0982.JPG") == ("IMG", 982)
    assert media.counter_of("_MG_3813.CR2") == ("_MG", 3813)
    assert media.counter_of("DSC01234.jpg") == ("DSC", 1234)
    assert media.counter_of("IMG_2445_1.JPG") == ("IMG", 2445)
    assert media.counter_of("20190728071543.jpg") is None
    assert media.counter_of("Screenshot (417).png") is None


def item(n, name, key="2024-03-01", source="mtime", **kw):
    return media.Item(id=n, root="/lib", rel_path=f"x/{name}", filename=name, folder="x",
                      ext=os.path.splitext(name)[1].lower(), kind=kw.pop("kind", "picture"),
                      camera=kw.pop("camera", ""), date_key=key, date_source=source,
                      captured_at=None, dup_group=kw.pop("dup_group", None),
                      phash=kw.pop("phash", None), screen_score=kw.pop("screen_score", None))


def test_a_photograph_between_two_the_camera_numbered_takes_their_dates():
    known = [item(1, "IMG_0100.JPG", "2007-05-09", "exif"),
             item(2, "IMG_0110.JPG", "2007-05-11", "exif")]
    asked = [item(3, "IMG_0105.JPG")]
    media.counters(known, asked)
    found = asked[0].evidence[0]
    assert found.method == "counter" and found.precision == "day"
    assert found.day == date(2007, 5, 10)


def test_numbers_far_apart_in_time_say_nothing():
    known = [item(1, "IMG_0100.JPG", "2007-05-09", "exif"),
             item(2, "IMG_0110.JPG", "2019-05-11", "exif")]
    asked = [item(3, "IMG_0105.JPG")]
    media.counters(known, asked)
    assert asked[0].evidence == []


def test_the_same_number_as_a_dated_twin_is_that_day():
    known = [item(1, "IMG_0982.JPG", "2018-07-15", "exif")]
    asked = [item(2, "IMG_0982.CR2")]
    media.counters(known, asked)
    assert asked[0].evidence[0].day == date(2018, 7, 15)


def test_the_same_picture_dated_elsewhere():
    known = [item(1, "a.jpg", "2006-12-25", "exif", phash="f0f0f0f0f0f0f0f0"),
             item(2, "b.jpg", "2006-12-26", "exif", dup_group="g"),
             item(5, "e.jpg", "2001-01-01", "exif", phash="0000000000000000"),
             item(6, "f.jpg", "2001-01-01", "exif", dup_group="h"),
             item(7, "g.jpg", "2015-01-01", "exif", dup_group="h")]
    asked = [item(3, "c.jpg", phash="f0f0f0f0f0f0f0f0"), item(4, "d.jpg", dup_group="g"),
             item(8, "black.jpg", phash="0000000000000000"), item(9, "h.jpg", dup_group="h")]
    media.same_picture(known, asked)
    assert asked[0].evidence[0].day == date(2006, 12, 25)
    assert asked[1].evidence[0].day == date(2006, 12, 26)
    assert asked[0].evidence[0].confidence >= 0.9
    assert asked[2].evidence == [], "a flat picture matches every other flat picture"
    assert asked[3].evidence == [], "copies years apart are look-alikes"


def test_a_cameras_years():
    known = [item(n, f"p{n}.jpg", f"{2008 + n % 3}-06-01", "exif", camera="NIKON E990")
             for n in range(30)]
    spans = media.camera_years(known)
    assert spans["NIKON E990"] == (2008, 2009, 2010)
    asked = [item(100, "q.jpg", camera="NIKON E990"),
             item(101, "r.jpg", "2009-02-02", camera="NIKON E990")]
    media.cameras(spans, asked)
    assert asked[0].evidence[0].year == 2009
    assert asked[1].evidence == [], "a date inside the camera's years is left alone"


def test_screenshots_wallpapers_and_icons_are_not_asked_about():
    known, asked = media.split([
        item(1, "Screenshot (417).png"), item(2, "bass-wallpaper.jpg"), item(3, "x.ico"),
        item(4, "IMG_1.jpg", screen_score=0.9), item(5, "IMG_2.jpg"),
        item(6, "v.mp4", kind="video"), item(7, "s.jpg", "2010-01-01", "exif", camera="HP Scanjet 2400"),
        item(8, "d.jpg", "2010-01-01", "exif")])
    assert [i.id for i in asked] == [5, 7], "a scanner's date is the day it was scanned"
    assert [i.id for i in known] == [8]


# -- putting it together ---------------------------------------------------------------------

def evidence(year, confidence, precision="year", method="faces"):
    return media.Evidence(method, date(year, 1, 1), precision, confidence, "", {})


def test_the_strongest_wins_and_agreement_makes_it_surer():
    one = item(1, "a.jpg")
    one.evidence = [evidence(1995, 0.6), evidence(1995, 0.4, method="look")]
    found = media.decide(one, [], pile=0)
    assert found["date_key"] == "1995-01-01" and found["confidence"] == pytest.approx(0.64)
    assert found["was_date_key"] == "2024-03-01" and found["was_source"] == "mtime"


def test_nothing_before_somebody_in_it_was_born():
    one = item(1, "a.jpg")
    one.evidence = [evidence(1975, 0.6, method="look"), evidence(1992, 0.58)]
    found = media.decide(one, [("Amma", 1990)], pile=0)
    assert found["date_key"] == "1992-01-01"
    assert found["reasons"][-1]["method"] == "born"


def test_a_photograph_alone_on_its_day_needs_more_than_one_on_a_copy_day():
    one = item(1, "a.jpg")
    one.evidence = [evidence(2003, 0.4, method="look")]
    assert media.decide(one, [], pile=0) is None
    assert media.decide(one, [], pile=500)["date_key"] == "2003-01-01"


def test_what_agrees_with_the_date_it_has_is_not_offered():
    one = item(1, "a.jpg", key="2003-05-02")
    one.evidence = [evidence(2003, 0.9), evidence(2000, 0.5, precision="decade")]
    assert media.decide(one, [], pile=500) is None


def test_a_run_of_numbers_on_a_copy_day_shares_its_year():
    asked = [item(n, f"DSC0{n:04d}.JPG", key="2007-05-09") for n in range(10, 16)]
    decided = {10: {"date_key": "2004-01-01", "confidence": 0.5},
               11: {"date_key": "2004-01-01", "confidence": 0.4}}
    piles = {"2007-05-09": 5000}
    from collections import Counter
    media.runs(asked, decided, Counter(piles))
    assert {k: v["date_key"] for k, v in decided.items()} == {n: "2004-01-01" for n in range(10, 16)}
    assert decided[14]["method"] == "run"


# -- in a library -------------------------------------------------------------------------------

def _picture(colour, seed):
    """A picture of its own: stripes no other test picture has, so no two
    are taken for copies of each other."""
    img = Image.new("RGB", (320, 240), colour)
    for x in range(0, 320, 8 + seed):
        for y in range(240):
            img.putpixel((x, y), (255 - colour[0], (y * seed) % 255, colour[2]))
    return img


def _undated(path: Path, colour, when: datetime, seed=3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _picture(colour, seed).save(path, "JPEG")
    os.utime(path, (when.timestamp(), when.timestamp()))


def _dated(path: Path, colour, when: datetime, seed=5) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = _picture(colour, seed)
    exif = img.getexif()
    exif[0x0132] = when.strftime("%Y:%m:%d %H:%M:%S")
    img.save(path, "JPEG", exif=exif)
    os.utime(path, (when.timestamp(), when.timestamp()))


@pytest.fixture()
def old_library(library):
    copied = datetime(2024, 3, 1, 9)
    _dated(library / "2007/05/09/IMG_0100.JPG", (200, 10, 10), datetime(2007, 5, 9, 10), 5)
    _dated(library / "2007/05/11/IMG_0110.JPG", (10, 200, 10), datetime(2007, 5, 11, 10), 7)
    _undated(library / "2024/03/01/IMG_0105.JPG", (10, 10, 200), copied, 11)
    _undated(library / "2024/03/01/Wedding 1987.jpg", (90, 90, 30), copied, 13)
    raw = library / "2024/03/01/_MG_0001.CR2"
    raw.write_bytes(tiff_bytes())
    os.utime(raw, (copied.timestamp(), copied.timestamp()))
    return library


def _row(conn, name):
    return conn.execute("SELECT id, date_key, date_source FROM assets WHERE filename=?",
                        (name,)).fetchone()


def test_dates_are_found_offered_accepted_kept_through_a_rescan_and_put_back(
        old_library, as_admin, people, scanned):
    cfg, conn, scanner = scanned
    before = _row(conn, "IMG_0105.JPG")
    assert before["date_key"] == "2024-03-01" and before["date_source"] in media.WEAK
    summary = media.look(conn, [str(old_library)])
    assert summary["found"] >= 2

    raw = _row(conn, "_MG_0001.CR2")
    if raw is not None:
        assert raw["date_source"] == "exif" and raw["date_key"] == "2018-07-15", \
            "a RAW's own date is read again, as a rescan would"

    page = as_admin.get("/api/old-dates").get_json()
    offered = {i["filename"]: i for i in page["items"]}
    assert offered["IMG_0105.JPG"]["date"] == "2007-05-10"
    assert offered["IMG_0105.JPG"]["method"] == "counter"
    assert offered["Wedding 1987.jpg"]["date"] == "1987-01-01"
    assert offered["Wedding 1987.jpg"]["precision"] == "year"
    assert _row(conn, "IMG_0105.JPG")["date_key"] == "2024-03-01", "nothing changes until accepted"

    asset = offered["IMG_0105.JPG"]["id"]
    done = as_admin.post("/api/old-dates/accept", json={"ids": [asset]}).get_json()
    assert done["accepted"] == 1
    after = _row(conn, "IMG_0105.JPG")
    assert (after["date_key"], after["date_source"]) == ("2007-05-10", storage.ESTIMATED)
    assert (old_library / "2024/03/01/IMG_0105.JPG").is_file(), "the file stays where it is"

    scanner._run(Path(cfg.active_root), full=True)
    assert _row(conn, "IMG_0105.JPG")["date_key"] == "2007-05-10", "a rescan keeps an accepted date"

    accepted = as_admin.get("/api/old-dates?state=accepted").get_json()
    assert [i["id"] for i in accepted["items"]] == [asset]
    assert as_admin.post("/api/old-dates/undo", json={"ids": [asset]}).get_json()["undone"] == 1
    back = _row(conn, "IMG_0105.JPG")
    assert (back["date_key"], back["date_source"]) == (before["date_key"], before["date_source"])
    assert storage.counts(conn).get(storage.WAITING, 0) >= 1, "undone, it is offered again"


def test_a_declined_date_is_not_offered_again_until_asked(old_library, as_admin, people, scanned):
    _, conn, _ = scanned
    media.look(conn, [str(old_library)])
    asset = _row(conn, "Wedding 1987.jpg")["id"]
    as_admin.post("/api/old-dates/decline", json={"ids": [asset]})
    media.look(conn, [str(old_library)])
    waiting = {i["id"] for i in as_admin.get("/api/old-dates").get_json()["items"]}
    assert asset not in waiting
    assert as_admin.post("/api/old-dates/again", json={}).get_json()["again"] == 1
    assert asset in {i["id"] for i in as_admin.get("/api/old-dates").get_json()["items"]}


def test_a_date_set_by_hand_since_is_never_overwritten(old_library, as_admin, people, scanned):
    _, conn, _ = scanned
    media.look(conn, [str(old_library)])
    asset = _row(conn, "Wedding 1987.jpg")["id"]
    conn.execute("UPDATE assets SET date_key='1988-02-02', date_source='manual' WHERE id=?", (asset,))
    conn.commit()
    assert as_admin.post("/api/old-dates/accept", json={"ids": [asset]}).get_json()["accepted"] == 0
    assert _row(conn, "Wedding 1987.jpg")["date_key"] == "1988-02-02"


def test_accepting_all_at_once_needs_a_high_confidence(as_admin, people):
    answer = as_admin.post("/api/old-dates/accept", json={"min_confidence": 0.2})
    assert answer.status_code == 400


def test_only_an_administrator_may_look_or_answer(app, people):
    family = login(app.test_client(), *FAMILY)
    assert family.get("/api/old-dates").status_code in (401, 403, 404)
    assert family.post("/api/old-dates/look", json={}).status_code in (401, 403, 404)
    assert family.post("/api/old-dates/accept", json={"ids": [1]}).status_code in (401, 403, 404)


def test_a_look_runs_in_the_background(old_library, as_admin, people):
    started = as_admin.post("/api/old-dates/look", json={})
    assert started.status_code == 202
    deadline = time.monotonic() + 30
    while media.status()["running"] and time.monotonic() < deadline:
        time.sleep(0.1)
    state = as_admin.get("/api/old-dates").get_json()
    assert not state["progress"]["running"] and not state["progress"]["error"]
    assert state["progress"]["summary"]["found"] >= 2


# -- faces and looks, from vectors already in the index --------------------------------------

def _unit(np, seed, dim, near=None, amount=0.15):
    rng = np.random.default_rng(seed)
    v = rng.normal(size=dim).astype("float32")
    if near is not None:
        v = near + amount * v / np.linalg.norm(v)
    return (v / np.linalg.norm(v)).astype("float32")


def test_a_named_face_is_placed_by_the_dated_faces_it_is_closest_to(scanned):
    import numpy as np
    from ninaivu.models.faces import engine as faces_mod
    from ninaivu.storage import db
    _, conn, _ = scanned
    dim = faces_mod.embed_dim_of(db.face_model_in_use(conn))
    pid = conn.execute("INSERT INTO people_clusters(name, created_at) VALUES ('Kavi', 0)").lastrowid
    child, adult = _unit(np, 1, dim), _unit(np, 2, dim)
    known, asked = [], []
    for n in range(12):
        young = n < 6
        aid = conn.execute(
            "INSERT INTO assets(root, rel_path, filename, kind, date_key, date_source) "
            "VALUES ('/r', ?, ?, 'picture', ?, 'exif')",
            (f"k{n}.jpg", f"k{n}.jpg", "2009-06-01" if young else "2021-06-01")).lastrowid
        vector = _unit(np, 10 + n, dim, near=child if young else adult)
        conn.execute("INSERT INTO faces(asset_id, person_id, source, bbox, embedding) "
                     "VALUES (?, ?, 'confirmed', '[]', ?)", (aid, pid, vector.tobytes()))
        known.append(item(aid, f"k{n}.jpg", "2009-06-01" if young else "2021-06-01", "exif"))
    aid = conn.execute("INSERT INTO assets(root, rel_path, filename, kind, date_key, date_source) "
                       "VALUES ('/r', 'u.jpg', 'u.jpg', 'picture', '2024-03-01', 'mtime')").lastrowid
    conn.execute("INSERT INTO faces(asset_id, person_id, source, bbox, embedding) "
                 "VALUES (?, ?, 'auto', '[]', ?)", (aid, pid, _unit(np, 99, dim, near=child).tobytes()))
    conn.commit()
    from ninaivu.features.then_and_now import storage as born_store
    born_store.set_born(conn, pid, 2005)
    asked = [item(aid, "u.jpg")]
    born = media.faces(conn, known, asked, lambda: False)
    found = asked[0].evidence[0]
    assert found.method == "faces" and found.year == 2009 and found.args["name"] == "Kavi"
    assert born[aid] == [("Kavi", 2005)]


def test_a_picture_is_placed_by_the_dated_pictures_it_looks_like(scanned):
    import numpy as np
    _, conn, _ = scanned
    dim = 16
    old, new = _unit(np, 1, dim), _unit(np, 2, dim)
    known = []
    for n in range(40):
        early = n % 2 == 0
        key = "2004-08-01" if early else "2020-08-01"
        aid = conn.execute("INSERT INTO assets(root, rel_path, filename, kind, date_key, date_source) "
                           "VALUES ('/r', ?, ?, 'picture', ?, 'exif')", (f"l{n}", f"l{n}", key)).lastrowid
        conn.execute("INSERT INTO embeddings(asset_id, model, dim, vector) VALUES (?, 'm', ?, ?)",
                     (aid, dim, _unit(np, 50 + n, dim, near=old if early else new, amount=0.1).tobytes()))
        known.append(item(aid, f"l{n}", key, "exif"))
    aid = conn.execute("INSERT INTO assets(root, rel_path, filename, kind, date_key, date_source) "
                       "VALUES ('/r', 'q', 'q', 'picture', '2024-03-01', 'mtime')").lastrowid
    conn.execute("INSERT INTO embeddings(asset_id, model, dim, vector) VALUES (?, 'm', ?, ?)",
                 (aid, dim, _unit(np, 7, dim, near=old, amount=0.1).tobytes()))
    conn.commit()
    asked = [item(aid, "q")]

    class Engine:
        model_id = "m"

        def embed_texts(self, texts):
            # The 1960s prompt points the way the picture does.
            return np.vstack([old if "1960s" in t else _unit(np, 300 + i, dim)
                              for i, t in enumerate(texts)])

    media.looks(conn, known, asked, Engine(), lambda: False, lambda v, m: None)
    by = {e.method: e for e in asked[0].evidence}
    assert by["look"].year == 2004 and by["look"].precision == "year"
    assert by["era"].precision == "decade" and by["era"].span() == (1960, 1969)


def test_a_scan_takes_a_raws_date_from_the_raw_when_its_preview_has_none(tmp_path, monkeypatch):
    path = tmp_path / "_MG_3813.CR2"
    path.write_bytes(tiff_bytes())
    monkeypatch.setattr(media_mod, "open_raw", lambda p, edge=None: Image.new("RGB", (800, 600)))
    img, _ = media_mod.open_for_index(path, 640)
    found = img.info[media_mod.INDEX_EXIF]
    assert found["camera"] == "Canon EOS 77D"
    assert datetime.fromtimestamp(found["captured_at"]).date() == date(2018, 7, 15)
