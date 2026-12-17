"""One write-then-rename, synced, for files a power cut must not empty (audit C-24)."""

from __future__ import annotations

import os

import pytest

from ninaivu.utils import files


def test_it_replaces_whole(tmp_path):
    target = tmp_path / "applied.json"
    target.write_text("old", encoding="utf-8")
    files.atomic_write(target, "new")
    assert target.read_text(encoding="utf-8") == "new"
    files.atomic_write(target, b"\x00bytes")
    assert target.read_bytes() == b"\x00bytes"
    assert [p.name for p in tmp_path.iterdir()] == ["applied.json"]


def test_a_failed_write_leaves_the_old_file_and_no_part(tmp_path, monkeypatch):
    target = tmp_path / "applied.json"
    target.write_text("old", encoding="utf-8")

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError):
        files.atomic_write(target, "new")
    assert target.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["applied.json"]


def test_the_file_and_its_folder_are_synced(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd)))
    files.atomic_write(tmp_path / "x.json", "{}")
    assert len(synced) == (1 if os.name == "nt" else 2)


@pytest.mark.parametrize("failures, attempts", [(1, 2), (10, 5)])
def test_windows_replace_retries_are_bounded(tmp_path, monkeypatch, failures, attempts):
    target = tmp_path / "censuses.json"
    target.write_bytes(b"old")
    replace = os.replace
    calls = []

    def locked(src, dst):
        calls.append(src)
        assert dst.read_bytes() == b"old"
        assert src.read_bytes() == b"new"
        if len(calls) <= failures:
            error = PermissionError("in use")
            error.winerror = 5
            raise error
        replace(src, dst)

    monkeypatch.setattr(os, "replace", locked)
    monkeypatch.setattr(files.time, "sleep", lambda _: None)
    if failures >= attempts:
        with pytest.raises(PermissionError):
            files.atomic_write(target, b"new")
        assert target.read_bytes() == b"old"
    else:
        files.atomic_write(target, b"new")
        assert target.read_bytes() == b"new"
    assert len(calls) == attempts
    assert list(tmp_path.iterdir()) == [target]
