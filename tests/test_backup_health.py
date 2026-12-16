"""Backup health (ninaivu/copies/health.py): each place a copy is kept, apart;
uploaded, verified and recovered told apart; the gaps against the policy;
the pace, the ETA and stalled copies; a warning before a delete; and totals
that add up on a library with moved, changed, duplicated and unavailable
photographs."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from ninaivu.cloud import store
from ninaivu.cloud.offsite import SCHEMA as OFFSITE_SCHEMA
from ninaivu.copies import health, ledger
from ninaivu.storage import fingerprints
from ninaivu.storage.mirror import SCHEMA as MIRROR_SCHEMA

DAY = 86400.0


def _status(name, *, on=True, problems=(), running=False, last_finished=0.0, automatic=True,
            error="", **detail):
    return {"name": name, "kind": "folder", "on": on, "problems": list(problems),
            "running": running, "last_finished": last_finished, "error": error,
            "schedule": {"automatic": automatic}, "detail": detail, "ledger": {}}


@pytest.fixture()
def lib(scanned):
    """The test library, fingerprinted: 15 files, of which shot0_copy.jpg has
    the same bytes as shot0.jpg, so 14 photographs."""
    cfg, conn, _ = scanned
    for root in cfg.roots:
        fingerprints.fill(conn, root)
    conn.executescript(MIRROR_SCHEMA)
    conn.executescript(OFFSITE_SCHEMA)
    store.init_schema(conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT a.id, a.root, a.rel_path, a.size, a.mtime, l.fingerprint AS fp FROM assets a "
        "JOIN locations l ON l.asset_id = a.id AND l.place = 'library' "
        "WHERE a.trashed = 0 AND l.fingerprint IS NOT NULL ORDER BY a.id")]
    by_name = {r["rel_path"].rsplit("/", 1)[-1]: r for r in rows}
    health._seen.clear()
    return SimpleNamespace(cfg=cfg, conn=conn, rows=rows, by=by_name,
                           photographs=len({r["fp"] for r in rows}))


def _keep(conn, destination, rows, *, state=ledger.VERIFIED, at=None):
    at = time.time() if at is None else at
    for row in rows:
        conn.execute("INSERT OR REPLACE INTO copies(fingerprint, destination, state, verified_at, "
                     "size) VALUES (?,?,?,?,?)", (row["fp"], destination, state, at, row["size"]))
    conn.commit()


def _page(lib, statuses=(), **kw):
    return health.report(lib.conn, lib.cfg.roots, list(statuses), state_dir=lib.cfg.state_dir,
                         **kw)


def _place(page, name):
    return next(p for p in page["places"] if p["name"] == name)


# -- the totals add up ---------------------------------------------------------------

def test_a_duplicated_photograph_is_one_photograph_with_two_files(lib):
    page = _page(lib)
    library = page["places"][0]
    assert library["name"] == "library"
    assert lib.photographs == len(lib.rows) - 1
    assert library["photographs"] == lib.photographs
    assert library["files"] == len(lib.rows)
    assert library["duplicate_files"] == 1
    assert page["reconciles"]


def test_the_totals_reconcile_with_moved_changed_duplicated_and_unavailable(lib):
    conn, by = lib.conn, lib.by
    now = time.time()
    # Kept on the second disk: everything but two; on Drive, a few.
    everything = list(lib.rows)
    mirror_rows = [r for r in everything if r["rel_path"].rsplit("/", 1)[-1]
                   not in ("plain.png", "beach3.jpg")]
    _keep(conn, "mirror", mirror_rows)
    _keep(conn, "drive", [by["shot1.jpg"], by["shot2.jpg"], by["shot0.jpg"]], state=ledger.KEPT)
    # A copy whose record went: unconfirmed, held nowhere.
    _keep(conn, "offsite", [by["beach3.jpg"]], state=ledger.UNCONFIRMED)

    # Moved: shot1 goes to another folder. The ledger is by fingerprint, so
    # it is still kept where it was.
    shot1 = by["shot1.jpg"]
    conn.execute("UPDATE assets SET rel_path = ? WHERE id = ?",
                 ("moved/shot1.jpg", shot1["id"]))
    # Changed: shot2 was edited. Its fingerprint is of the old bytes, so it is
    # not a fingerprinted photograph any more, and its old copies say nothing.
    shot2 = by["shot2.jpg"]
    conn.execute("UPDATE assets SET size = size + 10, mtime = mtime + 5 WHERE id = ?",
                 (shot2["id"],))
    conn.commit()

    present = []                                        # the library drive is unplugged
    page = _page(lib, [_status("mirror"), _status("drive"), _status("offsite"),
                       _status("secondary", on=False)], now=now, present=present)
    library = page["places"][0]
    fingerprinted = lib.photographs - 1                 # shot2 changed
    assert library["photographs"] == lib.photographs
    assert library["unfingerprinted"] == 1
    assert page["fingerprinted"] == fingerprinted
    assert library["unavailable"] == fingerprinted      # every photograph is out of reach

    mirror = _place(page, "mirror")["coverage"]
    drive = _place(page, "drive")["coverage"]
    offsite = _place(page, "offsite")["coverage"]
    # shot2's old copy on the disk no longer counts; plain and beach3 never went.
    assert mirror["kept"] == fingerprinted - 2
    assert drive["kept"] == 2                           # shot1 (moved) and shot0
    assert offsite["kept"] == 0                         # unconfirmed is not kept
    for place in page["places"][1:]:
        cov = place["coverage"]
        assert cov["kept"] + cov["owed"] == fingerprinted, place["name"]
        assert cov["kept_bytes"] + cov["owed_bytes"] == page["places"][0]["bytes"] \
            - library["unfingerprinted_bytes"]
    assert sum(page["copies"].values()) == fingerprinted
    assert page["copies"] == {"0": 2, "1": fingerprinted - 4, "2+": 2}
    assert page["gaps"]["none"] == 2 and page["gaps"]["one"] == fingerprinted - 4
    assert page["gaps"]["below_policy"] == fingerprinted - 2
    assert page["reconciles"] and all(page["checks"].values())


def test_a_library_drive_that_is_connected_is_not_unavailable(lib):
    page = _page(lib, present=lib.cfg.roots)
    assert page["places"][0]["unavailable"] == 0


# -- uploaded, verified, recovered ----------------------------------------------------

def test_uploaded_verified_and_recovered_are_told_apart(lib):
    now = time.time()
    _keep(lib.conn, "mirror", lib.rows, at=now - DAY)
    _keep(lib.conn, "drive", lib.rows, at=now - DAY)
    history = [{"ended_at": now - 2 * DAY, "copies": [
        {"name": "mirror", "status": "passed", "checked": 5, "passed": 5, "failed": 0,
         "files": [{"path": "a.jpg", "ok": True, "checked": "fingerprint",
                    "fingerprint": "blake3:00"}]},
        {"name": "drive", "status": "off"}]}]
    page = _page(lib, [_status("mirror", last_verified=now - DAY), _status("drive")],
                 history=history, drill_every_days=7, now=now)
    mirror = _place(page, "mirror")["evidence"]
    assert mirror["uploaded"]["count"] == lib.photographs
    assert mirror["verified"]["state"] == "known"
    assert mirror["verified"]["count"] == lib.photographs
    assert mirror["recovered"]["state"] == "known"
    assert mirror["recovered"]["passed"] == 5
    assert mirror["recovered"]["files"][0]["fingerprint"] == "blake3:00"
    drive = _place(page, "drive")["evidence"]
    # Drive took the uploads but never compared contents, and no drill
    # restored from it: neither is claimed.
    assert drive["uploaded"]["count"] == lib.photographs
    assert drive["verified"]["state"] == "unknown"
    assert drive["verified"]["why"] == "not_checked_there"
    assert drive["recovered"]["state"] == "none"


def test_old_evidence_is_unknown(lib):
    now = time.time()
    _keep(lib.conn, "mirror", lib.rows, at=now - (health.STALE_DAYS + 5) * DAY)
    history = [{"ended_at": now - 40 * DAY, "copies": [
        {"name": "mirror", "status": "passed", "checked": 5, "passed": 5}]}]
    page = _page(lib, [_status("mirror")], history=history, drill_every_days=7, now=now)
    evidence = _place(page, "mirror")["evidence"]
    assert evidence["uploaded"]["state"] == "known"
    assert evidence["verified"]["state"] == "unknown"
    assert evidence["verified"]["stale"] == lib.photographs
    assert evidence["recovered"]["state"] == "unknown"
    assert evidence["recovered"]["why"] == "stale"


def test_a_copy_that_cannot_be_reached_is_unknown_not_good(lib):
    now = time.time()
    _keep(lib.conn, "mirror", lib.rows, at=now)
    history = [{"ended_at": now - DAY, "copies": [
        {"name": "mirror", "status": "passed", "checked": 5, "passed": 5}]}]
    page = _page(lib, [_status("mirror", problems=["The disk is not plugged in."])],
                 history=history, drill_every_days=7, now=now)
    place = _place(page, "mirror")
    assert place["contact"]["state"] == "unavailable"
    assert place["evidence"]["verified"]["state"] == "unknown"
    assert place["evidence"]["recovered"]["state"] == "unknown"
    # What it was last known to keep is still shown.
    assert place["coverage"]["kept"] == lib.photographs


def test_a_failed_drill_is_known_and_said(lib):
    now = time.time()
    history = [{"ended_at": now - DAY, "copies": [
        {"name": "offsite", "status": "failed", "checked": 3, "passed": 2, "failed": 1}]}]
    page = _page(lib, [_status("offsite")], history=history, drill_every_days=7, now=now)
    recovered = _place(page, "offsite")["evidence"]["recovered"]
    assert recovered["state"] == "known" and recovered["status"] == "failed"
    assert recovered["failed"] == 1


# -- the pace, the ETA and stalled copies ------------------------------------------------

def test_the_pace_leaves_out_the_time_between_runs():
    # Two runs a day apart, each 10 files of 1 MB, one every 10 seconds.
    run = [(1000.0 + 10 * i, 1_000_000) for i in range(10)]
    later = [(1000.0 + DAY + 10 * i, 1_000_000) for i in range(10)]
    speed = health.pace(run + later)
    # 18 MB (the first file of each run left out) over 180 seconds.
    assert speed == pytest.approx(100_000)
    assert health.pace(run[:1]) is None
    assert health.pace([]) is None


def test_the_eta_comes_from_the_destinations_own_record(lib):
    conn = lib.conn
    now = time.time()
    done = lib.rows[:4]
    for number, row in enumerate(done):
        conn.execute("INSERT INTO mirror_copies(root, rel_path, size, mtime, sha256, copied_at) "
                     "VALUES (?,?,?,?,?,?)", (row["root"], row["rel_path"], 1_000_000,
                                             row["mtime"], "x", now - 3600 + 60 * number))
    conn.commit()
    _keep(conn, "mirror", done)
    page = _page(lib, [_status("mirror", last_finished=now - 3000)], now=now)
    move = _place(page, "mirror")["transfer"]
    # 3 MB in 180 seconds.
    assert move["pace_bytes_per_s"] == pytest.approx(1_000_000 * 3 / 180, rel=0.01)
    # shot0_copy.jpg is the same photograph as shot0.jpg: the scan may put both among these four.
    assert move["owed"] == lib.photographs - len({row["fp"] for row in done})
    assert move["eta_seconds"] == int(move["owed_bytes"] / move["pace_bytes_per_s"])
    assert not move["stalled"]


def test_a_run_that_records_nothing_for_an_hour_is_stalled():
    got = health.stalled(running=True, automatic=True, owed=5, last_transfer=0.0,
                         running_since=1000.0, last_success=0.0, now=1000.0 + 3700)
    assert got["stalled"] and got["why"] == "no_progress"
    got = health.stalled(running=True, automatic=True, owed=5, last_transfer=1000.0 + 3000,
                         running_since=1000.0, last_success=0.0, now=1000.0 + 3700)
    assert not got["stalled"]


def test_an_automatic_copy_with_nothing_confirmed_for_days_is_stalled():
    now = 10 * DAY
    got = health.stalled(running=False, automatic=True, owed=5, last_transfer=now - 4 * DAY,
                         running_since=None, last_success=now - 4 * DAY, now=now)
    assert got["stalled"] and got["why"] == "overdue"
    # Nothing owed, or only run when asked: not stalled.
    assert not health.stalled(running=False, automatic=True, owed=0, last_transfer=0,
                              running_since=None, last_success=0, now=now)["stalled"]
    assert not health.stalled(running=False, automatic=False, owed=5, last_transfer=1,
                              running_since=None, last_success=1, now=now)["stalled"]


def test_a_run_seen_under_way_is_remembered(lib):
    now = time.time()
    status = _status("mirror", running=True)
    health.transfer(lib.conn, "mirror", status, 10, 1, now=now, state_dir=lib.cfg.state_dir)
    move = health.transfer(lib.conn, "mirror", status, 10, 1, now=now + 3700,
                           state_dir=lib.cfg.state_dir)
    assert move["stalled"] and move["stalled_why"] == "no_progress"


def test_a_stalled_copy_is_told_once_in_counts_only(lib):
    told = []
    page = {"at": 100 * DAY, "places": [
        {"name": "library"},
        {"name": "mirror", "transfer": {"stalled": True, "stalled_why": "overdue",
                                        "stalled_since": 95 * DAY, "owed": 12}},
        {"name": "drive", "transfer": {"stalled": False}}]}
    names = health.tell_if_stalled(page, lambda *a: told.append(a))
    assert names == ["mirror"]
    event, summary, detail = told[0]
    assert event == health.EVENT
    assert "12 photographs owed" in detail and "5 days" in detail
    assert "/" not in detail.replace("The console's Health page", "")


def test_trouble_retried_is_said(lib):
    page = _page(lib, [_status("offsite", error="could not be reached", last_attempt=50.0)])
    move = _place(page, "offsite")["transfer"]
    assert move["retrying"] and move["last_attempt"] == 50.0


# -- the policy and deletes ---------------------------------------------------------------

def test_the_policy_is_the_households_within_bounds():
    assert health.policy(SimpleNamespace()) == health.DEFAULT_POLICY
    assert health.policy(SimpleNamespace(backup_policy_copies=9)) == 4
    assert health.policy(SimpleNamespace(backup_policy_copies=0)) == 1
    assert health.policy(SimpleNamespace(backup_policy_copies="x")) == health.DEFAULT_POLICY


def test_the_gap_lists_name_the_places_that_keep_each(lib):
    by = lib.by
    _keep(lib.conn, "mirror", [by["shot1.jpg"], by["shot2.jpg"]])
    _keep(lib.conn, "drive", [by["shot2.jpg"]])
    one = health.gap_items(lib.conn, lib.cfg.roots, copies=1)
    assert one["total"] == 1 and one["items"][0]["places"] == ["mirror"]
    none = health.gap_items(lib.conn, lib.cfg.roots, copies=0)
    assert none["total"] == lib.photographs - 2
    # A photograph with two files is listed once.
    names = [i["path"].rsplit("/", 1)[-1] for i in none["items"]]
    assert not {"shot0.jpg", "shot0_copy.jpg"} <= set(names)


def test_deleting_from_the_second_copy_warns_when_the_policy_breaks(lib):
    by = lib.by
    _keep(lib.conn, "mirror", [by["shot1.jpg"], by["shot2.jpg"], by["shot3.jpg"]])
    _keep(lib.conn, "drive", [by["shot2.jpg"], by["shot3.jpg"]])
    _keep(lib.conn, "offsite", [by["shot3.jpg"]])
    files = [(by[n]["root"], by[n]["rel_path"]) for n in ("shot1.jpg", "shot2.jpg", "shot3.jpg")]
    got = health.before_delete(lib.conn, lib.cfg.roots, wanted=2, destination="mirror",
                               files=files)
    assert got["photographs"] == 3
    assert got["no_copy"] == 1          # shot1: the disk was its only copy
    assert got["one_copy"] == 1         # shot2: Drive alone
    assert got["below_policy"] == 2     # shot3 keeps Drive and off-site


def test_binning_a_photograph_warns_only_when_it_is_the_last_file(lib):
    by = lib.by
    _keep(lib.conn, "mirror", [by["shot1.jpg"]])
    got = health.before_delete(lib.conn, lib.cfg.roots, wanted=2,
                               asset_ids=[by["shot0.jpg"]["id"], by["shot1.jpg"]["id"],
                                          by["shot4.jpg"]["id"]])
    # shot0 has another file with its bytes (shot0_copy), so it is not counted.
    assert got["photographs"] == 2
    assert got["no_copy"] == 1 and got["one_copy"] == 1 and got["below_policy"] == 2
    both = health.before_delete(lib.conn, lib.cfg.roots, wanted=2,
                                asset_ids=[by["shot0.jpg"]["id"], by["shot0_copy.jpg"]["id"]])
    assert both["photographs"] == 1 and both["no_copy"] == 1


# -- the console ------------------------------------------------------------------------

def test_the_console_reads_the_page(as_admin):
    answer = as_admin.get("/api/admin/backup-health")
    assert answer.status_code == 200, answer.get_json()
    data = answer.get_json()
    assert [p["name"] for p in data["places"]] == list(health.PLACES)
    assert data["policy"] == 2 and data["reconciles"]
    gaps = as_admin.get("/api/admin/backup-health/gaps?copies=0&limit=5").get_json()
    assert gaps["total"] >= 0 and len(gaps["items"]) <= 5
    assert as_admin.get("/api/admin/backup-health/gaps?copies=3").status_code == 400
    warned = as_admin.post("/api/admin/backup-health/before-delete",
                           json={"asset_ids": [1, 2]})
    assert warned.status_code == 200 and "below_policy" in warned.get_json()
    assert as_admin.post("/api/admin/backup-health/before-delete",
                         json={"asset_ids": ["x"]}).status_code == 400
    assert as_admin.post("/api/admin/backup-health/before-delete",
                         json={"second_copy": ["2023/a.jpg"]}).status_code == 200


def test_the_page_is_the_administrators(as_family, anon):
    for client in (as_family, anon):
        assert client.get("/api/admin/backup-health").status_code in (401, 403)
        assert client.get("/api/admin/backup-health/gaps").status_code in (401, 403)
        assert client.post("/api/admin/backup-health/before-delete",
                           json={}).status_code in (401, 403)


def test_the_page_writes_nothing(app, as_admin):
    services = app.config["MV_SERVICES"]
    from ninaivu.storage import db
    conn = db.connect(services.cfg.db_path)
    before = conn.total_changes
    as_admin.get("/api/admin/backup-health")
    assert db.connect(services.cfg.db_path).total_changes == before


def test_the_routes_are_in_the_manifest():
    from pathlib import Path
    text = (Path(__file__).parent / "data" / "route_manifest.txt").read_text(encoding="utf-8")
    for rule, writes in (("/api/admin/backup-health", "reads"),
                         ("/api/admin/backup-health/gaps", "reads"),
                         ("/api/admin/backup-health/before-delete", "writes")):
        line = next(li for li in text.splitlines() if f"| {rule} |" in li)
        assert "| admin |" in line and f"| {writes} |" in line


# -- the notifications ---------------------------------------------------------------------

def test_the_new_events_are_offered():
    from ninaivu.utils import notify
    for event in ("second_copy", "offsite_failed", "copies_stalled"):
        assert event in notify.EVENTS


def test_the_second_copy_tells_when_it_stops(scanned, tmp_path):
    from ninaivu.storage import db
    from ninaivu.storage.mirror import Mirror
    cfg, _, _ = scanned
    cfg.mirror_enabled = True
    cfg.mirror_dir = str(tmp_path / "gone-disk")
    told = []
    mirror = Mirror(cfg, lambda: db.connect(cfg.db_path))
    mirror.notify = lambda *a: told.append(a)
    mirror._tell("The second copy stopped", "3 files were copied")       # noqa: SLF001
    assert told == [("second_copy", "The second copy stopped", "3 files were copied")]
    mirror.notify = lambda *a: 1 / 0
    mirror._tell("x", "y")                                               # noqa: SLF001  never raises


def test_the_offsite_copy_tells_when_it_stops(scanned):
    from ninaivu.cloud.offsite import Offsite
    from ninaivu.storage import db
    cfg, _, _ = scanned
    told = []
    offsite = Offsite(cfg, lambda: db.connect(cfg.db_path))
    offsite.notify = lambda *a: told.append(a)
    offsite._tell("The off-site copy stopped", "2 files")                 # noqa: SLF001
    assert told == [("offsite_failed", "The off-site copy stopped", "2 files")]


def test_the_engines_are_given_somewhere_to_tell(app):
    services = app.config["MV_SERVICES"]
    assert services.mirror.notify is not None
    assert services.offsite.notify is not None
