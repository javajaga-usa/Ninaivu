"""A fresh checkout has everything the family app's Home needs (plan NIN-010).

Home was first built in a working copy: a stash of six changed files and three
files that were never added (family-home.css, gallery/home.js and its browser
test). A page that works on the machine that wrote it can still be broken for
everybody else, because the browser asks for a file that only that machine
has. So: every file the family page names (its stylesheets, scripts, icons)
and every module those scripts import, followed all the way down, must be one
git knows about, not something left lying in one working copy.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "ninaivu" / "static"
PAGE = ROOT / "ninaivu" / "templates" / "index.html"

_NAMED = re.compile(r"""['"(](/static/[^'"?#)\s{}]+)""")
_IMPORT = re.compile(r"""(?:^|[;\s])(?:import|export)\s[^'"]*?from\s*['"](\.{1,2}/[^'"]+)['"]"""
                     r"""|import\(\s*['"](\.{1,2}/[^'"]+)['"]\s*\)"""
                     r"""|^\s*import\s*['"](\.{1,2}/[^'"]+)['"]""", re.M)


def _tracked() -> set[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z", "ninaivu/static", "ninaivu/templates"],
                             cwd=ROOT, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return {(ROOT / name).resolve() for name in out.decode().split("\0") if name}


def _needed() -> set[Path]:
    """The files index.html names, and every module their scripts import."""
    todo = [STATIC / m.group(1)[len("/static/"):] for m in _NAMED.finditer(PAGE.read_text("utf-8"))]
    seen: set[Path] = set()
    while todo:
        path = todo.pop().resolve()
        if path in seen:
            continue
        seen.add(path)
        if path.suffix == ".js" and path.is_file():
            for match in _IMPORT.finditer(path.read_text("utf-8")):
                spec = next(g for g in match.groups() if g)
                todo.append(path.parent / spec)
    return seen


def test_home_is_in_the_page():
    page = PAGE.read_text("utf-8")
    assert 'id="family-home"' in page
    assert "/static/css/family-home.css" in page


def test_every_file_the_family_page_needs_is_in_git():
    tracked = _tracked()
    needed = _needed()
    home = {STATIC.resolve() / "js" / "gallery" / "home.js",
            STATIC.resolve() / "css" / "family-home.css"}
    assert home <= needed, "Home's own files are reached from the page"
    missing = sorted(str(p.relative_to(ROOT)) for p in needed if p not in tracked)
    assert not missing, f"the page needs files a fresh checkout does not have: {missing}"


def test_homes_browser_tests_are_in_git():
    out = subprocess.run(["git", "ls-files", "tests/family_home_ui.mjs",
                          "tests/family_home_late_ui.mjs"],
                         cwd=ROOT, capture_output=True, text=True, check=False).stdout.split()
    if not out and not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    assert "tests/family_home_ui.mjs" in out
