"""Every refusal carries a stable reason, and every typed folder is checked one way.

6.0, "Server: reuse path validation and stable error codes across platforms".
A folder typed into the console is checked by one function
(``ninaivu/utils/folder_text.py``) on every route that takes one, before it
is ever a path, so a NUL, a control character, a name too long or a value
that is not text is the same 400 with the same reason on Windows, macOS and
Linux. And every JSON refusal under ``/api/`` carries ``reason``, a code from
``ninaivu/problems.py`` that does not change with the wording or the language.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from conftest import ADMIN, login
from ninaivu import problems
from ninaivu.utils import folder_text

ROOT = Path(__file__).resolve().parents[1]

#: (method, url, where the folder goes): every route that takes a folder a
#: person typed. ``{}`` in a url is the folder, as a query value; a key is a
#: JSON body field.
FOLDER_ROUTES = [
    ("GET", "/api/library/browse?path={}", None),
    ("POST", "/api/library/root", "path"),
    ("POST", "/api/archive/adopt", "path"),
    ("POST", "/api/archive/validate", "destination_dir"),
    ("POST", "/api/archive/capacity", "destination_dir"),
    ("POST", "/api/archive/start", "destination_dir"),
    ("POST", "/api/archive/validate", "source_dirs"),
    ("POST", "/api/offsite/restore", "folder"),
    ("POST", "/api/cloud/restore/start", "destination"),
    ("POST", "/api/mirror/settings", "folder"),
    ("GET", "/api/mirror/folder?path={}", None),
    ("POST", "/api/admin/migration/reroot", "to"),
    ("POST", "/api/admin/migration/export", "folder"),
    ("POST", "/api/admin/migration/import/look", "path"),
    ("POST", "/api/admin/migration/import", "path"),
    ("DELETE", "/api/admin/libraries?path={}", None),
    ("POST", "/api/admin/libraries/active", "path"),
    ("GET", "/api/admin/fit?target={}", None),
    ("GET", "/api/devices/browse?path={}", None),
    ("POST", "/api/import/look", "folder"),
    ("POST", "/api/import/start", "folder"),
]

BAD = [
    ("/tmp/a\x00b", problems.INVALID_PATH),
    ("/tmp/a\nb", problems.INVALID_PATH),
    ("/tmp/a\x1fb", problems.INVALID_PATH),
    ("/" + "x" * (folder_text.MAX_LENGTH + 10), problems.PATH_TOO_LONG),
]


@pytest.fixture()
def admin(app, people):
    return login(app.test_client(), *ADMIN)


def _ask(client, method, url, field, value):
    from urllib.parse import quote
    if field is None:
        return client.open(url.format(quote(value, safe="")), method=method)
    body = {field: [value] if field == "source_dirs" else value}
    if field == "to":
        body["from"] = "/somewhere"
    return client.open(url, method=method, json=body)


@pytest.mark.parametrize("method, url, field", FOLDER_ROUTES)
@pytest.mark.parametrize("value, reason", BAD, ids=["nul", "newline", "control", "too-long"])
def test_every_typed_folder_is_refused_the_same_way(admin, method, url, field, value, reason):
    response = _ask(admin, method, url, field, value)
    body = response.get_json()
    assert response.status_code == 400, (url, body)
    assert body["reason"] == reason, (url, body)
    assert body["status"] == 400


@pytest.mark.parametrize("method, url, field", [r for r in FOLDER_ROUTES if r[2]])
def test_a_folder_that_is_not_text_is_a_400(admin, method, url, field):
    if field == "source_dirs":
        response = admin.open(url, method=method, json={field: [{"path": 5}]})
    else:
        response = admin.open(url, method=method, json={field: {"not": "text"}})
    assert response.status_code == 400, (url, response.get_json())
    assert response.get_json()["reason"] in (problems.INVALID_PATH, problems.BAD_REQUEST)


@pytest.mark.parametrize("typed, whole", [
    ("/Volumes/Photos", True), ("~/Pictures", True), ("D:\\Photos", True),
    ("\\\\nas\\family", True), ("C:/Photos", True), ("Photos", False),
    ("D:Photos", False), ("./x", False),
])
def test_a_whole_path_is_told_apart_the_same_on_every_platform(typed, whole):
    if whole:
        assert folder_text.check(typed, whole=True) == typed
    else:
        with pytest.raises(folder_text.BadFolder) as refused:
            folder_text.check(typed, whole=True)
        assert refused.value.reason == problems.PATH_NOT_ABSOLUTE


def test_spaces_round_a_folder_are_dropped_and_empty_is_empty():
    assert folder_text.check("  /x  ") == "/x"
    assert folder_text.check(None) == ""
    with pytest.raises(folder_text.BadFolder) as refused:
        folder_text.check("  ", empty_ok=False)
    assert refused.value.reason == problems.BAD_REQUEST


# -- every refusal has a reason ------------------------------------------------

def test_a_route_that_is_not_there_says_not_found(admin):
    body = admin.get("/api/no-such-route").get_json()
    assert body["reason"] == problems.NOT_FOUND and body["status"] == 404


def test_signed_out_says_so(app, people):
    response = app.test_client().get("/api/admin/overview")
    assert response.status_code == 401
    assert response.get_json()["reason"] == problems.SIGNED_OUT


def test_a_family_member_on_an_admin_route_is_forbidden(app, people):
    from conftest import FAMILY
    client = login(app.test_client(), *FAMILY)
    response = client.post("/api/library/root", json={"path": "/x"})
    assert response.status_code in (401, 403)
    assert response.get_json()["reason"] in (problems.FORBIDDEN, problems.SIGNED_OUT)


def test_a_body_a_route_built_itself_is_given_its_status_reason(admin):
    """``jsonify({"error": ...}), 400`` written in a route, without a reason."""
    response = admin.post("/api/library/root", json={"path": ""})
    assert response.status_code == 400
    assert response.get_json()["reason"] == problems.BAD_REQUEST


def test_a_number_past_64_bits_has_its_own_reason(admin):
    response = admin.post("/api/visibility/undo", json={"batch": 10 ** 20, "batch_id": 10 ** 20})
    assert response.status_code == 400
    assert response.get_json()["reason"] == problems.NUMBER_TOO_LARGE


def test_a_reason_already_given_is_kept(app, people):
    from flask import Blueprint, jsonify
    probe = Blueprint("probe_reason", __name__)

    @probe.get("/api/probe-reason")
    def _own():
        return jsonify({"error": "x", "reason": problems.FOLDER_MISSING}), 404

    app.register_blueprint(probe)
    client = login(app.test_client(), *ADMIN)
    assert client.get("/api/probe-reason").get_json()["reason"] == problems.FOLDER_MISSING


def test_an_unknown_reason_is_a_mistake_at_once():
    with pytest.raises(ValueError):
        problems.refused(400, "x", "no_such_reason")


def test_every_reason_written_in_the_code_is_listed():
    """A reason typed as a string in a route ("reason": "...") must be one of
    problems.REASONS, or the browser and the Viewer cannot rely on it."""
    used: set[str] = set()
    for path in (ROOT / "ninaivu" / "api").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if (isinstance(key, ast.Constant) and key.value == "reason"
                            and isinstance(value, ast.Constant) and isinstance(value.value, str)
                            and re.fullmatch(r"[a-z_]+", value.value)):
                        used.add(value.value)
    assert used <= problems.REASONS, used - problems.REASONS


# -- a second copy that is away says why, by code -----------------------------

def test_a_missing_folder_on_a_disk_that_is_there(tmp_path):
    from ninaivu.storage import mirror_place
    why = mirror_place.away(str(tmp_path / "gone"))
    assert why is not None and why.reason == problems.FOLDER_MISSING


def test_a_share_that_is_not_connected(tmp_path):
    from ninaivu.storage import mirror_place
    why = mirror_place.away(str(tmp_path / "gone"), "/Volumes/family", "smbfs")
    assert why.reason == problems.SHARE_DISCONNECTED


def test_a_disk_that_is_not_plugged_in(tmp_path, monkeypatch):
    from ninaivu.storage import mirror_place
    why = mirror_place.away(str(tmp_path / "gone"), str(tmp_path / "NoSuchDisk"), "apfs")
    assert why.reason == problems.DRIVE_DISCONNECTED


def test_a_nul_in_the_second_copy_folder_is_away_not_a_crash():
    from ninaivu.storage import mirror_place
    assert mirror_place.away("/tmp/a\x00b") is not None


def test_the_browser_knows_the_same_reason_for_each_status():
    """http.js gives an answer with no reason its status's; the list must be
    this one, or the page and the server disagree about the same refusal."""
    text = (ROOT / "ninaivu" / "static" / "js" / "http.js").read_text(encoding="utf-8")
    table = re.search(r"return \(\{(.*?)\}\)\[status\]", text, re.S).group(1)
    found = {int(code): reason for code, reason in re.findall(r"(\d{3}): '([a-z_]+)'", table)}
    assert found == problems.BY_STATUS
