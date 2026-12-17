"""Private upload staging and administrator-controlled publication."""
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import time

from ..archive.dates import to_timestamp
from ..storage import db, new_files
from ..storage import roots as roots_kit
from ..utils.filenames import portable_name
from ..utils.files import sync_file, sync_folder
from . import date_edit, scanner

log = logging.getLogger(__name__)


def stage(conn, cfg, upload, filename, root, scope, user_id, *,
          overrides=None, place=None, mtime=None):
    """Hold a file for an administrator to review before it joins the library.

    ``overrides`` replaces fields in the record built from the staged file, and
    ``place`` names the folder inside the library the file belongs in, relative
    to its root. Both exist for a derivative -- an edit saved back from the
    Playground -- which already knows where it goes and what it may be seen by,
    because the photograph it came from settled that. An ordinary upload knows
    neither and is filed by date on approval.

    ``mtime`` is the file's own modification time where the sender knows it —
    a phone backup does — so a photograph with no date inside it is dated
    from when it was taken rather than when it arrived.
    """
    storage_key = secrets.token_hex(20)
    base = Path(cfg.state_dir) / "pending-uploads"
    # A staging folder made just now is a new name in its parent, which must
    # last as well before the phone is told its file is safe.
    base_is_new = not base.exists()
    if base.is_symlink() or not base.resolve().is_relative_to(Path(cfg.state_dir).resolve()):
        raise ValueError("Upload storage must stay inside Ninaivu's state directory.")
    if not hasattr(upload, "link_into"):
        # A phone backup checked the space as it arrived (phone_backup.py);
        # an upload is written here first, and a family profile sending one
        # after another could otherwise fill the disk the index lives on.
        from .phone_backup import KEEP_FREE_BYTES             # noqa: PLC0415
        base.mkdir(parents=True, exist_ok=True)
        size = int(getattr(upload, "content_length", 0) or 0)
        if shutil.disk_usage(base).free - size < KEEP_FREE_BYTES:
            raise ValueError("There is not enough free space on the server for this file.")
    folder = base / storage_key
    folder.mkdir(parents=True, exist_ok=False)
    target = folder / filename
    try:
        if hasattr(upload, "link_into"):
            # A file already on this disk (a finished phone backup) is linked
            # into place rather than copied: a four-gigabyte video need not be
            # written twice.
            upload.link_into(target)
        else:
            with target.open("xb") as output:
                _write_keeping_free(upload, output, base)
        if mtime:
            os.utime(target, (mtime, mtime))
        _refuse_oversized(target)
        _refuse_playlists(target)
        _refuse_over_quota(conn, cfg, user_id, target.stat().st_size)
        record = scanner.build_record(folder, filename, target.stat(), cfg)
        if record["kind"] == "unknown":
            raise ValueError("This file is not recognised as supported media.")
        if overrides:
            record.update(overrides)
        # On disk before the record says it is held: a phone is told its file
        # is safe (STAGED) once this returns and may then free its own copy.
        # Without the syncs a power cut could lose a file both ends had let go
        # of (audit F3). The pieces as they arrive are not synced; a file cut
        # short is sent again from what is on disk.
        # Strict: a folder sync that failed is not a file that is safe (audit
        # R5, 26 Nov). The upload fails and the phone keeps its copy to send
        # again.
        sync_file(target)
        sync_folder(folder, strict=True)
        sync_folder(base, strict=True)
        if base_is_new:
            sync_folder(base.parent, strict=True)
        if place is not None:
            # Underscored keys are staging instructions for approve(); they are
            # not asset columns and db._normalise drops them on the way in.
            record["_place"] = place
        with db._write_lock:
            cur = conn.execute(
                "INSERT INTO pending_uploads(storage_key, filename, root, scope, uploaded_by, uploaded_at, record) "
                "VALUES(?, ?, ?, ?, ?, ?, ?)",
                (storage_key, filename, root, scope or "", user_id, time.time(), json.dumps(record)),
            )
            conn.commit()
        return {"id": cur.lastrowid, "filename": filename, "status": "pending",
                "creation_date": record["date_key"]}
    except BaseException:
        target.unlink(missing_ok=True)
        folder.rmdir()
        raise


#: How much of an upload is written between two looks at the free space.
SPACE_CHECK_EVERY = 16 * 1024 * 1024


def _write_keeping_free(upload, output, base) -> None:
    """Write *upload* to *output*, stopping with ValueError before the disk
    *base* is on falls under the free space kept (phone_backup.KEEP_FREE_BYTES).

    The look before writing goes by the size the upload says it is, and a
    browser's multipart part as a rule says nothing (Werkzeug gives 0): the
    whole file was written into the space kept for the index. So the space is
    looked at again as it is written, which also stops one of several uploads
    arriving at once when together they would cross the line.
    """
    from .phone_backup import KEEP_FREE_BYTES                 # noqa: PLC0415
    stream = getattr(upload, "stream", None)
    if not hasattr(stream, "read"):
        # Bytes already in hand (an edit saved back, a scanned print), whose
        # size the look before writing had.
        upload.save(output)
        return
    since_check = SPACE_CHECK_EVERY                           # look before the first piece
    while True:
        if since_check >= SPACE_CHECK_EVERY:
            if shutil.disk_usage(base).free - SPACE_CHECK_EVERY < KEEP_FREE_BYTES:
                raise ValueError("There is not enough free space on the server for this file.")
            since_check = 0
        piece = stream.read(1024 * 1024)
        if not piece:
            return
        output.write(piece)
        since_check += len(piece)


def waiting_bytes(conn, user_id) -> int:
    """How much this person has waiting for an administrator's approval."""
    row = conn.execute(
        "SELECT COALESCE(SUM(CAST(json_extract(record, '$.size') AS INTEGER)), 0) "
        "FROM pending_uploads WHERE uploaded_by=? AND status='pending'",
        (int(user_id),)).fetchone()
    return int(row[0] or 0)


def _refuse_over_quota(conn, cfg, user_id, size):
    """ValueError when this file would take a family member past what one
    person may have waiting (Config.upload_quota_gb).

    Only the free-space floor stood in the way before, so one profile, or a
    phone signed in to it, could fill the disk the index lives on with files
    nobody had approved. Approving or turning files away makes room again.
    """
    quota = int(getattr(cfg, "upload_quota_gb", 0) or 0)
    if quota <= 0 or user_id is None:
        return
    from ..server import auth                                # noqa: PLC0415
    user = auth.get_user(conn, int(user_id))
    if user is not None and user.is_admin:
        return
    limit = quota * 1024 ** 3
    if waiting_bytes(conn, user_id) + int(size) > limit:
        raise ValueError(
            f"You already have close to {quota} GB waiting for an administrator "
            f"to approve, the most one person may have waiting. Ask them to look "
            f"at your uploads, then send the rest.")


#: How text files that ffmpeg reads as a list of *other* files begin: an HLS
#: playlist, an ffconcat script, and the other text formats it detects by
#: their contents rather than their name. Any markup at all (``<``): a DASH
#: manifest needs no ``<?xml`` line — ``<MPD`` or a comment first is enough
#: for ffmpeg — and it follows the manifest's BaseURL to any file on disk, as
#: an IMF playlist does. No photograph, video or sound Ninaivu takes starts
#: with ``<``.
_PLAYLIST_STARTS = (b"#EXTM3U", b"ffconcat", b"#EXT-X-", b"[playlist]", b"<",
                    b"#EXTINF", b"[Reference]")


def _refuse_playlists(path):
    """Refuse an "upload" that is really a playlist naming other files.

    ffmpeg is held to reading files (``media.LOCAL_ONLY``), but a playlist
    saved as ``IMG_1.mp4`` names files too, and older ffmpeg builds (the ones a
    Raspberry Pi or an older Windows install has) follow it by its contents.
    The thumbnail and the playable copy made from it would then be somebody
    else's video: a hidden one, another library's, anything this account can
    read. A photograph or a video never starts with text like this.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(512)
    except OSError:
        return
    text = head.lstrip(b"\xef\xbb\xbf").lstrip().lower()
    if any(text.startswith(sign.lower()) for sign in _PLAYLIST_STARTS):
        raise ValueError("This file is not recognised as supported media.")


def _refuse_oversized(path):
    """Refuse a picture whose header declares more pixels than is safe to decode.

    Building the record decodes the picture, under the library's generous
    decompression-bomb limit — sized so real panoramas already on the disk
    still index. An upload is somebody else's bytes: a few-megabyte PNG can
    declare 50000 x 50000 pixels and cost gigabytes the moment it is decoded,
    and a family upload or a phone backup must not be able to do that to the
    server. Only the header is read here, and it is held to the lower limit for
    files that arrive in a request (safe_image.REQUEST_MAX_PIXELS, 250
    megapixels): a bomb declares far more than any camera takes, while a real
    200-megapixel photograph or a large scan must still get through. A RAW is
    left alone — it is indexed from the preview inside it, never decoded in
    full by Pillow — and so is anything Pillow does not open at all, a video
    among them.
    """
    from . import media, safe_image                        # noqa: PLC0415

    if media.is_raw(path):
        return
    try:
        safe_image.check_untrusted_file(path)
    except ValueError as error:
        raise ValueError("This picture is too large to be accepted.") from error


def get(conn, upload_id):
    row = conn.execute("SELECT * FROM pending_uploads WHERE id=?", (upload_id,)).fetchone()
    return dict(row) if row else None


def source_path(cfg, upload):
    base = (Path(cfg.state_dir) / "pending-uploads").resolve()
    path = base / upload["storage_key"] / upload["filename"]
    if not path.resolve().is_relative_to(base) or path.is_symlink():
        raise ValueError("Upload storage is unavailable.")
    return path


def _same_device(path, folder):
    """Whether a link from *path* into *folder* can work (same filesystem)."""
    return path.stat().st_dev == folder.stat().st_dev


def _library_for(cfg, upload) -> Path:
    """The library folder an approved upload is written into: its own, or the
    new-files folder when its own cannot be written (see new_files.py)."""
    return Path(new_files.destination(cfg, upload["root"])).resolve()


def _pre_copy(conn, cfg, upload_id, creation_date):
    """Copy a staged file onto the library's drive before any lock is taken.

    When Ninaivu's state directory and the library are on different drives the
    move is a full copy, and doing that inside the database write lock stalled
    every other writer — and, through ``BEGIN IMMEDIATE``, every other
    connection — for as long as a multi-gigabyte video took to copy. The copy
    goes to a hidden temporary name in the destination folder first; approval
    then only has to link it into place. ``None`` when no copy is needed or the
    upload cannot be approved anyway (approve() says why).
    """
    upload = get(conn, upload_id)
    if not upload or upload["status"] != "pending":
        return None
    try:
        record = json.loads(upload["record"])
        root = _library_for(cfg, upload)
        place = record.get("_place")
        key = creation_date or record.get("date_key") or ""
        folder = place if place is not None else "/".join(
            filter(None, [upload["scope"], key.replace("-", "/")]))
        dest_dir = root / folder
        if not dest_dir.resolve().is_relative_to(root):
            return None
        source = source_path(cfg, upload)
        dest_dir.mkdir(parents=True, exist_ok=True)
        if _same_device(source, dest_dir):
            return None
        staged = dest_dir / f".ninaivu-approve-{secrets.token_hex(8)}.part"
        date_edit.copy_exclusive(source, staged)
        return staged
    except (OSError, ValueError):
        return None


#: How far apart a still and its clip may arrive and still be taken for the
#: two halves of one live photo, when no phone backup says which phone sent
#: them.
COMPANION_WINDOW = 15 * 60


def _companions(conn, upload, folder):
    """The other halves of this upload: a live photo's still or clip, a RAW
    and its JPEG, sent by the same person into the same folder.

    Returns ``(stem, pending)``: the stem an already approved companion was
    filed under (``None`` when there is none), and the extensions of the
    companions still waiting, which must find their names free beside it.
    """
    mine = Path(upload["filename"])
    rows = conn.execute(
        "SELECT pu.id, pu.filename, pu.status, pu.uploaded_at, pu.record, "
        "a.rel_path FROM pending_uploads pu "
        "LEFT JOIN assets a ON a.id = pu.asset_id "
        "WHERE pu.id<>? AND pu.uploaded_by IS ? AND pu.root=? AND pu.scope=? "
        "AND pu.status IN ('pending', 'approved') AND pu.filename LIKE ? ESCAPE '\\'",
        (upload["id"], upload["uploaded_by"], upload["root"], upload["scope"],
         _like_prefix(mine.stem) + ".%"),
    ).fetchall()
    device = _device_of(conn, upload["id"])
    stem, pending = None, []
    for row in rows:
        other = Path(row["filename"])
        if other.stem.casefold() != mine.stem.casefold() or \
                other.suffix.casefold() == mine.suffix.casefold():
            continue
        theirs = _device_of(conn, row["id"])
        if device or theirs:
            if device != theirs:
                continue
        elif abs(float(row["uploaded_at"]) - float(upload["uploaded_at"])) > COMPANION_WINDOW:
            continue
        if row["status"] == "approved":
            if row["rel_path"] and Path(row["rel_path"]).parent.as_posix() == \
                    (Path(folder).as_posix() if folder else "."):
                stem = Path(row["rel_path"]).stem
        else:
            record = json.loads(row["record"] or "{}")
            if record.get("_place") is None:
                pending.append(other.suffix)
    return stem, pending


def _like_prefix(text):
    """*text* for the start of a LIKE pattern, its wildcards taken literally."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _device_of(conn, upload_id):
    """The phone a backed-up upload came from, or None for any other upload."""
    try:
        row = conn.execute("SELECT device_id FROM phone_backups WHERE upload_id=?",
                           (upload_id,)).fetchone()
    except sqlite3.OperationalError:              # no phone has ever backed up
        return None
    return row["device_id"] if row else None


def _free_target(conn, upload, root, home, dest_dir, folder):
    """The name an approved upload is filed under.

    Its own name when free; otherwise its stem with a random suffix, so a
    repeated filename never replaces an earlier upload. A live photo's still
    and clip arrive as two uploads and are approved one at a time, and Ninaivu
    pairs them by stem: suffixed independently, ``IMG_1.HEIC`` and
    ``IMG_1.MOV`` became two strangers. So the second half takes the stem the
    first was given, and the first only takes a stem that is free for the
    halves still waiting too. ``folder`` is ``None`` for a derivative, which
    has no companions.
    """
    # A name every disk the library may be on can hold: a phone's or a
    # browser's name with ":" in it wrote an NTFS alternate data stream, and
    # "?" cannot be created on exFAT. The name it arrived with stays in
    # pending_uploads.filename.
    name = Path(portable_name(upload["filename"], "upload"))

    def free(path):
        return not (path.exists() or path.is_symlink() or conn.execute(
            "SELECT 1 FROM assets WHERE root=? AND rel_path=?",
            (home, path.relative_to(root).as_posix()),
        ).fetchone())

    stem, pending = (None, []) if folder is None else _companions(conn, upload, folder)
    if stem is not None and free(dest_dir / f"{stem}{name.suffix}"):
        return dest_dir / f"{stem}{name.suffix}"
    candidate = name.stem
    while not (free(dest_dir / f"{candidate}{name.suffix}")
               and all(free(dest_dir / f"{candidate}{ext}") for ext in pending)):
        candidate = f"{name.stem}_{secrets.token_hex(6)}"
    return dest_dir / f"{candidate}{name.suffix}"


def approve(conn, cfg, upload_id, reviewer, creation_date=None):
    staged = _pre_copy(conn, cfg, upload_id, creation_date)
    try:
        return _approve(conn, cfg, upload_id, reviewer, creation_date, staged)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _approve(conn, cfg, upload_id, reviewer, creation_date, staged):
    moved = None
    with db._write_lock:
        conn.execute("BEGIN IMMEDIATE")
        try:
            upload = get(conn, upload_id)
            if not upload:
                raise ValueError("Upload not found.")
            if upload["status"] == "approved":
                conn.rollback()
                return db.get_asset(conn, upload["asset_id"])
            if upload["status"] != "pending":
                raise ValueError("This upload has already been reviewed.")
            if upload["root"] not in (cfg.libraries or [cfg.active_root]):
                raise ValueError("The upload's library is no longer configured.")
            if not roots_kit.root_present(upload["root"]):
                raise ValueError("The upload's library is unavailable.")
            # Its own library folder, or the new-files folder when that one
            # is read-only — an NTFS drive on a Mac.
            root = _library_for(cfg, upload)
            home = str(root)
            record = json.loads(upload["record"])
            # Staging instructions rather than asset columns; see stage().
            place = record.pop("_place", None)
            pinned = record.pop("_pin_visibility", False)
            colour_of = record.pop("_colour_of", None)
            edit_of = record.pop("_edit_of", None)
            key = creation_date or record.get("date_key")
            # A derivative keeps its source's date, and a library photograph is
            # allowed to have no date at all -- so only parse one when it is
            # actually going to be used, or an undated source could not be
            # edited and approved at all.
            # A derivative keeps the exact moment its source was taken, down to
            # the time of day. Re-confirming the same date in the review queue
            # must not quietly flatten that to midnight; only genuinely changing
            # the date re-dates the copy.
            dated = place is None or (bool(creation_date)
                                      and creation_date != record.get("date_key"))
            when = date_edit.parse_date(key) if dated else None
            # A derivative goes back beside the photograph it came from. Only an
            # ordinary upload, which has no place of its own yet, is filed by date.
            folder = place if place is not None else "/".join(
                filter(None, [upload["scope"], key.replace("-", "/")]))
            dest_dir = root / folder
            if not dest_dir.resolve().is_relative_to(root):
                raise ValueError("The destination must be inside the upload's library.")
            source = source_path(cfg, upload)
            target = _free_target(conn, upload, root, home, dest_dir,
                                  folder if place is None else None)
            dest_dir.mkdir(parents=True, exist_ok=True)
            if staged is not None and staged.parent == dest_dir and staged.exists():
                # Already on this drive, so publishing is a rename rather than
                # a copy. The staged original is removed only once the row is
                # committed.
                date_edit.publish_exclusive(staged, target)
                moved = None, target
            else:
                date_edit._move(source, target)
                moved = source, target
            record.update(root=home, rel_path=target.relative_to(root).as_posix(),
                          folder=folder, filename=target.name)
            if dated:
                record.update(captured_at=to_timestamp(when), date_key=key, date_source="manual")
            # The rules of the library it was meant for: that is the folder the
            # household set them on, wherever the file had to be written.
            rule = db.visibility_for_folder(db.folder_rules(conn, upload["root"]), folder)
            # A derivative already carries the visibility its source had, which
            # is narrower than the folder rule whenever the source was hidden by
            # hand or for explicit content. The folder must not widen it back.
            if rule is not None and not pinned:
                record.update(visibility=max(int(rule), 2 if record["kind"] in db.ADMIN_ONLY_KINDS else 0),
                              vis_source="folder")
            payload = db._normalise(record)
            columns = 'id, ' + ', '.join(db._ASSET_FIELDS)
            values = db.NEW_ASSET_ID + ', ' + ', '.join(f':{f}' for f in db._ASSET_FIELDS)
            cur = conn.execute(f"INSERT INTO assets ({columns}) VALUES ({values})", payload)
            asset_id = cur.lastrowid
            if edit_of:
                from ..storage import edits                            # noqa: PLC0415
                edits.record(conn, asset_id, int(edit_of), upload.get("uploaded_by"))
            if colour_of:
                # A colour copy of a black-and-white photograph (api_colour.py).
                conn.execute("INSERT OR REPLACE INTO colour_copies(asset_id, source_id, version, "
                             "made_by, made_at) VALUES (?,?,0,?,?)",
                             (asset_id, int(colour_of), upload.get("uploaded_by"), time.time()))
            conn.execute("UPDATE pending_uploads SET status='approved', reviewed_by=?, reviewed_at=?, asset_id=? WHERE id=?",
                         (reviewer, time.time(), asset_id, upload_id))
            conn.commit()
        except BaseException:
            conn.rollback()
            if moved:
                # Putting the file back is best effort: if that fails too, the
                # reason approval failed is still the error worth reporting,
                # and where the file was left is logged so it can be found.
                try:
                    if moved[0] is None:
                        moved[1].unlink(missing_ok=True)
                    else:
                        date_edit._move(moved[1], moved[0])
                except Exception:                  # noqa: BLE001
                    log.exception("upload %s: could not put %s back after a failed approval",
                                  upload_id, moved[1])
            raise
    if moved and moved[0] is None:
        # Published and committed; the staged original is no longer needed.
        try:
            source.unlink()
        except OSError:
            pass
    if moved:
        # Renamed or moved, the file is out of its staging folder now, and the
        # folder was being left behind, empty, one per upload.
        try:
            source.parent.rmdir()
        except OSError:
            pass
    return db.get_asset(conn, asset_id)


def reject(conn, cfg, upload_id, reviewer):
    """Refuse an upload: it never joins the library, and the file is deleted.

    The staged file goes, with the folder it was staged in and the preview
    thumbnails made for the queue. The record stays, marked rejected with who
    decided and when, so the audit trail says what happened to it. An upload
    already approved, or already refused, is left as it is.
    """
    from . import media                                    # noqa: PLC0415

    upload = get(conn, upload_id)
    if not upload:
        raise LookupError("There is no such upload.")
    if upload["status"] != "pending":
        raise ValueError(f"This upload was already {upload['status']}.")
    with db._write_lock:
        changed = conn.execute(
            "UPDATE pending_uploads SET status='rejected', reviewed_by=?, reviewed_at=? "
            "WHERE id=? AND status='pending'", (reviewer, time.time(), upload_id)).rowcount
        conn.commit()
    if not changed:
        raise ValueError("This upload was reviewed a moment ago.")
    path = source_path(cfg, upload)
    path.unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except OSError:
        pass
    thumb = json.loads(upload["record"] or "{}").get("thumb")
    if thumb:
        media.remove_thumbnails(cfg.thumbs_dir, thumb, cfg.thumb_sizes, cfg.thumb_format)
    return {"id": upload_id, "filename": upload["filename"], "status": "rejected"}
