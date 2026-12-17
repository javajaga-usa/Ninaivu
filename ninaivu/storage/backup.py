"""Keeping a copy of what Ninaivu knows, without being asked.

Archive and Cloud protect the photographs. This protects the other half: the
index — every named face, album, visibility rule, share link, corrected capture
date and edit. Lose the photographs and you have lost the photographs; lose the
index and the photographs are all still there, unnamed, unsorted and unshared,
and the household's work on top of them is gone.

``tools/backup_restore.py`` could already make a bundle, and it is a fine piece
of work: a live SQLite snapshot through the online backup API, the certificates
and avatars beside it, a manifest with a checksum for every file. It was also a
command-line script, which means it ran when somebody remembered — and nobody
remembers on a Tuesday.

So the making of a bundle lives here, where the app can do it on a schedule,
and the tool calls this rather than keeping a second copy of it. Restoring
stays in the tool on purpose: putting a backup back over a running library is a
deliberate act, done once, by somebody who has stopped and read what they are
about to do.
"""

from __future__ import annotations

from .. import lifecycle
from .. import __version__
from ..utils.files import sha256_file
from ..utils.pgzip import ParallelGzipWriter

import collections
import hashlib
import itertools
import json
import logging
import os
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator

log = logging.getLogger(__name__)

__all__ = ["snapshot", "bundles", "latest", "prune", "BackupKeeper", "PREFIX",
           "check_folder", "tidy_records", "KEPT_HOME", "TLS_MATERIAL", "away_from_home",
           "FULL_EXTRAS", "FULL_KIND", "EXPORT_PREFIX", "THIS_COMPUTER"]

PREFIX = "ninaivu_backup_"

#: What a full export is called (storage/full_export.py). Not PREFIX: the
#: scheduled backups are listed, counted and pruned by theirs, and an export
#: somebody made to move to another computer is never one of them.
EXPORT_PREFIX = "ninaivu_export_"

#: What goes in, beyond the databases. Anything missing is simply skipped: a
#: household with no HTTPS certificate should still get a backup.
#:
#: ``tls`` is where Ninaivu's own certificate authority lives (utils/tls.py);
#: the top-level ``ninaivu-ca.*`` names are kept for state written before that
#: move. Losing the CA means every phone told to trust it warns again. The
#: cloud encryption key, the Google sign-in and the Gemini key set from the
#: console (``gemini.json``, extensions/gemini) go too: without the key, an
#: encrypted cloud copy is readable only by whoever kept the recovery file.
#: A bundle therefore holds secrets and is written readable by this account
#: alone.
EXTRAS = ("config.json", "library-path", "ninaivu-ca.crt", "ninaivu-ca.key",
          "ninaivu.crt", "ninaivu.key", "tls", "cloud-encryption.json",
          "google.json", "gemini.json", "avatars", "archive-logs",
          "pending-uploads", "library-ids.json", "stories", "thumb-keys.json",
          # Two computers: the pairing with the other one (mugil/pairing.py).
          # Carried, so the index brought to a new computer is the Primary
          # there and goes on sending to the same Secondary, which follows
          # it (mugil/pairing.py, "Moving the Primary").
          "mugil-pair.json")

#: Extras a restore replaces only when the bundle actually carries them. An
#: older bundle made before these were collected must not wipe the ones this
#: machine has now. Nor take away the recorded voice stories (``stories``,
#: features/stories/storage.py): a sound nobody's row names any more costs a little
#: disk, and one taken away cannot be recorded again.
#: The thumbnail keys (``thumb-keys.json``, storage/roots.py) name every
#: thumbnail made since 3.0; a bundle from before them must not take away the
#: ones the thumbnails on this machine are named by.
REPLACED_ONLY_IF_PRESENT = ("tls", "cloud-encryption.json", "google.json",
                            "gemini.json", "library-ids.json", "stories",
                            "thumb-keys.json", "mugil-pair.json", "mugil-sent.db")

#: What a full export carries beyond a backup (storage/full_export.py): what
#: the machine worked out or the household made that a backup leaves to be
#: rebuilt. The thumbnails, the face crops the face groups are shown by, the
#: memory films, letters and photo books, the coloured photographs, the
#: working copies of pictures a browser cannot show, and the TV album's own
#: thumbnails. Caches made again in seconds, half-sent uploads and what a
#: page left behind for an hour are not in it.
#: And, while the Primary is being moved, the plan for the move with the
#: censuses it compares against (``mugil-move``, mugil/topology.py), so the
#: computer the index goes to can prove that nothing was lost.
FULL_EXTRAS = ("thumbs", "faces", "films", "letters", "books", "colour",
               "renditions", "tv-album", "mugil-move")

#: The ``kind`` a full export's manifest gives.
FULL_KIND = "full"

#: Settings in ``config.json`` that belong to the computer, not to the
#: household: how it is reached on the network and what it runs on. A full
#: export moves the household to another computer, and its import keeps
#: these as the computer it lands on had them. Taken from the export, the
#: other computer's ports, addresses and console settings came along, and
#: after the import's restart Ninaivu answered somewhere other than the page
#: that was waiting for it (cli/backup_restore._keep_this_computer).
THIS_COMPUTER = ("host", "network_access", "https", "port", "admin_port",
                 "admin_host", "console_on_network", "console_from_internet",
                 "allowed_hosts", "trusted_proxies", "tailnet_https",
                 "remote_access", "remote_networks", "remote_hostname",
                 "tv_port", "workers", "server_threads", "tuning",
                 "tuning_profile", "hardware_tier", "ai_gpu",
                 "ai_image_device", "ai_models_dir",
                 # How it is running now: an export made in Maintenance mode
                 # put the computer it landed on into Maintenance too, the
                 # family shut out, and leaving it put back the other
                 # computer's mode and Tuning profile.
                 "workload_mode", "maintenance_before",
                 # A read-only replica's own: which hand-over it serves from
                 # and how it reaches and wakes the Mac.
                 "index_file", "replica_from", "replica_primary_url",
                 "replica_wake_mac")

#: Left out of a scheduled bundle written outside the state folder. There it
#: may sit on a shared or removable disk (a FAT or exFAT one keeps no
#: permissions at all), and these are the ones that open an account of the
#: household's elsewhere: the cloud encryption key and the Google sign-in,
#: which open its Drive, and the Gemini key, which spends on its Google
#: account. None is lost by leaving it out — the key comes back from the
#: recovery file or the passphrase, Google is connected again, the Gemini key
#: is pasted again — and a restore of such a bundle keeps the ones the
#: machine has (REPLACED_ONLY_IF_PRESENT). The off-site copy's secret
#: (offsite-secret.json) is never in a bundle at all.
#:
#: The certificate authority and the server's certificate stay home too, keys
#: and certificates together (a certificate without its key is of no use to a
#: restore, and the two must not be mixed with another machine's). Whoever
#: held the CA's private key could issue a certificate every phone told to
#: trust Ninaivu would accept (external audit 2026-10-11, SEC-01). A new
#: computer restored from such a bundle makes a new authority, and each phone
#: is told to trust it once more; the same computer keeps the one it has.
#: The settings' secrets are blanked as well (:data:`BLANKED_HOME`).
TLS_MATERIAL = ("tls", "ninaivu-ca.crt", "ninaivu-ca.key", "ninaivu.crt", "ninaivu.key")
KEPT_HOME = ("cloud-encryption.json", "google.json", "gemini.json", "mugil-pair.json",
             *TLS_MATERIAL)

#: What a bundle away from the state folder says it blanked in ``config.json``:
#: the mail password and the notification webhook, by the same rule as the
#: copy of the index kept in Drive (utils/redact.secret_setting). A
#: restore puts back this machine's own values for them (cli/backup_restore),
#: so only a new computer asks for them again.
BLANKED_HOME = "secrets_blanked"

#: Entries that are folders, and may hold files of their own.
_FOLDERS = ("avatars", "archive-logs", "pending-uploads", "tls", "stories", *FULL_EXTRAS)

DATABASES = ("index.db", "archive.db",
             # Two computers: what the Secondary confirmed it keeps
             # (mugil/courier.py). Without it, a Primary moved to a new
             # computer could not send for an original it had let go until its
             # first run had asked the Secondary about every file again.
             "mugil-sent.db")


def hot_copy(source: Path, target: Path) -> bool:
    """Snapshot a live SQLite database through its own backup API.

    Copying the file would catch it mid-write; this does not. The library can
    stay open and in use the whole time.
    """
    if not source.is_file():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(str(source), timeout=30.0)) as src:
            with closing(sqlite3.connect(str(target))) as dst:
                with dst:
                    # One step, not many. A stepped backup starts again from
                    # the first page whenever another connection writes, and
                    # the cloud upload commits after every file — a 100-page
                    # step on a library index was restarted for over an hour.
                    # In WAL mode one step is one read transaction: writers
                    # carry on while it runs.
                    src.backup(dst, pages=-1)
        return True
    except Exception as exc:                            # noqa: BLE001
        log.warning("could not snapshot %s: %s", source.name, exc)
        return False


def snapshot(state_dir: Path | str, out_dir: Path | str, *,
             leave_out: tuple[str, ...] = (),
             note: dict[str, Any] | None = None,
             blank_secrets: bool = False,
             full: bool = False,
             progress: Callable[..., None] | None = None) -> Path | None:
    """One verified bundle of *state_dir* in *out_dir*. Extras named in
    *leave_out* are not put in it (see :data:`KEPT_HOME`); *note* is added to
    its manifest as it is (the bundle taken before an update says which
    version the state came from). With *blank_secrets* the passwords, tokens
    and webhooks in the settings are emptied in the bundle's copy.

    With *full* it is a full export instead (:data:`FULL_EXTRAS`), named
    :data:`EXPORT_PREFIX`. *progress* is told how far it has got, as
    ``progress(step, files_done=, files_total=, bytes_done=, bytes_total=)``:
    the step is ``copying``, ``checking`` (a checksum for every file),
    ``verifying`` (the same, read back) or ``packing``."""
    return _snapshot(state_dir, out_dir, leave_out=leave_out, note=note,
                     blank_secrets=blank_secrets, full=full, progress=progress)


def away_from_home(folder: Path | str, state_dir: Path | str) -> bool:
    """Whether bundles written to *folder* leave the state folder, and so go
    without the keys and secrets (:data:`KEPT_HOME`)."""
    return not _inside(Path(folder), Path(state_dir))


def _inside(path: Path, folder: Path) -> bool:
    """Whether *path* is *folder* or somewhere beneath it, links followed."""
    try:
        child, parent = path.expanduser().resolve(), folder.expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    if os.name == "nt":
        child, parent = Path(str(child).casefold()), Path(str(parent).casefold())
    return child == parent or parent in child.parents


def check_folder(folder: Path | str, cfg) -> None:
    """ValueError, in words for the console, if bundles must not go in *folder*.

    A bundle holds the settings (with the mail password), the certificate
    authority's key and every name in the index. Inside a library folder it
    would be shown, shared and uploaded to Drive as if it were a photograph;
    inside the second copy it would be copied on to wherever that goes.
    """
    folder = Path(folder)
    for root in getattr(cfg, "library_roots", None) or getattr(cfg, "roots", None) or []:
        if root and _inside(folder, Path(root)):
            raise ValueError(f"The backup folder cannot be inside the library folder {root}: "
                             "the backups hold the household's settings and keys, and would "
                             "be shown and uploaded like photographs. Choose a folder outside it.")
    mirror = getattr(cfg, "mirror_dir", "") or ""
    if mirror and _inside(folder, Path(mirror)):
        raise ValueError("The backup folder cannot be inside the second copy's folder. "
                         "Choose a folder outside it.")


def _blank_settings_secrets(settings_file: Path) -> list[str]:
    """Empty the secrets in a staged ``config.json``; the names that held one.

    Raises OSError if the file is there but cannot be read as settings: a
    bundle that should hold no secrets must not go out holding them because
    the file was not understood.
    """
    from ..utils.redact import blank_secrets              # noqa: PLC0415

    if not settings_file.is_file():
        return []
    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise OSError(f"the settings could not be read to leave their secrets out: {exc}") from exc
    if not isinstance(settings, dict):
        raise OSError("the settings could not be read to leave their secrets out")
    blanked = blank_secrets(settings)
    # Written afresh, not through: copy2 may have linked nothing here, but a
    # staged file is the bundle's own and is replaced rather than edited.
    settings_file.unlink()
    settings_file.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    return blanked


def _stage(state_dir: Path, staged: Path, leave_out: tuple[str, ...] = ()) -> bool:
    """Copy the databases and extras into *staged*. False if any could not be."""
    for name in DATABASES:
        source = state_dir / name
        if source.is_file() and not hot_copy(source, staged / name):
            log.error("backup abandoned: %s could not be snapshotted", name)
            return False

    for name in EXTRAS:
        if name in leave_out:
            continue
        source, target = state_dir / name, staged / name
        try:
            if source.is_file():
                shutil.copy2(source, target)
            elif source.is_dir():
                # Linked, not copied, where the disk allows: the pending
                # uploads can be gigabytes of video, and this runs holding
                # the write lock every scan and approval waits on.
                shutil.copytree(source, target, copy_function=_link_or_copy)
            elif source.exists() or source.is_symlink():
                raise OSError("unsupported or broken state entry")
        except OSError as exc:
            log.error("backup abandoned: could not copy %s: %s", name, exc)
            return False
    return True


def _link_or_copy(source: str, target: str) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


#: The staging folder's name, inside the state folder: on the same disk as what
#: it stages, so files can be linked rather than copied, and not in ``/tmp``,
#: which on a Pi is often memory.
STAGING_PREFIX = ".backup-staging-"


#: In a staging folder, beside the staged ``state``: the process making it.
STAGING_OWNER = "owner.pid"


def _process_alive(pid: int) -> bool:
    """Whether *pid* is a running process. True when this cannot be told, so
    a staging folder is never taken from a backup still at work."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        import psutil                                    # noqa: PLC0415
    except ImportError:
        psutil = None
    if psutil is not None:
        return bool(psutil.pid_exists(pid))
    if os.name != "posix":
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True                                      # there, but someone else's
    return True


def _claim_staging(folder: Path) -> None:
    try:
        (folder / STAGING_OWNER).write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        pass                    # only means a leftover waits for the day to pass


def _clear_old_staging(state_dir: Path, older_than: float = 86400) -> None:
    """Staging left by a backup that was killed part-way.

    One whose process has gone, straight away; any other once it is a day
    old. Each holds a whole copy of the index: three starts stopped during
    the copy before an update left 7.7 GB of them, kept for a day.
    """
    now = time.time()
    for leftover in state_dir.glob(f"{STAGING_PREFIX}*"):
        try:
            try:
                owner = int((leftover / STAGING_OWNER).read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                owner = None
            gone = owner is not None and not _process_alive(owner)
            if gone or now - leftover.stat().st_mtime > older_than:
                shutil.rmtree(leftover, ignore_errors=True)
        except OSError:
            continue


#: What a bundle is written as until it is whole (see :func:`_snapshot`).
PARTIAL_PREFIX = ".ninaivu_backup_"


def _clear_old_partials(out_dir: Path, older_than: float = 86400) -> None:
    """Bundles a backup that was killed part-way was still writing.

    Each is as big as a whole bundle, and nothing else ever looks at them:
    the listing and the pruning only see finished ``ninaivu_backup_*`` ones.
    """
    now = time.time()
    for leftover in out_dir.glob(f"{PARTIAL_PREFIX}*.tmp"):
        try:
            if leftover.is_file() and now - leftover.stat().st_mtime > older_than:
                leftover.unlink()
        except OSError:
            continue


def _full_sizes(state_dir: Path) -> tuple[int, int]:
    """Files and bytes in :data:`FULL_EXTRAS`, for saying how far a copy is."""
    files = total = 0
    for name in FULL_EXTRAS:
        folder = state_dir / name
        if not folder.is_dir() or folder.is_symlink():
            continue
        for here, _, names in os.walk(folder):
            for file in names:
                try:
                    total += os.stat(os.path.join(here, file)).st_size
                    files += 1
                except OSError:
                    continue
    return files, total


#: How many files are summed at once while an export is checked.
HASH_WORKERS = max(2, min(8, os.cpu_count() or 2))


def _sums(paths: list[Path]) -> Iterator[str]:
    """The SHA-256 of each of *paths*, in their order, summed on
    :data:`HASH_WORKERS` threads.

    A few per thread are in hand at a time. ``pool.map`` would queue every
    file at once: a million of them on a large export, each with its own
    waiting task. Closed early (the first mismatch), what is queued is
    cancelled and only the sums under way are waited for. Use it with
    ``contextlib.closing`` so that happens at once.
    """
    ahead = iter(paths)
    with ThreadPoolExecutor(max_workers=HASH_WORKERS, thread_name_prefix="ninaivu-sum") as pool:
        pending = collections.deque(pool.submit(sha256_file, path)
                                    for path in itertools.islice(ahead, HASH_WORKERS * 4))
        try:
            while pending:
                digest = pending.popleft().result()
                following = next(ahead, None)
                if following is not None:
                    pending.append(pool.submit(sha256_file, following))
                yield digest
        finally:
            for waiting in pending:
                waiting.cancel()

#: How many files go by between two reports of how far a step is.
REPORT_EVERY = 200


def _stage_full(state_dir: Path, staged: Path,
                copied: Callable[[int], None] | None = None) -> bool:
    """Put :data:`FULL_EXTRAS` beside the staged databases. False if one
    that is there could not be. *copied* is told the size of each file.

    Outside the write lock: none of these is written under it, and linking a
    few hundred thousand thumbnails would hold every scan up behind it.
    """
    def copy(source: str, target: str) -> None:
        _link_or_copy(source, target)
        if copied is not None:
            try:
                copied(os.stat(target).st_size)
            except OSError:
                copied(0)

    for name in FULL_EXTRAS:
        source, target = state_dir / name, staged / name
        try:
            if source.is_dir() and not source.is_symlink():
                shutil.copytree(source, target, copy_function=copy)
            elif source.exists() or source.is_symlink():
                raise OSError(f"{name} is not a folder")
        except OSError as exc:
            log.error("export abandoned: could not copy %s: %s", name, exc)
            return False
    return True


def _counts(index: Path) -> dict[str, int]:
    """What a full export holds, said in its manifest so it can be shown
    before anything is unpacked."""
    counts: dict[str, int] = {}
    try:
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            for key, table in (("items", "assets"), ("profiles", "users"),
                               ("albums", "albums"), ("people", "people_clusters"),
                               ("faces", "faces"),
                               ("stories", "stories")):
                if table in tables:
                    counts[key] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    except sqlite3.Error as exc:
        log.warning("could not count what the export holds: %s", exc)
    return counts


class _Tally:
    """Files and bytes done in one step of :func:`_snapshot`, told to its
    *progress* every :data:`REPORT_EVERY` files and at the step's end."""

    def __init__(self, say: Callable[..., None], files: int, size: int) -> None:
        self.say, self.files_total, self.bytes_total = say, files, size
        self.step, self.files, self.bytes = "", 0, 0

    def start(self, step: str) -> None:
        if self.step:
            self._tell()
        self.step, self.files, self.bytes = step, 0, 0
        self._tell()

    def add(self, size: int) -> None:
        self.files += 1
        self.bytes += size
        if self.files % REPORT_EVERY == 0 or self.files == self.files_total:
            self._tell()

    def _tell(self) -> None:
        self.say(self.step, files_done=self.files, files_total=self.files_total,
                 bytes_done=self.bytes, bytes_total=self.bytes_total)


def _snapshot(state_dir: Path | str, out_dir: Path | str,
              leave_out: tuple[str, ...] = (),
              note: dict[str, Any] | None = None,
              blank_secrets: bool = False,
              full: bool = False,
              progress: Callable[..., None] | None = None) -> Path | None:
    """Write one verified bundle into *out_dir*. Returns its path, or None."""
    say = progress or (lambda step, **counts: None)
    state_dir = Path(state_dir)
    out_dir = Path(out_dir)
    if not state_dir.is_dir():
        log.warning("nothing to back up: %s is not there", state_dir)
        return None
    if not (state_dir / "index.db").is_file():
        log.error("backup abandoned: the library index is missing")
        return None

    # Owner-only where the disk keeps modes, and on Windows outside the state
    # folder made private the same way the state folder is.
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not _inside(out_dir, state_dir):
        from ..server.config import private_on_windows      # noqa: PLC0415
        private_on_windows(out_dir)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    archive = out_dir / f"{EXPORT_PREFIX if full else PREFIX}{stamp}_{uuid.uuid4().hex}.tar.gz"

    _clear_old_staging(state_dir)
    _clear_old_partials(out_dir)
    with tempfile.TemporaryDirectory(prefix=STAGING_PREFIX, dir=state_dir) as tmp:
        _claim_staging(Path(tmp))
        staged = Path(tmp) / "state"
        staged.mkdir()

        # Approval moves staged bytes and updates SQLite under this same lock,
        # so the copy is taken under it. Only the copy: hashing and gzipping
        # the bundle takes minutes, and every scan pass that writes waits on
        # this lock — held for the whole backup, an occasions rebuild queued
        # behind it for 84 minutes.
        from . import db
        files_total, bytes_total = _full_sizes(state_dir) if full else (0, 0)
        done = {"files": 0, "bytes": 0}
        say("copying", files_done=0, files_total=files_total,
            bytes_done=0, bytes_total=bytes_total)
        with db._write_lock:
            if not _stage(state_dir, staged, leave_out):
                return None

        def copied(size: int) -> None:
            done["files"] += 1
            done["bytes"] += size
            if done["files"] % REPORT_EVERY == 0:
                say("copying", files_done=done["files"], files_total=files_total,
                    bytes_done=done["bytes"], bytes_total=bytes_total)

        if full and not _stage_full(state_dir, staged, copied):
            return None
        blanked: list[str] = []
        if blank_secrets:
            try:
                blanked = _blank_settings_secrets(staged / "config.json")
            except OSError as exc:
                log.error("backup abandoned: %s", exc)
                return None

        manifest: dict[str, Any] = {
            # Which Ninaivu made it — read by nobody yet, but a person
            # looking at a bundle years on deserves the true answer.
            "version": __version__,
            "created_at": datetime.now().isoformat(),
            "source_state_dir": str(state_dir),
            "files": {},
        }
        if leave_out:
            # Said, so a person reading the bundle years on knows the key and
            # the sign-in were left out on purpose rather than lost.
            manifest["left_out"] = sorted(leave_out)
        if blank_secrets:
            # Every setting that held a secret, by name, never its value.
            manifest[BLANKED_HOME] = blanked
        if note:
            manifest["note"] = note
        if full:
            manifest["kind"] = FULL_KIND
            manifest["counts"] = _counts(staged / "index.db")
        everything = [path for path in staged.rglob("*") if path.is_file()]
        sizes = {path: path.stat().st_size for path in everything}
        files_total, bytes_total = len(everything), sum(sizes.values())
        tally = _Tally(say, files_total, bytes_total)
        tally.start("checking")
        # Several at a time: a full export is hundreds of thousands of small
        # thumbnails, where the time goes in opening each one, not in the sum.
        with closing(_sums(everything)) as sums:
            for path, digest in zip(everything, sums):
                manifest["files"][path.relative_to(staged).as_posix()] = {
                    "size": sizes[path], "sha256": digest}
                tally.add(sizes[path])
        (staged / "backup_manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8")
        try:
            # Every file, every size, the databases sound — but not every sum
            # again: they were worked out from these same files a moment ago,
            # and summing them twice was a third of an export's time.
            tally.start("verifying")
            verify_state(staged, checked=tally.add, hashes=False)
        except (ValueError, OSError, sqlite3.Error) as exc:
            log.error("backup abandoned: staged state is incomplete: %s", exc)
            return None

        pending = None
        try:
            # Build beside the destination so publication is one atomic rename.
            # Listings and retention must never see an unfinished bundle.
            with tempfile.NamedTemporaryFile(
                    dir=out_dir, prefix=PARTIAL_PREFIX, suffix=".tmp",
                    delete=False) as output:
                pending = Path(output.name)
                tally.start("packing")

                def packed(member: tarfile.TarInfo) -> tarfile.TarInfo:
                    if member.isfile():
                        tally.add(member.size)
                    return member

                # A full export is mostly thumbnails, which are compressed
                # already: the fastest level costs nothing in size. And no
                # hard-link members (dereference): two names for one file in
                # the state folder would make one, and a restore refuses them.
                # Deflated on several cores (utils/pgzip.py): level 9 on one
                # was most of the update copy's eight minutes. Still one
                # gzip member, so every reader, old Ninaivus too, reads it.
                with ParallelGzipWriter(output, 1 if full else 9,
                                        workers=HASH_WORKERS) as packer, \
                        tarfile.open(fileobj=packer, mode="w|",
                                     dereference=full) as tar:
                    tar.add(staged, arcname="state", filter=packed)
                output.flush()
                os.fsync(output.fileno())
            os.replace(pending, archive)
        except OSError as exc:
            log.error("could not write the backup bundle: %s", exc)
            return None
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)

    log.info("backup written: %s (%.1f MB)", archive.name,
             archive.stat().st_size / 1048576)
    return archive


# ---------------------------------------------------------------------------
# Checking a bundle can be restored
# ---------------------------------------------------------------------------
#
# The same checks tools/backup_restore.py makes before it replaces anything, so
# "this backup verified" means exactly "a restore of it would get past every
# check". They live here so Ninaivu can run them on its own backups, on a
# schedule, without anyone typing a command.

#: Where Ninaivu notes the result of the last check, beside the bundles.
VERIFIED_FILE = "last-verification.json"


def valid_state_path(name: str) -> bool:
    """Portable, relative names containing only the state a bundle carries."""
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        return False
    parts = name.split("/")
    if any(part in ("", ".", "..") or part.endswith((".", " ")) for part in parts):
        return False
    if PurePosixPath(name).is_absolute():
        return False
    allowed = (*DATABASES, *EXTRAS, *FULL_EXTRAS, "backup_manifest.json")
    return parts[0] in allowed and (
        len(parts) == 1 or parts[0] in _FOLDERS)


def safe_members(tar: tarfile.TarFile, dest: Path):
    """Split an archive's members into what is safe to extract and what is not.

    Belt-and-braces alongside ``filter="data"``: that filter is not on every
    Python this might run under, and a backup is not always read from a
    fully-trusted place. A member whose name resolves outside ``dest``, that is
    not a plain file or directory, or that repeats a name, is refused — Ninaivu's
    own bundles never contain one.
    """
    root = dest.resolve()
    safe, rejected, seen = [], [], set()
    for member in tar.getmembers():
        target = (dest / member.name).resolve()
        name = member.name.rstrip("/") if member.isdir() else member.name
        portable = (name == "state" and member.isdir()) or (
            name.startswith("state/") and valid_state_path(name[6:]))
        key = name.casefold()
        ok = portable and key not in seen and (
            member.isfile() or member.isdir()) and root in target.parents
        seen.add(key)
        (safe if ok else rejected).append(member)
    return safe, rejected


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate manifest key: {key}")
        result[key] = value
    return result


def verify_state(state: Path, checked: Callable[[int], None] | None = None,
                 *, hashes: bool = True) -> None:
    """ValueError unless *state* is exactly what its manifest says, and sound.
    *checked* is told the size of each file once its checksum matched.

    *hashes* False when every checksum was matched already as the files were
    written (:func:`extract_verified`, and an export, which has just worked
    them out from the same files): reading every file again only to come to
    the same sums doubled the time of both."""
    manifest = json.loads((state / "backup_manifest.json").read_text(encoding="utf-8"),
                          object_pairs_hook=_unique_object)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise ValueError("Manifest must contain a files object")
    files = manifest["files"]
    if "index.db" not in files:
        raise ValueError("Backup is missing its library index")
    actual = {p.relative_to(state).as_posix() for p in state.rglob("*")
              if p.is_file() and p != state / "backup_manifest.json"}
    if set(files) != actual:
        raise ValueError("Manifest does not exactly match the archived files")
    for name, meta in files.items():
        if not valid_state_path(name) or name == "backup_manifest.json":
            raise ValueError(f"Invalid manifest path: {name}")
        if not isinstance(meta, dict) or type(meta.get("size")) is not int:
            raise ValueError(f"Invalid file metadata: {name}")
        if (state / name).stat().st_size != meta["size"]:
            raise ValueError(f"Checksum or size mismatch: {name}")
    names = list(files)
    if hashes:
        # Several at a time, as the export sums them (_snapshot): the time in
        # a few hundred thousand thumbnails goes in opening each one. Matched
        # in the manifest's order, so *checked* hears them as before.
        # The first mismatch ends it: what was still queued is cancelled, not
        # summed to the end before the error is raised.
        with closing(_sums([state / name for name in names])) as sums:
            for name, digest in zip(names, sums):
                if digest != files[name].get("sha256"):
                    raise ValueError(f"Checksum or size mismatch: {name}")
                if checked is not None:
                    checked(files[name]["size"])
    elif checked is not None:
        for name in names:
            checked(files[name]["size"])
    for name in DATABASES:
        path = state / name
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
                if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError(f"Database integrity check failed: {name}")
                if name == "index.db" and conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='pending_uploads'").fetchone():
                    for key, filename in conn.execute(
                            "SELECT storage_key, filename FROM pending_uploads WHERE status='pending'"):
                        expected = f"pending-uploads/{key}/{filename}"
                        if expected not in files or not valid_state_path(expected):
                            raise ValueError("Backup is missing pending upload bytes")


def extract(archive: Path, dest: Path) -> Path:
    """Safely unpack *archive* into *dest*; returns the extracted state folder."""
    with tarfile.open(archive, "r:gz") as tar:
        members, rejected = safe_members(tar, dest)
        if rejected:
            raise ValueError(f"The archive contains {len(rejected)} unsafe or unexpected "
                             "entries (outside the restore directory, or not a plain file)")
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, members=members, filter="data")
        else:
            tar.extractall(dest, members=members)
    return dest / "state"


#: How much of a member is read at a time while it is unpacked and summed.
CHUNK = 1 << 20


def extract_verified(archive: Path | str, dest: Path,
                     unpacked: Callable[[int, int], None] | None = None) -> Path:
    """Unpack *archive* into *dest* and check every file against its manifest
    in the same pass; returns the extracted state folder.

    The same checks as :func:`safe_members`, :func:`extract` and
    :func:`verify_state` together, reading the archive once. Those read it
    three times over — every name first, then every byte to unpack it (a
    gzip stream cannot go back, so from the start again), then every unpacked
    file to sum it — and an import of a large library spent most of an hour
    doing so. *unpacked* is told ``(files done, files in the manifest)``.
    ValueError on anything that does not match; nothing is left that a
    restore would take for whole, since *dest* is the caller's to throw away.
    """
    root = Path(dest).resolve()
    root.mkdir(parents=True, exist_ok=True)
    base = str(root)
    manifest: dict[str, Any] | None = None
    summed: dict[str, tuple[int, str]] = {}
    seen: set[str] = set()
    made: set[str] = {base}
    total = 0
    # Per file, as little as possible: on 200,000 thumbnails the time goes in
    # what is done for each one, not in the bytes. No resolve() — a name
    # valid_state_path accepts has no "..", no root and no drive, and *dest*
    # is a new, empty folder this writes nothing but plain files and folders
    # into, so the name joined on is inside it — and each folder made once.
    with tarfile.open(archive, "r|gz") as tar:
        for member in tar:
            is_dir = member.isdir()
            name = member.name.rstrip("/") if is_dir else member.name
            key = name.casefold()
            portable = (name == "state" and is_dir) or (
                name.startswith("state/") and valid_state_path(name[6:]))
            if not portable or key in seen or not (member.isfile() or is_dir):
                raise ValueError("The archive contains unsafe or unexpected entries "
                                 "(outside the restore directory, or not a plain file)")
            seen.add(key)
            target = os.path.join(base, *name.split("/"))
            if is_dir:
                if target not in made:
                    os.makedirs(target, exist_ok=True)
                    made.add(target)
                continue
            folder = os.path.dirname(target)
            if folder not in made:
                os.makedirs(folder, exist_ok=True)
                made.add(folder)
            source = tar.extractfile(member)
            digest = hashlib.sha256()
            size = 0
            with open(target, "xb") as out:
                while source is not None and (chunk := source.read(CHUNK)):
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            relative = name[6:]
            if relative == "backup_manifest.json":
                with open(target, encoding="utf-8") as handle:
                    manifest = json.load(handle, object_pairs_hook=_unique_object)
                if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
                    raise ValueError("Manifest must contain a files object")
                total = len(manifest["files"])
                continue
            summed[relative] = (size, digest.hexdigest())
            if unpacked is not None:
                unpacked(len(summed), total)
    if manifest is None:
        raise ValueError("The archive has no manifest")
    files = manifest["files"]
    if set(files) != set(summed):
        raise ValueError("Manifest does not exactly match the archived files")
    for relative, (size, sha) in summed.items():
        meta = files[relative]
        if not isinstance(meta, dict) or meta.get("size") != size or meta.get("sha256") != sha:
            raise ValueError(f"Checksum or size mismatch: {relative}")
    state = root / "state"
    # The rest of the checks: the databases open and are sound, and what
    # waits to be uploaded is there. The sums were matched just now.
    verify_state(state, hashes=False)
    return state


def verify_bundle(archive: Path | str) -> dict[str, Any]:
    """Rehearse restoring *archive* without touching anything live.

    Unpacks it into a temporary folder, makes every check the restore tool
    makes, then opens the restored index the way Ninaivu would and counts what
    is in it — a bundle whose index cannot be read as a library is not a backup
    of one, whatever its checksums say.
    """
    archive = Path(archive)
    result: dict[str, Any] = {"bundle": archive.name, "at": time.time(), "ok": False,
                              "error": None, "assets": None, "profiles": None}
    try:
        with tempfile.TemporaryDirectory(prefix="ninaivu_verify_") as tmp:
            # One pass over the bundle: the same checks as extract() and
            # verify_state() together, which read it three times over — a
            # daily check of a large export took most of an hour that way.
            state = extract_verified(archive, Path(tmp) / "restore")
            index = state / "index.db"
            with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as conn:
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if "assets" not in tables:
                    raise ValueError("The restored index has no media table")
                result["assets"] = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
                if "users" in tables:
                    result["profiles"] = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        result["ok"] = True
    except (OSError, ValueError, tarfile.TarError, sqlite3.Error,
            EOFError, zlib.error) as exc:
        # A bundle cut short or damaged on its disk fails in gzip with
        # EOFError or zlib.error. Raised, it was a failed request and the
        # console went on showing the last good check.
        result["error"] = str(exc) or type(exc).__name__
    return result


def bundles(out_dir: Path | str) -> list[dict[str, Any]]:
    """Every bundle in *out_dir*, newest first."""
    out_dir = Path(out_dir)
    if not out_dir.is_dir():
        return []
    found = []
    for path in out_dir.glob(f"{PREFIX}*.tar.gz"):
        try:
            stat = path.stat()
        except OSError:
            continue
        found.append({"name": path.name, "path": str(path),
                      "at": stat.st_mtime, "bytes": stat.st_size})
    return sorted(found, key=lambda b: b["at"], reverse=True)


def latest(out_dir: Path | str) -> dict[str, Any] | None:
    found = bundles(out_dir)
    return found[0] if found else None


def _device(path: Path) -> int | None:
    """The storage device holding *path*, or None if that cannot be told.

    A backup folder may not exist until the first copy is written, so the
    nearest existing parent answers for it. Device 0 is what some network
    and virtual filesystems report for everything; treating it as an answer
    would call every share "the same drive" as every other.
    """
    try:
        candidate = path.resolve()
    except OSError:
        return None
    for folder in (candidate, *candidate.parents):
        try:
            device = os.stat(folder).st_dev
        except OSError:
            continue
        return device or None
    return None


def prune(out_dir: Path | str, keep: int) -> list[str]:
    """Keep the newest *keep* bundles and remove the rest.

    Deleting anything is done narrowly and on purpose: only files this module
    named, only in the folder it was told to use.
    """
    removed = []
    if keep <= 0:
        return removed
    for old in bundles(out_dir)[keep:]:
        try:
            Path(old["path"]).unlink()
            removed.append(old["name"])
        except OSError as exc:                          # noqa: PERF203
            log.warning("could not remove the old backup %s: %s", old["name"], exc)
    return removed


# ---------------------------------------------------------------------------
# How long the record-keeping is kept
# ---------------------------------------------------------------------------
#
# The sign-in record (the audit table) and the archive's run logs were kept
# for ever. The first holds every name somebody typed at the sign-in page,
# wrong ones included; the second every folder and file name an archive run
# looked at. A year of the one and the last fifty of the other answer every
# question anybody has asked of them, and they go into every backup.

#: Rows of the audit table older than this are removed.
AUDIT_KEEP_DAYS = 365
#: Archive run logs (state/archive-logs/run-*.log) beyond the newest this many.
ARCHIVE_LOGS_KEEP = 50
#: How often the keeper tidies them.
TIDY_EVERY = 24 * 3600


def tidy_records(cfg, now: float | None = None) -> dict[str, int]:
    """Remove audit rows past :data:`AUDIT_KEEP_DAYS`, archive run logs past
    the newest :data:`ARCHIVE_LOGS_KEEP` and storage-check rows nothing reads.
    Says how many audit rows and logs went."""
    now = time.time() if now is None else now
    removed = {"audit": 0, "archive_logs": 0}
    pruned = 0
    index = Path(getattr(cfg, "db_path", "") or Path(cfg.state_dir) / "index.db")
    if index.is_file():
        from . import db
        with db._write_lock, closing(sqlite3.connect(str(index), timeout=30.0)) as conn:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "audit" in tables:
                cursor = conn.execute("DELETE FROM audit WHERE at < ?",
                                      (now - AUDIT_KEEP_DAYS * 86400,))
                removed["audit"] = cursor.rowcount
                conn.commit()
            if "bitrot_records" in tables:
                # The storage check's older rows: each file's latest says all
                # anybody reads (db.prune_bitrot_records).
                pruned = db.prune_bitrot_records(conn)
    logs = Path(cfg.state_dir) / "archive-logs"
    found = []
    for path in logs.glob("run-*.log") if logs.is_dir() else ():
        try:
            if path.is_file() and not path.is_symlink():
                found.append((path.stat().st_mtime, path))
        except OSError:
            continue
    for _, path in sorted(found, reverse=True)[ARCHIVE_LOGS_KEEP:]:
        try:
            path.unlink()
            removed["archive_logs"] += 1
        except OSError as exc:                          # noqa: PERF203
            log.warning("could not remove the old archive log %s: %s", path.name, exc)
    if any(removed.values()) or pruned:
        log.info("tidied the old records: %d sign-in rows, %d archive logs, "
                 "%d old storage-check rows", removed["audit"],
                 removed["archive_logs"], pruned)
    return removed


#: After a scheduled bundle that failed (not written, or did not verify),
#: how long before the schedule tries again: an hour, doubling with each
#: failure in a row, to at most a day. A success starts it again at an hour.
RETRY_FIRST = lifecycle.RULES["backup_bundle"].retry_after
RETRY_MOST = lifecycle.RULES["backup_bundle"].retry_most


class BackupKeeper:
    """Runs :func:`snapshot` on a schedule, quietly.

    It skips a run when the databases and backed-up settings have not changed
    since the last bundle, and it never runs two at once.
    """

    def __init__(self, cfg) -> None:
        self.cfg = cfg
        #: The supervisor its loop runs on; Ninaivu gives it its own.
        self.supervisor = None
        self._running = threading.Lock()
        self.last_error: str | None = None
        self._tidied_at = 0.0
        #: When the schedule may try again after a failed bundle, and how long
        #: it waited last time (see :meth:`_failed`). Kept in memory: a
        #: restart trying once more straight away is no harm.
        self._retry_at = 0.0
        self._retry_wait = 0.0

    # -- where and how often ----------------------------------------------
    @property
    def folder(self) -> Path:
        chosen = getattr(self.cfg, "backup_dir", "") or ""
        return Path(chosen) if chosen else Path(self.cfg.state_dir) / "backups"

    @property
    def every(self) -> float:
        return float(getattr(self.cfg, "backup_every_hours", 24) or 0) * 3600

    @property
    def keep(self) -> int:
        return int(getattr(self.cfg, "backup_keep", 7) or 0)

    @property
    def busy(self) -> bool:
        """Is a bundle being made right now? Asked by the activity strip.

        Bundling copies every database and then restores the copy to check it,
        which on a large library is real disk work — and it used to happen
        with nothing on screen to say so.
        """
        return self._running.locked()

    # -- the loop ----------------------------------------------------------
    #: The thread it runs on, as before it moved to the supervisor.
    JOB = "ninaivu-backup"

    def start(self) -> None:
        if self.every <= 0:
            return
        # Not at start-up: the first minutes after a restart are the busiest
        # the machine gets, and a backup is the least urgent thing in them.
        # Then every quarter of an hour, asking `due()` — which is what keeps
        # it to one bundle per interval. The supervisor (server/supervisor.py)
        # keeps the loop; retry_most=0: a failed bundle is tried again at the
        # next look, as before, and _failed() spaces out the bundles.
        from ..server.supervisor import Job, every, supervisor_of  # noqa: PLC0415
        supervisor_of(self).add(Job(
            self.JOB, self._look, every(self.gap), log=log,
            failure="the scheduled backup failed", retry_most=0,
            progress=lambda: {"bundling": self.busy}))

    def stop(self, timeout: float = 5.0) -> None:
        from ..server.supervisor import supervisor_of            # noqa: PLC0415
        supervisor_of(self).stop_job(self.JOB, timeout)

    def gap(self) -> float:
        """The wait between looks, read afresh each round.

        Sleeping the whole interval after a look that found nothing due meant
        a server restarted every day never looked a second time, and a day's
        backup slid to two or more. And the console can set the interval to
        0 (off) while this runs: a wait of 0 then returned at once, forever,
        and held a CPU core until the next restart. Off still looks every
        quarter-hour, in case it is switched back on.
        """
        return min(self.every, 900) if self.every > 0 else 900

    def _look(self) -> None:
        """One look: tidy the records once a day, and bundle if it is due."""
        self._tidy_daily()
        try:
            if self.due():
                self.run()
        except Exception as exc:
            self.last_error = str(exc)
            self._failed()
            raise

    def _tidy_daily(self) -> None:
        """Run :func:`tidy_records` at most once a day, on this loop's thread.

        Here because this loop already wakes every quarter-hour. The
        record-keeping is not part of the backup: :func:`tidy_records` is
        safe to call from anywhere else that runs daily as well.
        """
        if time.time() - self._tidied_at < TIDY_EVERY:
            return
        self._tidied_at = time.time()
        try:
            tidy_records(self.cfg)
        except Exception:                               # noqa: BLE001
            log.exception("could not tidy the old records")

    def due(self) -> bool:
        """Is a bundle worth making now?"""
        if self.every <= 0:
            return False
        if time.time() < self._retry_at:
            return False                # a bundle failed a moment ago
        last = latest(self.folder)
        if not last:
            return True
        if time.time() - last["at"] < self.every:
            return False
        state_dir = Path(self.cfg.state_dir)
        # SQLite WAL writes need not touch the main database. Settings,
        # avatars and archive progress are also part of the backup contract.
        paths = [state_dir / name for name in DATABASES]
        paths += [state_dir / f"{name}-wal" for name in DATABASES]
        paths += [state_dir / name for name in EXTRAS]
        try:
            for path in paths:
                if not path.exists():
                    continue
                if path.stat().st_mtime > last["at"]:
                    return True
                if path.is_dir() and any(
                        child.stat().st_mtime > last["at"]
                        for child in path.rglob("*")):
                    return True
            return not (state_dir / "index.db").exists()
        except OSError:
            return True

    def run(self) -> Path | None:
        """Make one now, then check it restores. Safe from a route or the loop."""
        if not self._running.acquire(blocking=False):
            return None
        try:
            self.last_error = None
            try:
                # Checked when it is saved too (settings_groups), but a library
                # folder can be added after the backup folder was chosen.
                check_folder(self.folder, self.cfg)
            except ValueError as exc:
                self.last_error = str(exc)
                log.error("backup not written: %s", exc)
                return None
            state_dir = Path(self.cfg.state_dir)
            away = away_from_home(self.folder, state_dir)
            made = snapshot(state_dir, self.folder, leave_out=KEPT_HOME if away else (),
                            blank_secrets=away)
            if made:
                # Verify before pruning. The other way round, the oldest
                # *known-good* bundle went to make room for one not yet shown
                # to restore — with keep=1, the only good copy. A bundle that
                # fails its check is removed; the older ones stay.
                result = self._verify(made)
                if result["ok"]:
                    prune(self.folder, self.keep)
                    self._retry_at = self._retry_wait = 0.0
                else:
                    self._failed()
                    try:
                        made.unlink()
                    except OSError as exc:
                        log.warning("could not remove the failed backup %s: %s",
                                    made.name, exc)
                    self.last_error = f"the new backup did not verify: {result['error']}"
                    prune(self.folder, self.keep)
            else:
                self.last_error = "the snapshot could not be written"
                self._failed()
            return made
        finally:
            self._running.release()

    def _failed(self) -> None:
        """Put the next scheduled try off after a bundle that failed.

        A bundle that does not verify is removed, so the newest one on disk
        stays as old as it was and :meth:`due` said yes again at the next
        look, a quarter of an hour later. On a library whose bundle kept
        failing (a database that would not copy whole, a backup drive with a
        bad patch) that was the whole index copied and restored to a scratch
        folder ninety-six times a day, each time to fail the same way. Now it
        waits an hour, then two, then four, up to a day, until one succeeds.
        """
        wait = RETRY_FIRST if not self._retry_wait else min(RETRY_MOST, self._retry_wait * 2)
        self._retry_wait = wait
        self._retry_at = time.time() + wait

    def verify_latest(self) -> dict[str, Any] | None:
        """Rehearse a restore of the newest bundle now. None if one is being written."""
        last = latest(self.folder)
        if last is None:
            return {"ok": False, "error": "There is no backup to check yet.", "at": time.time(),
                    "bundle": None, "assets": None, "profiles": None}
        if not self._running.acquire(blocking=False):
            return None
        try:
            return self._verify(self.folder / last["name"])
        finally:
            self._running.release()

    def _verify(self, archive: Path) -> dict[str, Any]:
        result = verify_bundle(archive)
        if not result["ok"]:
            log.error("backup %s did not verify: %s", archive.name, result["error"])
        try:
            (self.folder / VERIFIED_FILE).write_text(json.dumps(result), encoding="utf-8")
        except OSError as exc:
            log.warning("could not record the backup check: %s", exc)
        return result

    def last_verification(self) -> dict[str, Any] | None:
        try:
            data = json.loads((self.folder / VERIFIED_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def shares_a_drive_with(self) -> list[str]:
        """What else lives on the drive the backups are written to.

        A copy on the same disk as the thing it copies survives a mistake but
        not the disk failing, and the default folder sits inside the state
        directory — so out of the box it is always on the same drive as the
        index. Saying so is the only way most households find out.
        """
        here = _device(self.folder)
        if here is None:
            return []
        shared = []
        if _device(Path(self.cfg.state_dir)) == here:
            shared.append("the library index")
        libraries = list(getattr(self.cfg, "libraries", None) or []) \
            or list(getattr(self.cfg, "roots", None) or [])
        if any(_device(Path(root)) == here for root in libraries if root):
            shared.append("the photo library")
        return shared

    def state(self) -> dict[str, Any]:
        """What the console shows."""
        last = latest(self.folder)
        return {
            "verified": self.last_verification(),
            "same_drive_as": self.shares_a_drive_with(),
            "folder": str(self.folder),
            "every_hours": self.every / 3600 if self.every else 0,
            "keep": self.keep,
            "running": self._running.locked(),
            "last": last,
            "count": len(bundles(self.folder)),
            "error": self.last_error,
        }
