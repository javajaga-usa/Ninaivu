"""Straightening on several workers, put back in the background, and carried
on after a restart; the orientation model through ONNX Runtime.

Turning and Undo used one core however many the machine had, Undo ran inside
the web request (minutes for a large batch, and lost to a restart half way),
and the orientation network ran on OpenCV alone.
"""

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from ninaivu.media import media, orientnet, straighten
from ninaivu.storage import db, resume


@pytest.fixture()
def straightener(scanned, monkeypatch):
    cfg, conn, _ = scanned
    cfg.straighten_requires_face = False
    cfg.workers = 8                       # four turned at a time
    straighten.init_schema(conn)
    monkeypatch.setattr(orientnet, "available", lambda state_dir=None: True)
    monkeypatch.setattr(orientnet, "predict", lambda img, state_dir=None: (90, 0.99))
    return straighten.Straightener(cfg), cfg, conn


def _run(job):
    thread = job._thread
    if thread:
        thread.join(60)


def _thumb(cfg, conn, asset_id):
    thumb = conn.execute("SELECT thumb FROM assets WHERE id=?", (asset_id,)).fetchone()[0]
    found = sorted(Path(cfg.thumbs_dir).rglob(f"{thumb}*"))
    assert found, "the photograph has thumbnails"
    with Image.open(found[0]) as img:
        return img.size


def _proposed(job, cfg, conn):
    job.survey([cfg.active_root]); _run(job)
    ids = [r[0] for r in conn.execute("SELECT asset_id FROM orientation_proposals")]
    assert len(ids) > 4
    return ids


def test_turning_on_several_workers_turns_every_one_and_its_thumbnails(straightener):
    job, cfg, conn = straightener
    ids = _proposed(job, cfg, conn)
    before = {i: _thumb(cfg, conn, i) for i in ids}
    job.apply(None, 0.0); _run(job)
    snap = job.progress.snapshot()
    assert snap["status"] == "done" and snap["applied"] == len(ids) and not snap["errors"]
    rows = conn.execute("SELECT id, rotation, rot_source, width, height FROM assets "
                        f"WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    assert all(r["rotation"] == 90 and r["rot_source"] == "model" for r in rows)
    for i in ids:
        width, height = before[i]
        assert _thumb(cfg, conn, i) == (height, width), "the thumbnail is turned"
    batches = {r[0] for r in conn.execute("SELECT batch FROM orientation_proposals")}
    assert len(batches) == 1


def test_undo_in_the_background_puts_back_every_one_and_its_placeholder(straightener):
    job, cfg, conn = straightener
    ids = _proposed(job, cfg, conn)
    before = {i: _thumb(cfg, conn, i) for i in ids}
    hashes = dict(conn.execute("SELECT id, blurhash FROM assets").fetchall())
    job.apply(None, 0.0); _run(job)

    started = job.undo_in_background()
    assert started["started"] is True and started["count"] == len(ids)
    _run(job)
    snap = job.progress.snapshot()
    assert snap["status"] == "done" and snap["applied"] == len(ids)
    for i in ids:
        assert _thumb(cfg, conn, i) == before[i]
    rows = conn.execute("SELECT id, rotation, rot_source, blurhash FROM assets "
                        f"WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    assert all(r["rotation"] == 0 and r["rot_source"] == "none" for r in rows)
    # The blur placeholder is of the photograph the right way up again, not
    # left as it was while turned.
    assert all(r["blurhash"] == hashes[r["id"]] for r in rows if hashes[r["id"]])
    assert straighten.RESUME_NAME not in resume.wanted(conn)


def test_undo_says_busy_while_something_runs(straightener, monkeypatch):
    job, cfg, conn = straightener
    _proposed(job, cfg, conn)
    gate = threading.Event()
    real = media.write_thumbnails
    monkeypatch.setattr(media, "write_thumbnails",
                        lambda *a, **k: (gate.wait(10), real(*a, **k))[1])
    job.apply(None, 0.0)
    try:
        time.sleep(0.2)
        assert job.undo_in_background()["busy"] is True
    finally:
        gate.set()
        _run(job)


def test_an_undo_a_restart_cut_short_carries_on_from_what_is_still_turned(straightener):
    job, cfg, conn = straightener
    ids = _proposed(job, cfg, conn)
    job.apply(None, 0.0); _run(job)
    batch = conn.execute("SELECT MAX(batch) FROM orientation_proposals").fetchone()[0]

    # Shut down two photographs in: stopped without being forgotten.
    real = job._bake_back
    done = []

    def bake_then_shut_down(row, now):
        if len(done) == 2:
            job.stop()
        done.append(row["asset_id"])
        return real(row, now)

    job._bake_back = bake_then_shut_down
    job.undo_in_background(batch); _run(job)
    assert resume.wanted(conn)[straighten.RESUME_NAME] == {"job": "undo", "batch": batch}
    still = conn.execute("SELECT COUNT(*) FROM orientation_proposals "
                         "WHERE status='applied'").fetchone()[0]
    assert 0 < still < len(ids)
    # Every photograph the index says is put back has its thumbnails put back:
    # none is left half way by the stop.
    turned = conn.execute("SELECT COUNT(*) FROM assets WHERE rot_source='model'").fetchone()[0]
    assert turned == still

    again = straighten.Straightener(cfg)
    again.undo_in_background(batch); _run(again)
    assert conn.execute("SELECT COUNT(*) FROM orientation_proposals "
                        "WHERE status='applied'").fetchone()[0] == 0
    assert straighten.RESUME_NAME not in resume.wanted(conn)


def test_start_up_carries_on_an_undo(cfg, monkeypatch):
    from ninaivu import Services
    services = Services(cfg)
    resume.want(db.connect(cfg.db_path), straighten.RESUME_NAME, {"job": "undo", "batch": 4})
    calls = []
    monkeypatch.setattr(services.straightener, "undo_in_background",
                        lambda batch=None: calls.append(batch))
    services._resume_jobs()
    assert calls == [4]


def test_the_console_undo_starts_in_the_background(as_admin, app):
    job = app.config["MV_STRAIGHTEN"]
    calls = []
    job.undo_in_background = lambda batch=None: (calls.append(batch) or
                                                 {"started": True, "batch": 2, "count": 3})
    answer = as_admin.post("/api/straighten/undo", json={})
    assert answer.status_code == 200
    assert answer.get_json()["count"] == 3 and calls == [None]


def test_an_apply_of_more_photographs_than_sqlite_takes_as_parameters(straightener):
    """The survey after a whole-library scan can hand over tens of thousands."""
    job, cfg, conn = straightener
    ids = _proposed(job, cfg, conn)
    job.apply(ids + list(range(10_000_000, 10_040_000)), 0.0); _run(job)
    assert job.progress.snapshot()["applied"] == len(ids)


def test_progress_says_how_fast_and_how_long_is_left():
    progress = straighten.Progress()
    progress.reset("surveying")
    progress._set(started_at=time.time() - 60, total=1000, processed=300, earlier=100)
    snap = progress.snapshot()
    assert snap["per_minute"] == 200
    assert 200 <= snap["seconds_left"] <= 220
    progress._set(status="done")
    assert progress.snapshot()["seconds_left"] is None


def test_the_summary_counts_the_last_batch(straightener):
    job, cfg, conn = straightener
    ids = _proposed(job, cfg, conn)
    assert job.summary()["last_batch_count"] == 0
    job.apply(None, 0.0); _run(job)
    assert job.summary()["last_batch_count"] == len(ids)


# -- the model through ONNX Runtime -------------------------------------------------

class _Session:
    def __init__(self, scores):
        self.scores = np.array([scores], dtype=np.float32)
        self.calls = 0

    def get_inputs(self):
        return [SimpleNamespace(name="input")]

    def run(self, _outputs, feed):
        assert feed["input"].shape == (1, 3, orientnet.IMAGE_SIZE, orientnet.IMAGE_SIZE)
        self.calls += 1
        return [self.scores]


def test_predict_uses_onnx_runtime_when_it_has_a_session(monkeypatch, tmp_path):
    session = _Session([0.1, 0.2, 5.0, 0.1])
    monkeypatch.setattr(orientnet, "_ort_session", lambda models_dir=None: (session, None))
    monkeypatch.setattr(orientnet, "_net",
                        lambda models_dir=None: pytest.fail("OpenCV is not needed"))
    turn, sure = orientnet.predict(Image.new("RGB", (64, 48)), tmp_path)
    assert turn == 180 and sure > 0.9 and session.calls == 1


def test_a_file_onnx_runtime_will_not_load_falls_back_to_opencv(monkeypatch, tmp_path):
    pytest.importorskip("onnxruntime")
    (tmp_path / orientnet.MODEL["file"]).write_bytes(b"not a model")
    net = SimpleNamespace(setInput=lambda blob: None,
                          forward=lambda: np.array([[0.0, 6.0, 0.0, 0.0]], np.float32))
    monkeypatch.setattr(orientnet, "_net", lambda models_dir=None: net)
    orientnet.reset()
    try:
        assert orientnet.predict(Image.new("RGB", (64, 48)), tmp_path)[0] == 90
        assert orientnet._ort_session(tmp_path) is None     # not tried again
    finally:
        orientnet.reset()


def test_the_real_model_gives_the_same_answer_on_both(tmp_path):
    """Only where the model has been downloaded (tools/try_straighten.py)."""
    ort = pytest.importorskip("onnxruntime")
    cv2 = pytest.importorskip("cv2")
    found = [p for p in Path(".ai-models").glob(orientnet.MODEL["file"])]
    if not found:
        pytest.skip("the orientation model is not downloaded here")
    blob = orientnet._blob(Image.open("tests/data/portrait.jpg"))
    net = cv2.dnn.readNetFromONNX(str(found[0]))
    net.setInput(blob)
    session = ort.InferenceSession(str(found[0]), providers=["CPUExecutionProvider"])
    a = net.forward().ravel()
    b = session.run(None, {session.get_inputs()[0].name: blob})[0].ravel()
    assert np.abs(a - b).max() < 1e-4


def test_the_model_runs_where_the_face_models_do(monkeypatch):
    monkeypatch.setattr(orientnet, "_model_dir", orientnet._model_dir)
    monkeypatch.setattr(orientnet, "_device_choice", None)
    orientnet.configure(Path("."), "coreml-gpu")
    assert orientnet.device() == "coreml-gpu"
    orientnet.configure(Path("."), "cpu")
    assert orientnet.device() == "cpu"


# -- the whole library: a second witness for photographs with nobody in them ------

@pytest.mark.real_agreement
def test_a_picture_read_the_same_every_way_agrees(monkeypatch):
    picture = Image.new("RGB", (60, 40))
    # Mark the top-left corner, so each view is told apart by where it went.
    picture.putpixel((0, 0), (255, 0, 0))

    def model(img, models_dir=None):
        width, height = img.size
        corner = {(0, 0): 0, (width - 1, 0): 90, (width - 1, height - 1): 180,
                  (0, height - 1): 270}
        for (x, y), shown in corner.items():
            if img.getpixel((x, y)) == (255, 0, 0):
                return (90 - shown) % 360, 0.92
        return 0, 0.3

    monkeypatch.setattr(orientnet, "predict", model)
    assert model(picture) == (90, 0.92)
    assert orientnet.agrees_all_ways(picture, 90) is True


@pytest.mark.real_agreement
def test_a_picture_with_no_way_up_of_its_own_does_not(monkeypatch):
    # Coins on a table: the model asks for half a turn however it is shown.
    monkeypatch.setattr(orientnet, "predict", lambda img, models_dir=None: (180, 0.87))
    assert orientnet.agrees_all_ways(Image.new("RGB", (40, 40)), 180) is False


@pytest.mark.real_agreement
def test_the_whole_library_leaves_a_picture_with_no_way_up_alone(straightener):
    job, cfg, conn = straightener          # predict always says 90: no way up
    job.survey([cfg.active_root]); _run(job)
    snap = job.progress.snapshot()
    assert snap["proposed"] == 0 and snap["doubtful"] > 0
    assert conn.execute("SELECT COUNT(*) FROM orientation_proposals").fetchone()[0] == 0


def test_the_whole_library_is_looked_at_again_once(straightener):
    """Photographs passed over before for having nobody in them are only
    remembered as looked at, so the first whole-library survey forgets that."""
    job, cfg, conn = straightener
    cfg.straighten_requires_face = True
    job._look_again_for_the_whole_library(conn, True)
    ids = [r[0] for r in conn.execute("SELECT id, indexed_at FROM assets")]
    conn.executemany("INSERT INTO orientation_seen(asset_id, indexed_at) "
                     "SELECT id, indexed_at FROM assets WHERE id=?", [(i,) for i in ids])
    conn.commit()
    job._look_again_for_the_whole_library(conn, False)
    assert conn.execute("SELECT COUNT(*) FROM orientation_seen").fetchone()[0] == 0
    assert db.get_meta(conn, straighten.POLICY_KEY) == straighten.WHOLE_LIBRARY
    # Once: what the whole-library survey looks at from then on is kept.
    conn.execute("INSERT INTO orientation_seen(asset_id, indexed_at) VALUES(?, 1)", (ids[0],))
    conn.commit()
    job._look_again_for_the_whole_library(conn, False)
    assert conn.execute("SELECT COUNT(*) FROM orientation_seen").fetchone()[0] == 1


def test_the_whole_library_is_the_default():
    from ninaivu.server.config import Config
    assert Config().straighten_requires_face is False


def test_straighten_every_one_waiting_in_one_press(as_admin, app):
    """The page shows the 200 clearest; one press turns every one waiting."""
    job = app.config["MV_STRAIGHTEN"]
    calls = []
    job.apply = lambda ids=None, floor=0.0, batch=None: calls.append((ids, floor)) or True
    answer = as_admin.post("/api/straighten/apply", json={"every": True})
    assert answer.status_code == 200
    assert calls == [(None, 0.0)]
    # Without it, nothing chosen and no confidence is still refused.
    assert as_admin.post("/api/straighten/apply", json={}).status_code == 400


def test_review_rejects_a_stale_snapshot_and_busy_worker(straightener, monkeypatch):
    job, cfg, conn = straightener
    ids = _proposed(job, cfg, conn)
    _, snapshot = straighten.pending_snapshot(conn)
    with monkeypatch.context() as patch:
        patch.setattr(job, "_start", lambda *args: False)
        assert not job.apply(ids[1:], skipped=ids[:1], snapshot=snapshot)
    assert straighten.pending_snapshot(conn)[1] == snapshot
    job.dismiss(ids[-1:])
    assert job.apply(ids[1:], skipped=ids[:1], snapshot=snapshot)
    _run(job)
    assert job.progress.snapshot()["status"] == "error"
    assert ids[0] in straighten.pending_snapshot(conn)[0]


def test_review_saves_dismissals_and_one_undo_batch(straightener):
    job, cfg, conn = straightener
    ids = _proposed(job, cfg, conn)
    _, snapshot = straighten.pending_snapshot(conn)
    assert job.apply(ids[1:], skipped=ids[:1], snapshot=snapshot)
    _run(job)
    assert job.progress.snapshot()["applied"] == len(ids) - 1
    assert conn.execute("SELECT status FROM orientation_proposals WHERE asset_id=?",
                        (ids[0],)).fetchone()[0] == "dismissed"
    assert job.undo_in_background()["count"] == len(ids) - 1
    _run(job)


def test_review_api_rejects_changed_or_invalid_selection(as_admin):
    result = as_admin.get("/api/straighten/proposals").get_json()
    assert len(result["snapshot"]) == 64
    url = "/api/straighten/apply"
    assert as_admin.post(url, json={"every": True, "snapshot": "old"}).status_code == 409
    assert as_admin.post(url, json={"every": "false"}).status_code == 400
    assert as_admin.post(url, json={"ids": [1], "skipped": [1]}).status_code == 400


def test_review_rolls_back_skips_if_resume_record_fails(straightener, monkeypatch):
    job, cfg, conn = straightener
    ids = _proposed(job, cfg, conn)
    _, snapshot = straighten.pending_snapshot(conn)

    def fail(*args):
        raise OSError("simulated disk full")

    monkeypatch.setattr(resume, "want", fail)
    assert job.apply(ids[1:], skipped=ids[:1], snapshot=snapshot)
    _run(job)
    assert job.progress.snapshot()["status"] == "error"
    assert straighten.pending_snapshot(conn)[1] == snapshot
