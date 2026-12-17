"""Background work shares one set of states and one table of retry rules (6.0).

``ninaivu/lifecycle.py`` names the six states (queued, running, paused,
interrupted, failed, completed), where each may go next, and each kind of
work's :class:`RetryRule`. These tests keep the modules that do the work
reading their numbers from that table, the task list behaving as its rule
says, and the status strip and the console's job list speaking its words.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from ninaivu import lifecycle
from ninaivu.engine import tasks


def test_every_state_has_somewhere_to_go_but_completed_only_back_to_the_queue():
    assert set(lifecycle.TRANSITIONS) == set(lifecycle.STATES)
    for state, after in lifecycle.TRANSITIONS.items():
        assert after <= set(lifecycle.STATES), state
        assert state not in after, f"{state} to itself is not a move"
    assert lifecycle.TRANSITIONS[lifecycle.COMPLETED] == {lifecycle.QUEUED}
    # Nothing comes back from an interruption but by being queued again.
    assert lifecycle.TRANSITIONS[lifecycle.INTERRUPTED] == {lifecycle.QUEUED}


@pytest.mark.parametrize("before, after", [
    (lifecycle.QUEUED, lifecycle.FAILED), (lifecycle.INTERRUPTED, lifecycle.RUNNING),
    (lifecycle.FAILED, lifecycle.RUNNING), (lifecycle.COMPLETED, lifecycle.RUNNING),
])
def test_a_move_the_table_does_not_allow_is_refused(before, after):
    with pytest.raises(ValueError):
        lifecycle.move(before, after)


def test_every_rule_is_whole():
    for name, rule in lifecycle.RULES.items():
        assert rule.attempts >= 0 and rule.retry_after >= 0, name
        assert not rule.retry_most or rule.retry_most > rule.retry_after, name
        assert rule.why, f"{name} has no reason written down"


def test_the_modules_read_their_numbers_from_the_table():
    from ninaivu.archive import scanner
    from ninaivu.cloud import engine as cloud_engine, offsite, store
    from ninaivu.mugil import courier
    from ninaivu.storage import backup, mirror
    rules = lifecycle.RULES
    assert tasks.MAX_ATTEMPTS == rules["tasks"].attempts == 2
    assert tasks.RETRY_FAILED_DAYS * lifecycle.DAY == rules["tasks"].failed_again_after
    assert mirror.RETRY_AFTER == rules["second_copy"].retry_after
    assert offsite.RETRY_AFTER == rules["offsite"].retry_after
    assert courier.RETRY_AFTER == rules["secondary"].retry_after
    assert (backup.RETRY_FIRST, backup.RETRY_MOST) == (rules["backup_bundle"].retry_after,
                                                       rules["backup_bundle"].retry_most)
    assert store.MAX_ATTEMPTS == rules["cloud_upload"].attempts
    assert (cloud_engine.BACKOFF_START, cloud_engine.BACKOFF_MAX) == (
        rules["cloud_upload"].retry_after, rules["cloud_upload"].retry_most)
    # The tests' own conftest sets the archive's pause to nothing; read the source.
    source = Path(scanner.__file__).read_text(encoding="utf-8")
    assert 'RETRY_PAUSE_SECONDS = int(lifecycle.RULES["import_file"].retry_after)' in source


def test_a_doubling_wait_doubles_up_to_its_most():
    bundle = lifecycle.RULES["backup_bundle"]
    assert [bundle.wait(n) for n in (1, 2, 3)] == [3600.0, 7200.0, 14400.0]
    assert bundle.wait(50) == bundle.retry_most
    assert lifecycle.RULES["second_copy"].wait(9) == lifecycle.HOUR


def test_a_rule_with_no_limit_never_gives_up():
    assert lifecycle.RULES["second_copy"].after_failure(1000) == lifecycle.QUEUED


# -- the task list keeps its rule ----------------------------------------------

@pytest.fixture()
def store(tmp_path):
    out = tasks.TaskStore(tmp_path / "engine.db")
    yield out
    out.close()


def _state(store, task_id):
    return store._conn.execute("SELECT state, attempts FROM tasks WHERE id=?",
                               (task_id,)).fetchone()


def test_a_task_is_set_aside_after_its_attempts(store):
    store.add("faces", "/lib", 1, [(7, 0.0)])
    (task_id, _kind, _item, attempts), = store.claim(["faces"], "/lib", 5, owner="a")
    assert store.failed(task_id, "decoder", attempts) is False
    assert _state(store, task_id)[0] == lifecycle.QUEUED
    (task_id, _kind, _item, attempts), = store.claim(["faces"], "/lib", 5, owner="a")
    assert attempts == lifecycle.RULES["tasks"].attempts
    assert store.failed(task_id, "decoder", attempts) is True
    assert _state(store, task_id)[0] == lifecycle.FAILED


def test_an_interruption_is_not_charged(store):
    store.add("faces", "/lib", 1, [(7, 0.0)])
    (task_id, *_), = store.claim(["faces"], "/lib", 5, owner="gone")
    assert _state(store, task_id) == (lifecycle.RUNNING, 1)
    assert store.recover() == 1
    state, attempts = _state(store, task_id)
    assert state == lifecycle.QUEUED
    assert attempts == lifecycle.RULES["tasks"].after_interruption(1) == 0


def test_a_task_set_aside_is_tried_again_after_its_rule_says(store):
    rule = lifecycle.RULES["tasks"]
    store.add("faces", "/lib", 1, [(7, 0.0)])
    for _ in range(rule.attempts):
        (task_id, _k, _i, attempts), = store.claim(["faces"], "/lib", 5, owner="a")
        store.failed(task_id, "x", attempts)
    assert _state(store, task_id)[0] == lifecycle.FAILED
    long_ago = time.time() - rule.failed_again_after - 60
    assert rule.due_again(long_ago, time.time())
    store._conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (long_ago, task_id))
    store.prune("faces", 1, keep=[7], root="/lib")
    assert _state(store, task_id) == (lifecycle.QUEUED, 0)


# -- the strip and the job list speak the same words ---------------------------

def test_a_strip_row_says_running_or_paused(app):
    from ninaivu.server import activity
    scanner = app.config["MV_SCANNER"]
    scanner.progress.update(status="indexing", total=10, processed=4, started_at=1.0, ended_at=0.0)
    job = {j["id"]: j for j in activity.running(app.config["MV_SERVICES"])}["indexing"]
    assert job["state"] == lifecycle.RUNNING and job["paused"] is False
    scanner.progress.update(status="paused")
    job = {j["id"]: j for j in activity.running(app.config["MV_SERVICES"])}["indexing"]
    assert job["state"] == lifecycle.PAUSED and job["paused"] is True


def test_every_job_list_row_has_a_lifecycle_state(as_admin):
    from ninaivu.server import job_status
    job_status._cache.update(at=0.0, rows=None)
    rows = as_admin.get("/api/admin/jobs").get_json()["jobs"]
    assert rows
    for row in rows:
        assert row["lifecycle"] == job_status.LIFECYCLE[row["state"]]
        assert row["lifecycle"] is None or row["lifecycle"] in lifecycle.STATES


def test_the_documentation_prints_every_rule():
    text = (Path(__file__).resolve().parents[1] / "docs" / "development"
            / "background-work.md").read_text(encoding="utf-8")
    for name in lifecycle.RULES:
        assert f"`{name}`" in text, name
    for state in lifecycle.STATES:
        assert f"`{state}`" in text, state
