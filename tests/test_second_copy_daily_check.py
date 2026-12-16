"""The check of the second copy, spread over the month a share a day.

Read back over a share from a router, a 1.9 TB copy took the best part of a
day each month. Left to itself the check now reads a share of the copy each
day, after a quick look by folder listing that every file is still there at
its size; a file that would not read while the share dropped is tried again
rather than called bad.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from ninaivu.storage import db
from ninaivu.storage import mirror as mirror_mod


@pytest.fixture()
def second(scanned, tmp_path):
    cfg, conn, _ = scanned
    disk = tmp_path / "other-disk"
    disk.mkdir()
    cfg.mirror_dir, cfg.mirror_enabled = str(disk), True
    now = [2_000_000_000.0]
    mirror = mirror_mod.Mirror(cfg, lambda: db.connect(cfg.db_path), clock=lambda: now[0])
    return SimpleNamespace(cfg=cfg, conn=conn, mirror=mirror, disk=disk, now=now,
                           library=Path(cfg.active_root))


def _go(mirror, work):
    assert work() == {"started": True}
    mirror.join(30)
    return mirror.status()


def _rows(second):
    return second.conn.execute("SELECT root, rel_path, size FROM mirror_copies "
                               "ORDER BY root, rel_path").fetchall()


def _counting_reads(monkeypatch):
    read: list[Path] = []
    real = mirror_mod.sha256_file
    monkeypatch.setattr(mirror_mod, "sha256_file", lambda p: read.append(Path(p)) or real(p))
    return read


def test_left_to_itself_the_check_reads_a_share_a_day_and_ends_within_the_month(
        second, monkeypatch):
    mirror = second.mirror
    _go(mirror, mirror.start)
    rows = _rows(second)
    assert len(rows) > 5
    second.cfg.mirror_verify_days = 3
    monkeypatch.setattr(mirror_mod, "SLICE_LEAST", 1)
    read = _counting_reads(monkeypatch)

    status = _go(mirror, lambda: mirror.verify(daily=True))
    first = len(read)
    assert 0 < first < len(rows), "the whole copy was read in one day"
    assert status["last"]["outcome"] == "slice" and not status["error"]
    assert mirror._meta(mirror._db(), "verify_cursor")
    assert not mirror.verify_due(), "the next share is a day off, not straight after"

    began = second.now[0]
    while mirror._meta(mirror._db(), "verify_cursor"):
        second.now[0] += 86400                      # the next evening
        assert second.now[0] - began < 3 * 86400, "the check ran over the three days it had"
        assert mirror.verify_due()
        status = _go(mirror, lambda: mirror.verify(daily=True))
    assert sorted(read) == sorted(set(read)) and len(read) == len(rows), \
        "every file read once over the days"
    assert status["last"]["outcome"] == "done" and status["last_verified"]
    assert not mirror.verify_due(), "a month from when it began, not straight away"
    second.now[0] = began + 3 * 86400
    assert mirror.verify_due()


def test_check_now_still_reads_the_whole_copy_at_once(second, monkeypatch):
    mirror = second.mirror
    _go(mirror, mirror.start)
    monkeypatch.setattr(mirror_mod, "SLICE_LEAST", 1)
    read = _counting_reads(monkeypatch)
    status = _go(mirror, mirror.verify)
    assert len(read) == len(_rows(second)) and status["last"]["outcome"] == "done"


def test_the_quick_look_finds_gone_and_changed_files_without_reading_them(
        second, monkeypatch):
    mirror = second.mirror
    _go(mirror, mirror.start)
    (second.disk / "misc/plain.png").unlink()
    changed = next(p for p in second.disk.rglob("*") if p.is_file()
                   and p.name != "plain.png" and not p.name.startswith((".", "NINAIVU")))
    changed.write_bytes(changed.read_bytes() + b"\0")
    monkeypatch.setattr(mirror_mod, "sha256_file", lambda p: pytest.fail(f"read {p}"))

    assert mirror._sweep(mirror._db(), second.disk) == (1, 1)
    owed = second.conn.execute("SELECT COUNT(*) FROM mirror_copies WHERE size=-1").fetchone()[0]
    gone = second.conn.execute("SELECT COUNT(*) FROM mirror_copies WHERE rel_path=?",
                               ("misc/plain.png",)).fetchone()[0]
    assert owed + (1 - gone) == 2, "both owed to the next run"
    assert mirror._sweep(mirror._db(), second.disk) == (0, 0), "and not counted twice"


def test_a_file_that_would_not_read_while_the_share_dropped_is_not_bad(second, monkeypatch):
    mirror = second.mirror
    _go(mirror, mirror.start)
    monkeypatch.setattr(mirror_mod, "READ_RETRY_WAIT", 0)
    real = mirror_mod.sha256_file
    failures = {"left": 2}

    def flaky(path):
        if failures["left"]:
            failures["left"] -= 1
            raise OSError(60, "Operation timed out")
        return real(path)

    monkeypatch.setattr(mirror_mod, "sha256_file", flaky)
    status = _go(mirror, mirror.verify)
    assert status["verify_bad"] == 0 and status["verify_missing"] == 0
    assert "intact" in status["message"]


def test_a_share_that_stays_away_stops_the_check_and_marks_nothing_bad(second, monkeypatch):
    mirror = second.mirror
    _go(mirror, mirror.start)
    monkeypatch.setattr(mirror_mod, "READ_RETRY_WAIT", 0)
    marker = second.disk / mirror_mod.MARKER
    held = marker.read_bytes()

    def away(_path):
        marker.unlink(missing_ok=True)
        raise OSError(60, "Operation timed out")

    monkeypatch.setattr(mirror_mod, "sha256_file", away)
    status = _go(mirror, mirror.verify)
    assert "no longer there" in status["error"]
    assert second.conn.execute("SELECT COUNT(*) FROM mirror_copies WHERE size=-1"
                               ).fetchone()[0] == 0, "a dropped share called files bad"
    marker.write_bytes(held)
    assert mirror.verify_due(), "retry even when the share dropped before file one"


def test_manual_verification_checks_a_previously_read_file(second, monkeypatch):
    mirror = second.mirror
    _go(mirror, mirror.start)
    second.cfg.mirror_verify_days = 3
    monkeypatch.setattr(mirror_mod, "SLICE_LEAST", 1)
    read = _counting_reads(monkeypatch)
    assert _go(mirror, lambda: mirror.verify(daily=True))["last"]["outcome"] == "slice"
    first = read[0]
    data = first.read_bytes()
    first.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    read.clear()
    result = _go(mirror, mirror.verify)
    assert first in read
    assert result["verify_bad"] == 1
    assert not result["verify_pending"]


def test_a_foreign_marker_does_not_replace_the_record(second):
    mirror = second.mirror
    _go(mirror, mirror.start)
    rows = _rows(second)
    marker = second.disk / mirror_mod.MARKER
    original = marker.read_bytes()
    marker.write_text('{"id":"other-copy"}')
    result = _go(mirror, mirror.verify)
    assert "changed" in result["error"]
    assert _rows(second) == rows
    assert marker.read_text() == '{"id":"other-copy"}'
    marker.write_bytes(original)
    assert _go(mirror, mirror.verify)["last"]["outcome"] == "done"


def test_empty_check_keeps_previous_result(second):
    mirror = second.mirror
    _go(mirror, mirror.start)
    _go(mirror, mirror.verify)
    conn = second.conn
    keys = ("last_verified", "verify_checked", "verify_bad", "verify_missing")
    before = [mirror._meta(conn, k) for k in keys]
    second.now[0] += 5
    conn.execute("DELETE FROM mirror_copies")
    conn.commit()
    assert _go(mirror, mirror.verify)["last"]["outcome"] == "nothing"
    assert [mirror._meta(conn, k) for k in keys] == before
