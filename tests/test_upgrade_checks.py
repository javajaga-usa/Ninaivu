"""The 6.0 checks that run in CI beside the suite: upgrading a checkout and
rolling it back (tools/check_upgrade_source.py), and comparing the speed of a
pull request with its base branch (tools/bench_compare.py).

The upgrade itself needs the previous release checked out, which the
``upgrade`` job of the Tests workflow does; here the parts that can be
checked without it are.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _tool(name):
    sys.path.insert(0, str(ROOT / "tools"))
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(load, **numbers):
    return {"size": 1000, "loads": [{"load": load, "results": {
        name: {"samples": 5, "median_ms": m, "p95_ms": p, "max_ms": p, "errors": e}
        for name, (m, p, e) in numbers.items()}}]}


def test_noise_is_not_a_regression():
    compare = _tool("bench_compare").compare
    _lines, worse = compare(_run("idle", warm_home=(3.0, 7.0, 0)), _run("idle", warm_home=(6.5, 14.0, 0)))
    assert worse == []


def test_plainly_slower_is():
    compare = _tool("bench_compare").compare
    _lines, worse = compare(_run("idle", search=(100.0, 200.0, 0)), _run("idle", search=(300.0, 450.0, 0)))
    assert worse and "median" in worse[0]


def test_over_its_target_or_failing_is():
    compare = _tool("bench_compare").compare
    _lines, worse = compare(_run("copy", search=(100.0, 400.0, 0)), _run("copy", search=(110.0, 600.0, 0)))
    assert worse and "target" in worse[0]
    _lines, worse = compare(_run("idle", navigation=(1.0, 2.0, 0)), _run("idle", navigation=(1.0, 2.0, 3)))
    assert worse and "errors" in worse[0]


def test_a_new_interaction_is_shown_not_judged():
    lines, worse = _tool("bench_compare").compare(_run("idle"), _run("idle", warm_home=(3.0, 5.0, 0)))
    assert worse == [] and lines[-1].endswith("new |")


def test_a_checkout_runs_its_own_package(tmp_path):
    tool = _tool("check_upgrade_source")
    tool.kit.WORK = tmp_path
    env = tool.env_for(ROOT, tmp_path / "state", tmp_path / "home")
    from ninaivu import __version__
    assert tool.version_of(env) == __version__
    assert env["NINAIVU_STATE_DIR"] == str(tmp_path / "state")


def test_the_workflow_runs_both_on_linux_and_apple_silicon():
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8"))["jobs"]
    upgrade = jobs["upgrade"]
    assert set(upgrade["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "macos-15"}
    steps = "\n".join(step.get("run", "") for step in upgrade["steps"])
    assert "tools/check_upgrade_source.py" in steps and "git worktree add" in steps
    speed = "\n".join(step.get("run", "") for step in jobs["speed"]["steps"])
    assert "tools/bench_compare.py" in speed and "tools/bench_large.py" in speed
