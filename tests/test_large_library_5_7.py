"""5.7: a large library without the waits.

What tools/bench_large.py measures on 200,000 items, held here on the small
fixture library: On this day reads only the day's rows; the slow discovery
pages answer at once after a change, with nothing in the answer the viewer
may no longer see, and catch up in the background; the photo stacks are
rebuilt off the gallery's request; the review queue keeps every unnamed
face's likeness between people; the analysis keeps cores for the household
and gives way when memory is short; and an interrupted second copy never
sends a finished file twice.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest

from conftest import ADMIN, login
from ninaivu import build_services, create_admin_app
from ninaivu.features.stacks import storage as stacks
from ninaivu.media import facematch as fm
from ninaivu.server import auth, pressure as pressure_mod, workload as workload_mod
from ninaivu.storage import db
from ninaivu.storage import mirror as mirror_mod

from test_photo_stacks import burst, _flags, _tiles                       # noqa: F401
from test_then_and_now import pairs                                         # noqa: F401
from test_young_faces import album                                          # noqa: F401
from test_job_engine import index, shouting, _Cfg                           # noqa: F401


def _settled(timeout: float = 10.0) -> None:
    """Wait for answers being worked out again in the background."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with db._aggregates_lock:                                   # noqa: SLF001
            if not db._REFRESHING:                                  # noqa: SLF001
                return
        time.sleep(0.02)
    raise AssertionError("a remembered answer was still being worked out")


# --- On this day -------------------------------------------------------------------------------

def test_on_this_day_reads_only_the_days_rows(scanned):
    cfg, conn, _ = scanned
    plan = " ".join(r[3] for r in conn.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM assets WHERE substr(date_key, -6) = '-05-12'"))
    assert "idx_assets_monthday" in plan
    found = db.query_on_this_day(conn, [cfg.active_root], month=5, day=12, max_visibility=2)
    names = {item["filename"] for item in found["items"]}
    assert names and names <= {"shot0.jpg", "shot0_copy.jpg"}   # a copy folds into one
    # Undated, with a real capture time on the day: there too.
    aid = conn.execute("SELECT id FROM assets WHERE filename='shot1.jpg'").fetchone()[0]
    with db._write_lock:                                            # noqa: SLF001
        stamp = time.mktime((2015, 5, 12, 9, 0, 0, 0, 0, -1))
        conn.execute("UPDATE assets SET date_key='', captured_at=? WHERE id=?", (stamp, aid))
        conn.commit()
    found = db.query_on_this_day(conn, [cfg.active_root], month=5, day=12, max_visibility=2)
    assert "shot1.jpg" in {item["filename"] for item in found["items"]}
    # Another day's photograph that merely ends in the same digits elsewhere: not there.
    assert not db.query_on_this_day(conn, [cfg.active_root], month=12, day=5,
                                    max_visibility=2)["items"]


# --- answers from before a change, checked ----------------------------------------------------------

def test_then_and_now_answers_at_once_after_a_change_without_a_hidden_photograph(as_family, pairs):  # noqa: F811
    conn, ids = pairs["conn"], pairs["ids"]
    first = as_family.get("/api/then-and-now").get_json()
    assert any(p["then"]["id"] == ids[0] and p["now"]["id"] == ids[1] for p in first["places"])
    with db._write_lock:                                            # noqa: SLF001
        conn.execute("UPDATE assets SET visibility=? WHERE id=?", (auth.VIS_HIDDEN, ids[1]))
        conn.commit()
    started = time.monotonic()
    got = as_family.get("/api/then-and-now").get_json()
    assert time.monotonic() - started < 5
    assert all(ids[1] not in (p["then"]["id"], p["now"]["id"]) for p in got["places"])
    _settled()
    again = as_family.get("/api/then-and-now").get_json()
    assert all(ids[1] not in (p["then"]["id"], p["now"]["id"]) for p in again["places"])
    # Worked out afresh: the answer kept is the one for the index as it is now.
    assert again == as_family.get("/api/then-and-now").get_json()


def test_young_faces_after_a_face_is_named_leaves_it_out_at_once(album, as_family, as_admin):  # noqa: F811
    assert as_family.get("/api/young-faces").get_json()["people"]
    group = as_admin.get("/api/young-faces").get_json()["people"][0]
    assert {f["face_id"] for f in group["faces"]} == {album["girl"], album["hidden"]}
    answer = as_family.post(f"/api/young-faces/{album['girl']}/yes",
                            json={"person_id": album["paati"]})
    assert answer.status_code == 200
    assert as_family.get("/api/young-faces").get_json()["people"] == []
    group = as_admin.get("/api/young-faces").get_json()["people"][0]
    assert {f["face_id"] for f in group["faces"]} == {album["hidden"]}
    _settled()
    assert as_family.get("/api/young-faces").get_json()["people"] == []


def test_a_stale_answer_is_refused_when_the_caller_says_so(scanned):
    _, conn, _ = scanned
    calls = []

    def compute():
        calls.append(1)
        return len(calls)

    def now(fn):
        fn()

    key = ("test stale",)
    assert db.cached_aggregate(conn, key, compute, stale=lambda v: v, background=now) == 1
    _move(conn)
    # Refused: worked out here, as before.
    assert db.cached_aggregate(conn, key, compute, stale=lambda v: None, background=now) == 2
    _move(conn)
    # Taken: the one from before, and worked out again through background.
    assert db.cached_aggregate(conn, key, compute, stale=lambda v: v, background=now) == 2
    assert db.cached_aggregate(conn, key, compute, stale=lambda v: v, background=now) == 3


def _move(conn) -> None:
    aid = conn.execute("SELECT id FROM assets ORDER BY id LIMIT 1").fetchone()[0]
    with db._write_lock:                                            # noqa: SLF001
        conn.execute("UPDATE assets SET visibility = 3 - visibility WHERE id=?", (aid,))
        conn.commit()


# --- the review queue --------------------------------------------------------------------------------

def test_the_review_queue_never_offers_a_face_named_since(scanned):
    from ninaivu.media.faceindex import FaceIndexer

    cfg, conn, _ = scanned
    rng = np.random.RandomState(57)
    asset = conn.execute("SELECT id FROM assets WHERE kind='picture' ORDER BY id LIMIT 1").fetchone()[0]
    me = fm.unit(rng.normal(0, 1, 128))
    with db._write_lock:                                            # noqa: SLF001
        conn.execute("INSERT INTO people_clusters(id, name, created_at) VALUES(5, 'Amma', 0)")
        for n in range(3):
            conn.execute("INSERT INTO faces(asset_id, person_id, source, bbox, embedding, quality) "
                         "VALUES(?, 5, 'confirmed', ?, ?, 0.9)",
                         (asset, json.dumps([n, n, 40, 40]),
                          fm.unit(me + 0.05 * rng.normal(0, 1, 128)).astype("float32").tobytes()))
        loose = [conn.execute("INSERT INTO faces(asset_id, bbox, embedding, quality, thumb) "
                              "VALUES(?, ?, ?, 0.9, 'f.jpg')",
                              (asset, json.dumps([100 + n, 0, 40, 40]),
                               fm.unit(me + 0.2 * rng.normal(0, 1, 128)).astype("float32").tobytes())
                              ).lastrowid for n in range(4)]
        conn.commit()
    db._faces_changed()                                             # noqa: SLF001
    indexer = FaceIndexer(cfg)
    indexer.regroup(conn, [cfg.active_root])
    offered = [s["face_id"] for s in indexer.suggestions(conn, 5, [cfg.active_root])]
    assert set(offered) <= set(loose) and offered
    named = offered[0]
    with db._write_lock:                                            # noqa: SLF001
        conn.execute("UPDATE faces SET person_id = 5, source = 'confirmed' WHERE id = ?", (named,))
        conn.commit()
    db._faces_changed()                                             # noqa: SLF001
    assert named not in [s["face_id"] for s in indexer.suggestions(conn, 5, [cfg.active_root])]
    _settled()
    assert named not in [s["face_id"] for s in indexer.suggestions(conn, 5, [cfg.active_root])]


# --- photo stacks ----------------------------------------------------------------------------------

def test_large_first_stack_build_waits_for_quiet(burst, as_family, monkeypatch):  # noqa: F811
    from ninaivu.server import quiet

    burst["cfg"].photo_stacks = True
    queued = []
    monkeypatch.setattr(stacks, "_INLINE_CANDIDATES", 2)
    monkeypatch.setattr(quiet, "later", queued.append)
    tiles, _ = _tiles(as_family)
    assert all(a in tiles for a in burst["beach"])
    assert len(queued) == 1
    queued.pop()()
    tiles, _ = _tiles(as_family)
    assert tiles[burst["sharpest"]][7] == 4
    assert not queued


def test_the_gallery_does_not_rebuild_the_stacks_on_its_request(burst, as_family):  # noqa: F811
    conn, cfg = burst["conn"], burst["cfg"]
    cfg.photo_stacks = True
    tiles, _ = _tiles(as_family)                 # never built: built here, once
    assert burst["sharpest"] in tiles and tiles[burst["sharpest"]][7] == 4
    built = []
    real_build = stacks.build
    stacks._last_try.clear()                                        # noqa: SLF001
    with db._write_lock:                                            # noqa: SLF001
        conn.execute("UPDATE assets SET visibility=2 WHERE id=?", (burst["beach"][0],))
        conn.commit()
    import threading
    main = threading.get_ident()

    go = threading.Event()

    def watched(c, **kw):
        built.append(threading.get_ident())
        go.wait(10)                         # held until the page has been answered
        return real_build(c, **kw)

    stacks.build = watched
    try:
        tiles, _ = _tiles(as_family)
        # The trigger let the stack go at once: every frame the family may see.
        assert sum(1 for a in burst["beach"][1:] if a in tiles) == 3
        go.set()
        end = time.monotonic() + 10
        while not built or stacks._rebuilding:                       # noqa: SLF001
            assert time.monotonic() < end
            time.sleep(0.02)
    finally:
        stacks.build = real_build
    assert main not in built
    tiles, _ = _tiles(as_family)
    assert tiles[burst["sharpest"]][7] == 3


# --- the analysis and the household ------------------------------------------------------------------

class _Household:
    def __init__(self, browsing=False, phone=False, others=0.0):
        self._browsing, self._phone = browsing, phone
        self.others = type("Others", (), {"share": lambda _s, _seconds: others})()

    def browsing(self):
        return self._browsing

    def phone_backup(self):
        return self._phone


GB = 1024 ** 3


def test_the_analysis_keeps_cores_for_the_household():
    quiet = pressure_mod.Pressure(_Household(), memory=lambda: (40 * GB, 48 * GB), cores=12)
    assert quiet.room(12) == 12
    browsing = pressure_mod.Pressure(_Household(browsing=True), memory=lambda: (40 * GB, 48 * GB),
                                     cores=12)
    assert browsing.room(12) == 9                   # a quarter of twelve kept back
    phone = pressure_mod.Pressure(_Household(phone=True), memory=lambda: (40 * GB, 48 * GB), cores=4)
    assert phone.room(4) == 2                       # never fewer than two kept back
    busy = pressure_mod.Pressure(_Household(others=0.5), memory=lambda: (40 * GB, 48 * GB), cores=12)
    assert busy.room(12) == 6
    tiny = pressure_mod.Pressure(_Household(browsing=True), memory=lambda: (40 * GB, 48 * GB), cores=2)
    assert tiny.room(2) == 1                        # slower, never stopped


def test_short_memory_halves_the_workers_then_holds_the_analysis():
    low = pressure_mod.Pressure(_Household(), memory=lambda: (5 * GB, 48 * GB), cores=12)
    assert low.room(12) == 6 and low.hold() is None
    short = pressure_mod.Pressure(_Household(), memory=lambda: (2 * GB, 48 * GB), cores=12)
    assert short.hold() and short.room(12) == 6
    unknown = pressure_mod.Pressure(_Household(), memory=lambda: None, cores=12)
    assert unknown.room(12) == 12 and unknown.hold() is None


def test_the_workload_says_why_and_maintenance_takes_everything():
    cfg = type("Cfg", (), {"workload_mode": "balanced"})()
    load = workload_mod.Workload(cfg)
    load.pressure = pressure_mod.Pressure(load, memory=lambda: (1 * GB, 48 * GB), cores=12)
    assert load.hold(workload_mod.ANALYSIS) == "the computer is short of memory"
    assert load.hold(workload_mod.INDEX) is None
    load.noticed("/api/phone-backup/files/3")
    assert load.phone_backup() and load.room(workload_mod.ANALYSIS, 12) == 6
    cfg.workload_mode = "maintenance"
    assert load.hold(workload_mod.ANALYSIS) is None
    assert load.room(workload_mod.ANALYSIS, 12) == 12


_busy = {"now": 0, "most": 0}
_busy_lock = __import__("threading").Lock()


def _counted(log: str, item: int, word: str) -> str:
    with _busy_lock:
        _busy["now"] += 1
        _busy["most"] = max(_busy["most"], _busy["now"])
    time.sleep(0.05)
    with _busy_lock:
        _busy["now"] -= 1
    return word.upper()


def test_the_job_engine_keeps_only_the_room_it_is_given_busy(index, tmp_path, shouting):  # noqa: F811
    from ninaivu import engine as jobs
    from ninaivu.engine.engine import JobEngine
    from ninaivu.engine.pool import InProcessPool

    shouting(_counted)
    cfg = _Cfg(tmp_path)
    engine = JobEngine(cfg)
    _busy.update(now=0, most=0)
    report = engine.run(index, jobs.Context(cfg=cfg, root="/lib"), ["shout"],
                        pool=InProcessPool(4), room=lambda size: 1)
    assert report.done == {"shout": 5}
    assert _busy["most"] == 1
    # With all the room it asks for, the four threads work together.
    index.execute("UPDATE assets SET ocr_version=0")
    index.commit()
    _busy.update(now=0, most=0)
    engine.run(index, jobs.Context(cfg=cfg, root="/lib"), ["shout"],
               pool=InProcessPool(4), room=lambda size: size)
    assert _busy["most"] > 1
    engine.close()


# --- the second copy, stopped half-way --------------------------------------------------------------

@pytest.fixture()
def house(scanned, tmp_path: Path):
    cfg, conn, _ = scanned
    auth.bootstrap_admin(conn, ADMIN[0], ADMIN[1], "Dad")
    services = build_services(cfg)
    services.scanner.stop()
    disk = tmp_path / "other-disk"
    disk.mkdir()
    cfg.mirror_dir, cfg.mirror_enabled = str(disk), True
    login(create_admin_app(services).test_client(), *ADMIN)
    yield {"cfg": cfg, "conn": conn, "mirror": services.mirror, "disk": disk}
    services.stop(timeout=5.0)


def _published(monkeypatch) -> list[str]:
    sent: list[str] = []
    real = mirror_mod.publish_no_replace

    def publish(partial, dest):
        real(partial, dest)
        sent.append(Path(dest).as_posix())

    monkeypatch.setattr(mirror_mod, "publish_no_replace", publish)
    return sent


def test_an_interrupted_second_copy_sends_each_file_once(house, monkeypatch):
    sent = _published(monkeypatch)
    mirror = house["mirror"]
    real_copy = mirror_mod.Mirror._copy_one

    def stop_after_two(self, *args, **kwargs):
        out = real_copy(self, *args, **kwargs)
        if len(sent) >= 2:
            self._stop.set()                                        # noqa: SLF001
        return out

    monkeypatch.setattr(mirror_mod.Mirror, "_copy_one", stop_after_two)
    assert mirror.start() == {"started": True}
    mirror.join(30)
    first = list(sent)
    assert 2 <= len(first) < house["conn"].execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    assert "Stopped" in mirror.status()["message"]
    monkeypatch.setattr(mirror_mod.Mirror, "_copy_one", real_copy)
    mirror._stop.clear()                                            # noqa: SLF001
    assert mirror.start() == {"started": True}
    mirror.join(30)
    status = mirror.status()
    assert status["owed"] == 0 and not status["error"]
    assert len(sent) == len(set(sent)), "a finished file was sent twice"
    indexed = house["conn"].execute("SELECT COUNT(*) FROM assets WHERE trashed=0").fetchone()[0]
    assert len(sent) == indexed


def test_a_file_copied_but_not_yet_recorded_is_not_sent_again(house, monkeypatch):
    mirror = house["mirror"]
    assert mirror.start() == {"started": True}
    mirror.join(30)
    # The power went between the file landing and its record being written.
    with db._write_lock:                                            # noqa: SLF001
        house["conn"].execute("DELETE FROM mirror_copies WHERE rel_path='misc/plain.png'")
        house["conn"].commit()
    sent = _published(monkeypatch)
    assert mirror.start() == {"started": True}
    mirror.join(30)
    assert sent == []
    assert house["conn"].execute(
        "SELECT COUNT(*) FROM mirror_copies WHERE rel_path='misc/plain.png'").fetchone()[0] == 1


# -- background refreshes wait for a quiet moment -----------------------------

def test_background_work_waits_for_no_page_open(monkeypatch):
    from ninaivu.server import quiet

    monkeypatch.setattr(quiet, "QUIET", 0.2)
    monkeypatch.setattr(quiet, "LONGEST", 5.0)
    ran = []
    quiet.started()                     # a page is open
    try:
        quiet.later(lambda: ran.append(time.monotonic()))
        time.sleep(0.4)
        assert ran == []                # not while the page is open
    finally:
        quiet.finished()
    closed = time.monotonic()
    assert quiet.drain(5)
    assert ran and ran[0] - closed >= 0.15


def test_background_work_never_waits_forever(monkeypatch):
    from ninaivu.server import quiet

    monkeypatch.setattr(quiet, "QUIET", 10.0)
    monkeypatch.setattr(quiet, "LONGEST", 0.3)
    ran = []
    quiet.started()
    try:
        quiet.later(lambda: ran.append(1))
        quiet.later(lambda: 1 / 0)      # a failure does not stop the worker
        quiet.later(lambda: ran.append(2))
        assert quiet.drain(5)
    finally:
        quiet.finished()
    assert ran == [1, 2]
