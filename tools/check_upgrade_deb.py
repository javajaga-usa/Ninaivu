"""Update the Linux .deb from the previous release, recover, and roll back.

``tools/check_upgrade_source.py`` checks a git checkout and
``tools/check_bring_across.py`` the portable downloads; this checks the third
way Ninaivu is installed on Linux, the Debian package, the way a household
updates it: the new package installed over the old one, the same
``~/.ninaivu`` carried on::

    sudo python tools/check_upgrade_deb.py OLDER.deb NEWER.deb [--work DIR]

Run as root on an expendable CI runner (it installs, replaces and removes the
``ninaivu`` package), never on a person's computer.

1. **Before the update.** The older package is installed, its Ninaivu indexes
   a small library, a family caption is written to its index, and a state
   bundle is saved with its own ``ninaivu backup``.
2. **Update.** The newer package is installed over it (``dpkg -i``, as
   ``apt install ./Ninaivu-x.deb`` does). Its Ninaivu starts on the same state
   folder: it copies the index before changing it, takes it over, finds every
   photograph and keeps the caption. Nothing in the state folder is lost to
   the package swap.
3. **Recovery.** The newer Ninaivu restores the bundle saved before the update
   and starts on it.
4. **Rollback.** The older package is installed again (a downgrade), restores
   its bundle and starts: its own version, every photograph, the caption as it
   was before the update.

The photographs are hashed before and after: none may change. The package is
removed at the end. Exits 0 when every step held.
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
from check_upgrade_source import AFTER_UPDATE, newest_bundle  # noqa: E402

LAUNCHER = Path("/usr/bin/ninaivu")
#: Left in the state folder before the update; the package swap must keep it.
MARKER = "keep-my-library.txt"


def install(package: Path, log: Path, *, first: bool = False) -> None:
    """The first install through apt (it brings what the package depends
    on); the swaps after it through dpkg, which installs whichever version it
    is handed, newer or older, as ``apt install ./file.deb`` would."""
    command = (["apt-get", "install", "-y", str(package.resolve())] if first
               else ["dpkg", "-i", str(package.resolve())])
    done = subprocess.run(command, capture_output=True, text=True, timeout=900,
                          env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
    with open(log, "a", encoding="utf-8") as out:
        out.write(f"$ {' '.join(command)}\n{done.stdout}\n{done.stderr}\n")
    if done.returncode:
        raise kit.Failed(f"{' '.join(command)} failed (code {done.returncode}); see {log}")


def where(home: Path, state: Path) -> dict[str, str]:
    """The environment the installed launcher gives its Python."""
    env = kit.base_env(home)
    env["NINAIVU_STATE_DIR"] = str(state)
    done = subprocess.run([str(LAUNCHER), "--where"], env=env, cwd=kit.cwd(),
                          capture_output=True, text=True, timeout=300)
    if done.returncode:
        raise kit.Failed(f"ninaivu --where failed: {done.stderr.strip()}")
    env.update(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    env.update(NINAIVU_STATE_DIR=str(state), NINAIVU_STRAIGHTEN_AUTO="0")
    return env


def cli(env: dict[str, str], log: Path, *args: str) -> str:
    """``python -m ninaivu`` *args* on the installed package's own Python."""
    done = subprocess.run([env["NINAIVU_PYTHON"], "-m", "ninaivu", *args], env=env, cwd=kit.cwd(),
                          capture_output=True, text=True, timeout=300)
    with open(log, "a", encoding="utf-8") as out:
        out.write(f"$ ninaivu {' '.join(args)}\n{done.stdout}\n{done.stderr}\n")
    if done.returncode:
        raise kit.Failed(f"ninaivu {' '.join(args)} failed (code {done.returncode}); see {log}")
    return done.stdout


def check(older: Path, newer: Path, work: Path) -> None:
    if os.geteuid() != 0:
        raise SystemExit("Run this as root on a disposable CI runner: it installs and removes packages")
    home, photos, logs = work / "home", work / "Photos", work / "logs"
    state, saved = home / ".ninaivu", work / "saved-before-update"
    for folder in (home, photos, logs, saved):
        folder.mkdir(parents=True, exist_ok=True)

    kit.step("Before the update: the older package indexes the library and a bundle is saved")
    install(older, logs / "packages.log", first=True)
    old_env = where(home, state)
    old_version = kit.built_version(old_env)
    print(f"   older: {old_version} ({older.name})")
    kit.make_photos(photos, old_env["NINAIVU_PYTHON"])
    before = kit.fingerprint(photos)
    kit.expect(len(before) == kit.PHOTOS, f"{kit.PHOTOS} photographs made")
    kit.serve(old_env, photos, logs / "older-first.log",
              until=lambda: kit.indexed(state) >= kit.PHOTOS)
    kit.expect(kit.indexed(state) == kit.PHOTOS, f"version {old_version} indexed all {kit.PHOTOS}")
    kit.set_caption(state, kit.CAPTION)
    (state / MARKER).write_text("preserve through the update", encoding="utf-8")
    cli(old_env, logs / "older-backup.log", "backup", "--out", str(saved))
    bundle = newest_bundle(saved)
    kit.expect(bundle.stat().st_size > 0, f"the older version saved {bundle.name}")

    kit.step("Update: the newer package is installed over it and starts on the same state")
    install(newer, logs / "packages.log")
    new_env = where(home, state)
    new_version = kit.built_version(new_env)
    print(f"   newer: {new_version} ({newer.name})")
    kit.expect(new_version != old_version or older.resolve() == newer.resolve(),
               f"the package on disk is now {new_version}")
    kit.expect((state / MARKER).read_text(encoding="utf-8") == "preserve through the update",
               "the state folder came through the package swap")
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

    kit.step("Recovery: the newer package restores the bundle saved before the update")
    kit.set_caption(state, AFTER_UPDATE)
    cli(new_env, logs / "newer-restore.log", "restore", str(bundle))
    kit.serve(new_env, photos, logs / "newer-restored.log",
              until=lambda: kit.last_version(state) == new_version)
    kit.expect(kit.indexed(state) == kit.PHOTOS, f"version {new_version} opened all {kit.PHOTOS}")
    kit.expect(kit.caption(state) == kit.CAPTION, "and the caption from before the update")

    kit.step("Rollback: the older package is installed again, restores its bundle and starts")
    kit.set_caption(state, AFTER_UPDATE)
    install(older, logs / "packages.log")
    old_env = where(home, state)
    kit.expect(kit.built_version(old_env) == old_version, f"the package on disk is {old_version} again")
    cli(old_env, logs / "older-restore.log", "restore", str(bundle))
    kit.serve(old_env, photos, logs / "older-again.log",
              until=lambda: kit.last_version(state) == old_version)
    kit.expect(kit.last_version(state) == old_version, f"version {old_version} opened it again")
    kit.expect(kit.indexed(state) == kit.PHOTOS, f"with all {kit.PHOTOS} photographs")
    kit.expect(kit.caption(state) == kit.CAPTION, "and the caption as it was before the update")

    kit.expect(kit.fingerprint(photos) == before, "no photograph was changed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("older", type=Path, help="the previous release's .deb")
    parser.add_argument("newer", type=Path, help="the .deb being checked")
    parser.add_argument("--work", type=Path, help="where to work (default: a new temporary folder)")
    args = parser.parse_args(argv)
    work = (args.work or Path(tempfile.mkdtemp(prefix="ninaivu-upgrade-deb-"))).resolve()
    work.mkdir(parents=True, exist_ok=True)
    kit.WORK = work
    try:
        check(args.older, args.newer, work)
    except (kit.Failed, subprocess.SubprocessError, OSError) as exc:
        print(f"\nFAILED: {exc}", file=sys.stderr)
        for log in sorted((work / "logs").glob("*.log")):
            print(f"\n--- {log.name} (last lines)", file=sys.stderr)
            print("\n".join(log.read_text(errors="replace").splitlines()[-30:]), file=sys.stderr)
        return 1
    finally:
        subprocess.run(["apt-get", "remove", "-y", "ninaivu"], capture_output=True, check=False)
    print("\nUpdated the package, recovered and rolled back, whole.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
