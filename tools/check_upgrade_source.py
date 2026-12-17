"""Upgrade a source checkout from the previous release, recover, and roll back.

The household's home server runs Ninaivu from a git checkout, and so does the
Linux PC: an update there is ``git pull`` and a restart, not a new download.
``tools/check_bring_across.py`` checks the portable downloads (the release
workflow runs it on the Mac build); this checks the same promises for a
checkout, with nobody at the screen::

    python tools/check_upgrade_source.py OLDER [NEWER] [--work DIR]

OLDER and NEWER are checkouts (NEWER defaults to this one). Both run on the
Python running this script, each with its own ``ninaivu`` first on the path.

1. **Before the update.** The older Ninaivu indexes a small library, a family
   caption is written to its index, and a state bundle is saved with the
   older version's own ``ninaivu backup``: the bundle a household would keep
   before updating.
2. **Upgrade.** The newer Ninaivu starts on the same state folder. It must
   copy the index before changing it, take it over (its version in
   ``version.json``), find every photograph and keep the caption.
3. **Recovery.** The newer Ninaivu restores the older bundle with its own
   ``ninaivu restore`` and starts on it: a backup made before an update can
   still be put back after it.
4. **Rollback.** The caption is changed, the server stopped, and the older
   Ninaivu restores the bundle saved in step 1 and starts on it: its own
   version, every photograph, and the caption as it was before the update.

The photographs are hashed before and after: none may change. Exits 0 when
every step held, and says which did not otherwise. The Tests workflow runs it
on Linux and on Apple silicon against the latest release tag.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_bring_across as kit  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
#: The caption written after the update, which a rollback must not keep.
AFTER_UPDATE = "written after the update"


def env_for(checkout: Path, state: Path, home: Path) -> dict[str, str]:
    """The environment a server from *checkout* runs in: that checkout's
    package first on the path, the shared state folder, and no dialogs."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("NINAIVU_", "PYTHON"))}
    env.update(HOME=str(home), NINAIVU_NO_DIALOG="1", NINAIVU_STATE_DIR=str(state),
               NINAIVU_PYTHON=sys.executable, PYTHONPATH=str(checkout),
               PYTHONDONTWRITEBYTECODE="1", NINAIVU_STRAIGHTEN_AUTO="0")
    return env


def version_of(env: dict[str, str]) -> str:
    done = subprocess.run([sys.executable, "-c", "import ninaivu; print(ninaivu.__version__, ninaivu.__file__)"],
                          env=env, cwd=kit.cwd(), capture_output=True, text=True, timeout=60, check=True)
    version, where = done.stdout.split()
    if not Path(where).resolve().is_relative_to(Path(env["PYTHONPATH"]).resolve()):
        raise kit.Failed(f"version {version} came from {where}, not {env['PYTHONPATH']}")
    return version


def cli(env: dict[str, str], log: Path, *args: str) -> str:
    """``python -m ninaivu`` *args* from the checkout *env* names."""
    done = subprocess.run([sys.executable, "-m", "ninaivu", *args], env=env, cwd=kit.cwd(),
                          capture_output=True, text=True, timeout=300)
    with open(log, "a", encoding="utf-8") as out:
        out.write(f"$ ninaivu {' '.join(args)}\n{done.stdout}\n{done.stderr}\n")
    if done.returncode:
        raise kit.Failed(f"ninaivu {' '.join(args)} failed (code {done.returncode}); see {log}")
    return done.stdout


def newest_bundle(folder: Path) -> Path:
    bundles = sorted(folder.glob("*.tar.gz"), key=lambda path: path.stat().st_mtime)
    if not bundles:
        raise kit.Failed(f"no backup bundle was written to {folder}")
    return bundles[-1]


def check(older: Path, newer: Path, work: Path) -> None:
    home, photos, logs, state = work / "home", work / "Photos", work / "logs", work / "state"
    saved = work / "saved-before-update"
    for folder in (home, photos, logs, state, saved):
        folder.mkdir(parents=True, exist_ok=True)
    old_env = env_for(older, state, home)
    new_env = env_for(newer, state, home)
    old_version, new_version = version_of(old_env), version_of(new_env)
    print(f"   older: {old_version} ({older})\n   newer: {new_version} ({newer})")

    kit.make_photos(photos, sys.executable)
    before = kit.fingerprint(photos)
    kit.expect(len(before) == kit.PHOTOS, f"{kit.PHOTOS} photographs made")

    kit.step("Before the update: the older Ninaivu indexes the library and a bundle is saved")
    kit.serve(old_env, photos, logs / "older-first.log",
              until=lambda: kit.indexed(state) >= kit.PHOTOS)
    kit.expect(kit.indexed(state) == kit.PHOTOS, f"version {old_version} indexed all {kit.PHOTOS}")
    kit.set_caption(state, kit.CAPTION)
    cli(old_env, logs / "older-backup.log", "backup", "--out", str(saved))
    bundle = newest_bundle(saved)
    kit.expect(bundle.stat().st_size > 0, f"the older version saved {bundle.name}")

    kit.step("Upgrade: the newer Ninaivu starts on the same state folder")
    copies = state / "backups" / "before-update"
    copies_before = set(copies.glob("*"))
    kit.serve(new_env, photos, logs / "newer.log",
              until=lambda: kit.last_version(state) == new_version)
    kit.expect(kit.last_version(state) == new_version, f"version {new_version} took the index over")
    kit.expect(kit.indexed(state) == kit.PHOTOS, f"with all {kit.PHOTOS} photographs")
    kit.expect(kit.caption(state) == kit.CAPTION, "and the family's caption")
    if new_version != old_version:
        kit.expect(bool(set(copies.glob("*")) - copies_before),
                   "the index was copied before it was upgraded")

    kit.step("Recovery: the newer Ninaivu restores the bundle saved before the update")
    kit.set_caption(state, AFTER_UPDATE)
    cli(new_env, logs / "newer-restore.log", "restore", str(bundle))
    kit.serve(new_env, photos, logs / "newer-restored.log",
              until=lambda: kit.last_version(state) == new_version)
    kit.expect(kit.last_version(state) == new_version, f"version {new_version} opened the restored index")
    kit.expect(kit.indexed(state) == kit.PHOTOS, f"with all {kit.PHOTOS} photographs")
    kit.expect(kit.caption(state) == kit.CAPTION, "and the caption from before the update")

    kit.step("Rollback: the older Ninaivu restores its bundle and starts again")
    kit.set_caption(state, AFTER_UPDATE)
    cli(old_env, logs / "older-restore.log", "restore", str(bundle))
    kit.serve(old_env, photos, logs / "older-again.log",
              until=lambda: kit.last_version(state) == old_version)
    kit.expect(kit.last_version(state) == old_version, f"version {old_version} opened it again")
    kit.expect(kit.indexed(state) == kit.PHOTOS, f"with all {kit.PHOTOS} photographs")
    kit.expect(kit.caption(state) == kit.CAPTION, "and the caption as it was before the update")

    kit.expect(kit.fingerprint(photos) == before, "no photograph was changed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("older", type=Path, help="a checkout of the previous release")
    parser.add_argument("newer", type=Path, nargs="?", default=ROOT,
                        help="the checkout being checked (default: this one)")
    parser.add_argument("--work", type=Path, help="where to work (default: a new temporary folder)")
    args = parser.parse_args(argv)
    work = (args.work or Path(tempfile.mkdtemp(prefix="ninaivu-upgrade-"))).resolve()
    work.mkdir(parents=True, exist_ok=True)
    kit.WORK = work
    try:
        check(args.older.resolve(), args.newer.resolve(), work)
    except (kit.Failed, subprocess.SubprocessError, OSError) as exc:
        print(f"\nFAILED: {exc}", file=sys.stderr)
        for log in sorted((work / "logs").glob("*.log")):
            print(f"\n--- {log.name} (last lines)", file=sys.stderr)
            print("\n".join(log.read_text(errors="replace").splitlines()[-30:]), file=sys.stderr)
        return 1
    print("\nUpdated, recovered and rolled back, whole.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
