import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class PageClient(FlaskClient):
    """The test client as the family app's own fetch: every request carries
    ``X-Requested-With``, the header the page's helpers send and the one
    ``_refuse_cross_origin_writes`` asks of a multipart or raw body that
    names no ``Sec-Fetch-Site`` and no ``Origin`` (ninaivu/__init__.py). The
    test client sends neither, as an old browser's cross-origin form would
    not, so without this every upload test would read as that form. A test
    that *is* about that form builds a plain ``FlaskClient`` and sends no
    header at all (tests/test_audit_2026_10_10_web.py); a header a test
    passes itself still wins, as ``environ_overrides`` are applied last."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.environ_base.setdefault("HTTP_X_REQUESTED_WITH", "fetch")


# Set on Flask itself, not on the ``app`` fixture: some seventy test files
# build their own apps with create_app or create_home_app, and every one of
# their clients is the page too.
Flask.test_client_class = PageClient


# Passwords in tests are hashed at the old, lighter profile (p=1): some two
# thousand tests make three profiles each, and at the real one (p=5, audit
# F7) that alone added minutes to a run. tests/test_audit_2026_11_25.py puts
# the real profile back for the tests of hashing itself.
from ninaivu.server import auth as _auth  # noqa: E402

_auth._SCRYPT = dict(_auth.PASSWORD_PROFILE, p=1)


def _real_models_root() -> Path:
    from ninaivu.media import model_catalog
    return model_catalog.models_root()


#: Where this machine's own models are, read before any test can move it.
_REAL_MODELS_ROOT = _real_models_root()


@pytest.fixture(autouse=True)
def _models_stay_off_this_machine(request, tmp_path: Path):
    """No test may reach the developer's own AI model folder.

    Every model resolves through ``model_catalog.models_root()``, which
    defaults to the ``.ai-models`` folder beside the application — and on a
    machine that has been running Ninaivu, that folder has the real models in
    it. The suite then quietly started loading a 77 MB orientation model and
    running inference on every fixture photograph, which took the full run
    from twelve minutes to over forty and made it depend on what happened to
    be on disk. An empty folder per test is what the suite always assumed it
    had, back when these models lived in the state directory.

    Tests that are *about* the model folder configure it themselves.
    """
    from ninaivu.media import model_catalog

    before = model_catalog._root
    if request.node.get_closest_marker("real_models"):
        # It means the ones on this machine, named outright: a test before it
        # could leave its own empty folder configured, and the models the
        # skip found at collection were then "not there".
        model_catalog.configure(_REAL_MODELS_ROOT)
        yield
        model_catalog.configure(before)
        return
    model_catalog.configure(tmp_path / "ai-models")
    yield
    model_catalog.configure(before)


@pytest.fixture(autouse=True)
def _feature_models_are_here(monkeypatch):
    """The features that follow their model (server/features.py) are tested
    with stub model hosts, so the model each needs is taken as downloaded.
    The on-device engine as a whole ("any") is still asked for real: with no
    model in a test's folder it stays off, as on a new install, unless a test
    says otherwise. tests/test_fewer_switches.py tests the gate itself."""
    from ninaivu.server import features
    real = features._why_not
    monkeypatch.setattr(features, "_why_not", lambda need: real(need) if need == "any" else None)
    features.forget()
    yield
    features.forget()


@pytest.fixture(autouse=True)
def _a_turn_reads_the_same_every_way(monkeypatch, request):
    """The straightening tests hand the survey a model that always says the
    same turn, which no real photograph does when shown turned each way
    (orientnet.agrees_all_ways): taken as agreeing. The check itself is
    tested with a model that turns with the picture (test_straighten_faster)."""
    if request.node.get_closest_marker("real_agreement"):
        return
    from ninaivu.media import orientnet
    monkeypatch.setattr(orientnet, "agrees_all_ways", lambda img, rotation, models_dir=None: True)


@pytest.fixture(autouse=True)
def _sign_in_limits_start_empty():
    """Rate limits and PIN lockouts are process-wide; one test's guesses must
    not pause the next test's profile."""
    from ninaivu.api import accounts_api
    accounts_api._ATTEMPTS.clear()
    accounts_api._LOCKOUTS.clear()
    yield
    accounts_api._ATTEMPTS.clear()
    accounts_api._LOCKOUTS.clear()


@pytest.fixture(autouse=True)
def _archive_media_floor():
    """Reset the engine's size floor around every test.

    ``MIN_MEDIA_BYTES`` is a module global that ``archive.configure()`` writes,
    so one test setting it leaked into every test that ran afterwards — the
    engine suite passed only when something else happened to run first and set
    it to 0. Tests that are *about* the floor set it themselves.
    """
    from ninaivu.archive import scanner as archive_scanner
    from ninaivu.archive.pacing import SystemConditions

    before = archive_scanner.MIN_MEDIA_BYTES
    pause = archive_scanner.RETRY_PAUSE_SECONDS
    real_pacer = archive_scanner.ArchivePacer
    archive_scanner.MIN_MEDIA_BYTES = 0
    # The pause before a run's second try at files that failed for a passing
    # reason is for real drives; a test would only wait it out.
    archive_scanner.RETRY_PAUSE_SECONDS = 0

    # The pacer parks a copy while the machine is too hot or the battery too
    # low, read from the real sensors — so a job a test started on a laptop at
    # 10 % waited for the charger until pytest's timeout cut the whole run
    # short. A job that is not handed a pacer gets one that sees a machine on
    # mains, at rest, and never sleeps; the tests about pacing hand in their
    # own readings and sleeper, which are kept.
    class _CalmPacer(real_pacer):
        def __init__(self, reader=None, sleeper=None, sample_interval=5.0):
            super().__init__(reader or (lambda: SystemConditions()),
                             sleeper or (lambda _seconds: None), sample_interval)

    archive_scanner.ArchivePacer = _CalmPacer
    yield
    archive_scanner.MIN_MEDIA_BYTES = before
    archive_scanner.RETRY_PAUSE_SECONDS = pause
    archive_scanner.ArchivePacer = real_pacer


@pytest.fixture(autouse=True)
def _extensions_are_found_afresh(monkeypatch):
    """Each test finds the extensions for itself.

    ``extensions.discover`` keeps what it found for the life of the process.
    The fixtures that plant a stand-in extension (test_extensions.py) or switch
    Gemini on refreshed it while their environment variable was still set, so
    the stand-in stayed found for every test after them, and a test's result
    could depend on which ran before it.
    """
    from ninaivu import extensions
    monkeypatch.setattr(extensions, "_discovered", None)


@pytest.fixture(autouse=True)
def _databases_close_after_each_test():
    """Close the connections this thread opened during the test.

    ``db.connect`` keeps one connection per database per thread, for the life
    of the thread. In the server that is a handful; in the suite the main
    thread opens a new library in a fresh ``tmp_path`` for almost every test
    and never let any of them go, so the run grew by about a megabyte a test
    and the Basic-tier job, which runs it in 2 GB, was killed two thirds of
    the way through. The next ``connect`` opens a fresh one.
    """
    yield
    from ninaivu.storage import db
    db.close_all()


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    """A small library with distinct folders, so scope can be tested."""
    root = tmp_path / "lib"
    base = datetime(2023, 5, 12, 10, 30)

    for i in range(6):
        when = base + timedelta(days=i * 30)
        folder = root / when.strftime("%Y/%m/%d")
        folder.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", (400 + i * 20, 300), (20 * i, 90, 200 - 10 * i))
        exif = img.getexif()
        exif[0x9003] = when.strftime("%Y:%m:%d %H:%M:%S")
        exif[0x0110] = "TestCam"
        exif[0x010F] = "Acme"
        img.save(folder / f"shot{i}.jpg", "JPEG", exif=exif)

    # A folder an admin would plausibly want hidden.
    private = root / "private"
    private.mkdir(parents=True, exist_ok=True)
    for i in range(3):
        Image.new("RGB", (300, 200), (200, 30 * i, 10)).save(private / f"secret{i}.jpg")

    # A folder to scope a guest to.
    shared = root / "shared/holiday"
    shared.mkdir(parents=True, exist_ok=True)
    for i in range(4):
        Image.new("RGB", (320, 240), (10, 200, 30 * i)).save(shared / f"beach{i}.jpg")

    loose = root / "misc"
    loose.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (200, 200), (10, 10, 10)).save(loose / "plain.png")

    shutil.copy(root / "2023/05/12/shot0.jpg", root / "2023/05/12/shot0_copy.jpg")
    (root / "notes.txt").write_text("not media")
    return root


@pytest.fixture()
def cfg(tmp_path: Path, library: Path):
    from ninaivu.server.config import Config

    config = Config()
    config.state_dir = tmp_path / "state"
    config.roots = [str(library)]
    config.active_root = str(library)
    config.ai_enabled = False
    config.ai_engine = "off"
    # Services points every model at this; see `_models_stay_off_this_machine`
    # for why it must not be allowed to fall back to the real folder.
    config.ai_models_dir = str(tmp_path / "ai-models")
    config.watch = False
    # The cloud's plumbing is tested with a fake Drive and no key; the tests
    # about encryption (test_cloud_encryption.py) make a key and switch it on
    # themselves, and test_the_backup_is_encrypted_by_default checks the
    # shipped default.
    config.cloud_encrypt = False
    # The features on by default since 3.1 (settings_groups.ALWAYS_ON and
    # FOLLOW_THEIR_MODEL) start off here, as they shipped in 2.x, so a test
    # sees only what it switches on; tests/test_fewer_switches.py checks the
    # shipped defaults.
    from ninaivu.server import settings_groups
    for name in (*settings_groups.ALWAYS_ON, *settings_groups.FOLLOW_THEIR_MODEL):
        setattr(config, name, False)
    # These two were on before 5.2 whatever a test did (the repair and the
    # descriptions), so the fixture keeps them on.
    config.scrub_repair = True
    config.describe_photos = True
    config.workers = 2
    config.open_browsing = True
    # The fixtures draw 400x300 solid-colour JPEGs a few kilobytes each. Real
    # photographs are never that small, which is exactly why the 60 KB floor
    # exists — but applying it here would mean the whole suite indexed nothing.
    # Tests that care about the floor set it themselves.
    config.min_media_bytes = 0
    config.ensure_dirs()
    return config


@pytest.fixture()
def scanned(cfg):
    """Config with a completed synchronous scan."""
    from ninaivu.server import auth
    from ninaivu.storage import db
    from ninaivu.media.scanner import Scanner

    conn = db.init_db(cfg.db_path)
    auth.init_auth_schema(conn)
    # Legacy role/scope tests exercise the unrestricted date-range setting.
    # test_date_access removes this setting to verify the production defaults.
    from ninaivu.server import date_policy
    import json
    db.set_meta(conn, date_policy.KEY, json.dumps(dict(
        date_policy.DEFAULTS, admin="all", family="all", guest="all")))
    scanner = Scanner(cfg)
    scanner._run(Path(cfg.active_root), full=True)
    return cfg, conn, scanner


@pytest.fixture()
def app(scanned):
    from ninaivu import create_app

    cfg, _, _ = scanned
    cfg.watch = False
    application = create_app(cfg)
    # Joined, not only told to stop: the scan the app starts on its own can
    # still be finishing a pass and holding the write lock when the test
    # begins, and on a Full-tier machine, where that pass loads the image
    # model, it held it past a storage check's 30-second wait.
    application.config["MV_SCANNER"].stop(join=True)
    yield application
    # Everything the app started, stopped — not only the scanner. A background
    # thread that outlived its test went on running into the next one, and
    # because the Archive's database path is set process-wide, one that opened
    # its first connection late landed on the *next* test's brand-new
    # archive.db and held it while that test tried to set it up. That was the
    # "database is locked" a full run produced now and then and a single file
    # never did.
    services = application.config.get("MV_SERVICES")
    if services is not None:
        services.stop(timeout=5.0)


@pytest.fixture()
def client(app):
    return app.test_client()


# ---------------------------------------------------------------------------
# Role fixtures
# ---------------------------------------------------------------------------

ADMIN = ("dad", "correcthorse1")
FAMILY = ("maya", "summerdays24")
GUEST = ("neighbour", "visitingpass9")


def login(client, username, password):
    response = client.post("/api/auth/login",
                           json={"username": username, "password": password})
    assert response.status_code == 200, response.get_json()
    return client


@pytest.fixture()
def people(app, scanned):
    """One profile per role."""
    from ninaivu.server import auth

    _, conn, _ = scanned
    admin = auth.bootstrap_admin(conn, ADMIN[0], ADMIN[1], "Dad")
    family = auth.create_user(conn, FAMILY[0], FAMILY[1], display_name="Maya",
                              role=auth.ROLE_FAMILY, created_by=admin.id)
    guest = auth.create_user(conn, GUEST[0], GUEST[1], display_name="Neighbour",
                             role=auth.ROLE_GUEST, created_by=admin.id)
    return {"admin": admin, "family": family, "guest": guest, "conn": conn}


@pytest.fixture()
def as_admin(app, people):
    return login(app.test_client(), *ADMIN)


@pytest.fixture()
def as_family(app, people):
    return login(app.test_client(), *FAMILY)


@pytest.fixture()
def as_guest(app, people):
    return login(app.test_client(), *GUEST)


@pytest.fixture()
def anon(app, people):
    """Not signed in at all — open browsing."""
    return app.test_client()


def ids_of(client, path="/api/assets?limit=200"):
    return [item["id"] for item in client.get(path).get_json()["items"]]


def stop_panel(dashboard) -> None:
    """End a Control Panel window's reading threads and wait for them.

    Setting ``finished`` alone left a reading half-way (a sample takes a
    while on Windows) running into later tests: there it imported Ninaivu
    modules a launcher test had taken away, and once garbage-collected the
    destroyed window's Tk variables off the main thread, which Tk ends the
    process for (Windows fatal exception 0x80000003).
    """
    import threading

    if dashboard is None:
        return
    dashboard.finished.set()
    for thread in threading.enumerate():
        if thread.name.startswith("ninaivu-panel-") and thread is not threading.current_thread():
            thread.join(timeout=15)


# -- tests that open a real Tk window, each in a process of its own -------------
#
# Tk 9.1 on macOS crashed natively (a segmentation fault, no Python error) on
# the second of two Tk roots one process had made and destroyed, and took the
# rest of the run with it; each such test passed alone (audit D1). A test
# marked ``fresh_process`` is run in a new interpreter and its outcome
# reported here, so a crash fails that one test by name.

_FRESH_CHILD = "NINAIVU_TEST_FRESH_PROCESS"


def pytest_runtest_protocol(item, nextitem):
    import os
    import subprocess

    if item.get_closest_marker("fresh_process") is None or os.environ.get(_FRESH_CHILD):
        return None
    from _pytest.reports import TestReport

    item.ihook.pytest_runtest_logstart(nodeid=item.nodeid, location=item.location)
    env = {**os.environ, _FRESH_CHILD: "1"}
    env.pop("PYTEST_XDIST_WORKER", None)
    started = __import__("time").monotonic()
    try:
        done = subprocess.run(
            [sys.executable, "-m", "pytest", item.nodeid, "-q", "-rs",
             "-p", "no:cacheprovider", "-o", "addopts="],
            cwd=str(item.config.rootpath), env=env, capture_output=True,
            text=True, timeout=600, check=False)
        output, code = (done.stdout or "") + (done.stderr or ""), done.returncode
    except subprocess.TimeoutExpired as stuck:
        output, code = f"timed out after {stuck.timeout} s", -1
    took = __import__("time").monotonic() - started
    summary = output.strip().splitlines()[-1] if output.strip() else ""
    if code == 0 and " skipped" in summary and " passed" not in summary:
        reason = next((line.split("] ", 1)[-1] for line in output.splitlines()
                       if line.startswith("SKIPPED")), "skipped in its own process")
        outcome, longrepr = "skipped", (str(item.path), item.location[1] or 0, reason)
    elif code == 0:
        outcome, longrepr = "passed", None
    else:
        outcome = "failed"
        longrepr = (f"in its own process the test ended with exit code {code}"
                    f"{' (a crash: signal ' + str(-code) + ')' if code < 0 else ''}\n"
                    + "\n".join(output.splitlines()[-60:]))
    for when in ("setup", "call", "teardown"):
        report = TestReport(item.nodeid, item.location, dict.fromkeys(item.keywords, 1),
                            outcome if when == "call" or outcome == "skipped" and when == "setup"
                            else "passed",
                            longrepr if when == "call" or outcome == "skipped" and when == "setup"
                            else None,
                            when, duration=took if when == "call" else 0.0)
        item.ihook.pytest_runtest_logreport(report=report)
        if outcome == "skipped" and when == "setup":
            break
    # What the normal run does after a test: end the module and class
    # fixtures the next test does not share, which were set up for earlier ones.
    item.session._setupstate.teardown_exact(nextitem)
    item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)
    return True
