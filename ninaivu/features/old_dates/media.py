"""Working out when an undated photograph was taken, from what the library
already knows.

A photograph with no camera date is shown under its file's clock, which says
when it was last copied, not when it was taken. Measured on one household's
library (203,644 photographs and videos, November 2026): 61,024 had no camera
date; 10,695 of those were Canon RAW files whose date Ninaivu did not read;
and 5,078 sat on a single day in May 2007, the day they were copied.

So this looks at each such photograph in turn, the cheapest and surest
evidence first:

1. **Read again.** A RAW's own date (``media.raw_exif``) and a date a newer
   rule finds in the file's name (``archive/dates.py``). Not a guess: what a
   full rescan would find, written as a rescan would write it.
2. **The same picture** elsewhere in the library with a camera date (the
   original of a copy that lost its EXIF): the duplicate group, or the very
   same perceptual hash.
3. **The name**: a year written in its folder or file name, today's or the
   one it was imported from (``archive.db``), such as "Wedding 1987".
4. **The camera's numbering**: ``IMG_0982`` between ``IMG_0979`` and
   ``IMG_0990``, both dated, was taken between them.
5. **The camera's years**: every dated photograph from a camera was taken
   2008-2011, so one from it dated 2024 is not from 2024.
6. **The people in it**: a named person's face compared with their faces in
   dated photographs; the closest of those say how old they were. A year of
   birth, where one is known, rules out anything before it.
7. **How it looks**: its SigLIP 2 picture compared with dated ones (the
   vectors search already keeps), and, for a photograph that looks old, the
   decade the model says it looks like.
8. **Its run**: photographs numbered in a row in the same folder and copied
   on the same day were taken together.

Each finding is evidence with a confidence; the strongest wins, the others
agreeing make it surer, and a person born after it rules it out. What is
offered is only what disagrees with the photograph's date now, and for a
photograph on a day hundreds of others share (a copy day) less evidence is
needed than for one alone on its day, whose file clock is usually right.

Nothing is changed but the index, and an estimate only once an administrator
accepts it (``storage.py``). Everything runs on this computer; nothing is sent
anywhere. ALL THE NUMBERS BELOW ARE JUDGEMENT, not measurement.
"""
from __future__ import annotations

import bisect
import logging
import math
import os
import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from ...archive import dates as capture_dates
from ...words import said

log = logging.getLogger(__name__)

#: Where a photograph's date comes from when it can be believed: what other
#: photographs are dated by.
KNOWN = ("exif", "container", "filename", "takeout-json", "manual")
#: Where it comes from when it is the file's clock, or a folder the archive
#: chose by that clock, or nothing at all: what is looked at.
WEAK = ("mtime", "created", "path", "none")
#: Makes of scanner and photo-lab machine: their EXIF date is the day a print
#: was scanned, not the day it was taken. Lower case, matched anywhere.
SCANNERS = ("scan", "canoscan", "lide", "perfection", "fastfoto", "plustek", "photomyne",
            "noritsu", "qss-", "frontier", "psc", "officejet", "ojj", "canon mf",
            "epson ds-", "epson es-", "epson ff-", "brother mfc", "brother dcp")
#: Not photographs anybody took: kept out of the timeline question altogether.
NOT_PHOTOS = (".gif", ".ico", ".svg", ".webp", ".png", ".bmp", ".psd")
NOT_PHOTO_NAMES = ("screenshot", "screen shot", "screen_shot", "wallpaper", "unsplash")
SCREEN_LINE = 0.5

#: A day this many weakly dated photographs share is a copy day: the
#: photographs' clocks say when they were copied, all at once.
PILE = 100
#: The least confidence offered, for a photograph on a copy day and for one
#: on a day of its own.
FLOOR_PILE = 0.3
FLOOR_ALONE = 0.55

#: Counters either side, and the days their dates may spread over.
COUNTER_WINDOW = 30
COUNTER_SPREAD_DAYS = 45
#: Dated photographs a camera needs before its years mean anything.
CAMERA_MIN = 20
#: Dated faces a person needs, and how many of the closest are asked.
FACES_MIN = 8
FACES_K = 7
#: Dated pictures compared against, at most, and how many of the closest.
LOOK_REFERENCES = 50_000
LOOK_K = 20
LOOK_CHUNK = 256
DECADES = tuple(range(1900, 2030, 10))

_COUNTER = re.compile(r"^([A-Za-z_]{1,8}?)[-_ ]?(\d{3,7})(?![0-9])")
_YEAR = re.compile(r"(?<![0-9A-Za-z])((?:19|20)\d{2})(?![0-9])")
_DECADE = re.compile(r"(?<![0-9A-Za-z])((?:19)?[2-9]0)'?s(?![A-Za-z0-9])", re.IGNORECASE)
_LAYOUT = re.compile(r"^(?:19|20)\d{2}$|^(?:0?[1-9]|1[0-2])$|^(?:0?[1-9]|[12]\d|3[01])$")
#: Camera names for a file that a year after them is only a counter (IMG_1987).
_COUNTER_WORDS = {"img", "dsc", "dscn", "dscf", "pict", "p", "sam", "mvi", "mg", "_mg", "scan",
                  "image", "photo", "pic", "dcp", "cimg", "hpim", "imag", "pxl", "vid", "mov",
                  "dji", "gopr", "wp", "kimg", "file", "scan_", "dsci", "sdc", "cam", "img_e"}


#: Why a date was offered, in the console's words (``i18n.t`` fills them in).
SAID_SAME = said("The same picture is in the library, dated {date}.")
SAID_DECADE_NAME = said("Its folder says the {decade}s: {name}")
SAID_YEAR_NAME = said("Its name says {year}: {name}")
SAID_TWIN = said("Another file numbered {number} by the camera was taken on {date}.")
SAID_BETWEEN = said("The camera numbered it between {first} ({before}) and {last} ({after}).")
SAID_CAMERA = said("Every dated photograph from the {camera} was taken {start} to {end}.")
SAID_FACES = said("{name} looks as they do in photographs from about {year}.")
SAID_LOOK_YEAR = said("It looks most like photographs from about {year}.")
SAID_LOOK_DECADE = said("It looks most like photographs from the {decade}s.")
SAID_ERA = said("It looks like a photograph from the {decade}s.")
SAID_BORN = said("{name} was born in {year}.")
SAID_PILE = said("{count} photographs share its date now: probably the day they were copied.")
SAID_RUN = said("It is numbered in a run with {count} photographs placed in about {year}.")


@dataclass
class Evidence:
    method: str
    day: date
    precision: str                  # day · month · year · decade
    confidence: float
    text: str                       # English, with {names} filled from args
    args: dict[str, Any] = field(default_factory=dict)

    @property
    def year(self) -> int:
        return self.day.year

    def span(self) -> tuple[int, int]:
        if self.precision == "decade":
            start = self.year - self.year % 10
            return start, start + 9
        return self.year, self.year

    def reason(self) -> dict[str, Any]:
        return {"method": self.method, "text": self.text, "args": self.args}


@dataclass
class Item:
    id: int
    root: str
    rel_path: str
    filename: str
    folder: str
    ext: str
    kind: str
    camera: str
    date_key: str
    date_source: str
    captured_at: float | None
    dup_group: str | None
    phash: str | None
    screen_score: float | None
    source_path: str = ""
    evidence: list[Evidence] = field(default_factory=list)

    @property
    def day(self) -> date | None:
        try:
            return date.fromisoformat(self.date_key[:10]) if self.date_key else None
        except ValueError:
            return None


def year_day(year: int) -> date:
    return date(int(year), 1, 1)


def decade_day(decade: int) -> date:
    return date(int(decade) + 5, 1, 1)


def is_scanner(camera: str) -> bool:
    low = (camera or "").lower()
    return bool(low) and any(word in low for word in SCANNERS)


def is_photo(item: Item) -> bool:
    """Whether this is a photograph somebody took, rather than a screenshot,
    a wallpaper or an icon: only those have a day in the family's life."""
    if item.kind != "picture":
        return False
    name = item.filename.lower()
    if item.ext.lower() in NOT_PHOTOS and not item.camera:
        return False
    if any(word in name for word in NOT_PHOTO_NAMES):
        return False
    return not (item.screen_score is not None and item.screen_score >= SCREEN_LINE)


def counter_of(filename: str) -> tuple[str, int] | None:
    """``IMG_0982.JPG`` → ``("IMG", 982)``: the camera's name for its files
    and its number, or None for a name that is not a camera's."""
    stem = os.path.splitext(os.path.basename(filename))[0]
    found = _COUNTER.match(stem)
    if not found:
        return None
    return found.group(1).upper().rstrip("_- ") or "_", int(found.group(2))


def name_years(path: str, *, layout: bool) -> list[tuple[str, int, str]]:
    """Years and decades written in a path's folder and file names, as
    ``(kind, year, the name it was in)``, kind ``year`` or ``decade``,
    the file's own name first and then its folders from the deepest.

    *layout*: the path is the library's own, whose leading ``YYYY/MM/DD``
    folders are the date it was filed under and so say nothing new. A year
    straight after a camera's name for its files (``IMG_1987``) is a counter.
    """
    parts = [p for p in re.split(r"[\\/]+", path) if p]
    if not parts:
        return []
    name, folders = parts[-1], parts[:-1]
    if layout:
        while folders and _LAYOUT.match(folders[0]):
            folders = folders[1:]
    # A volume or a home folder is not about the photograph.
    folders = [f for f in folders if not f.endswith(":") and f.lower() not in ("users", "volumes")]
    found: list[tuple[str, int, str]] = []
    this_year = datetime.now().year
    stem = os.path.splitext(name)[0]
    words = [w for w in re.split(r"[^0-9A-Za-z]+", stem) if w]
    counter = len(words) >= 2 and words[0].lower() in _COUNTER_WORDS and words[1].isdigit()
    if not counter and not stem.isdigit():
        for match in _YEAR.finditer(stem):
            year = int(match.group(1))
            if 1900 <= year <= this_year:
                found.append(("year", year, name))
    for folder in reversed(folders):
        for match in _YEAR.finditer(folder):
            year = int(match.group(1))
            if 1900 <= year <= this_year and not _LAYOUT.match(folder):
                found.append(("year", year, folder))
        for match in _DECADE.finditer(folder):
            text = match.group(1)
            decade = int(text) if len(text) == 4 else 1900 + int(text)
            found.append(("decade", decade, folder))
    return found


# ---------------------------------------------------------------------------
# reading the library
# ---------------------------------------------------------------------------

_COLUMNS = ("id", "root", "rel_path", "filename", "folder", "ext", "kind", "camera",
            "date_key", "date_source", "captured_at", "dup_group", "phash", "screen_score")


def read_items(conn: sqlite3.Connection, roots: Iterable[str]) -> list[Item]:
    roots = list(roots)
    if not roots:
        return []
    marks = ",".join("?" * len(roots))
    rows = conn.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM assets WHERE trashed=0 AND live_clip=0 "
        f"AND kind IN ('picture','video') AND root IN ({marks})", roots)
    return [Item(id=int(r[0]), root=r[1], rel_path=r[2] or "", filename=r[3] or "",
                 folder=r[4] or "", ext=(r[5] or "").lower(), kind=r[6], camera=r[7] or "",
                 date_key=r[8] or "", date_source=r[9] or "", captured_at=r[10],
                 dup_group=r[11], phash=r[12], screen_score=r[13]) for r in rows]


def split(items: list[Item]) -> tuple[list[Item], list[Item]]:
    """(the dated photographs others are dated by, the photographs looked at)."""
    known, asked = [], []
    for item in items:
        scanned = item.date_source == "exif" and is_scanner(item.camera)
        if item.date_source in KNOWN and not scanned and item.day is not None:
            known.append(item)
        elif (item.date_source in WEAK or scanned) and is_photo(item):
            asked.append(item)
    return known, asked


def source_paths(archive_db: Path | None, asked: list[Item]) -> None:
    """Fill in where each photograph was imported from, from the archive's
    record, read only and never changed."""
    if archive_db is None or not Path(archive_db).is_file() or not asked:
        return
    by_path = {os.path.normcase(os.path.join(i.root, i.rel_path)): i for i in asked}
    try:
        uri = "file:" + Path(archive_db).resolve().as_posix() + "?mode=ro"
        record = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            for dest, source in record.execute(
                    "SELECT destination_path, source_path FROM files "
                    "WHERE destination_path IS NOT NULL AND source_path IS NOT NULL"):
                item = by_path.get(os.path.normcase(str(dest)))
                if item is not None:
                    item.source_path = str(source)
        finally:
            record.close()
    except sqlite3.Error as exc:
        log.info("dates: the import record could not be read: %s", exc)


# ---------------------------------------------------------------------------
# 1. read again
# ---------------------------------------------------------------------------

def read_again(conn: sqlite3.Connection, asked: list[Item]) -> list[Item]:
    """Dates a newer Ninaivu reads that an older one did not: a RAW's own
    date and camera, and a date in the name (``FB_IMG_<milliseconds>``).
    Written as a rescan would write them (the photograph had no better date,
    and a person's date is never touched), and the photographs are dated
    photographs from then on. Returns those it dated."""
    from ...media import media                                     # noqa: PLC0415
    from ...storage import db                                      # noqa: PLC0415

    fixed: list[tuple[Item, float, str, str]] = []
    for item in asked:
        if item.date_source not in WEAK:
            continue
        found = None
        if media.is_raw(item.filename):
            info = media.raw_exif(Path(item.root) / item.rel_path)
            if info.get("captured_at"):
                found = (float(info["captured_at"]), "exif", info.get("camera") or "")
        if found is None:
            when = capture_dates.filename_date(item.filename)
            if when is not None:
                found = (capture_dates.to_timestamp(when), "filename", "")
        if found is not None:
            fixed.append((item, *found))
    if not fixed:
        return []
    done: list[Item] = []
    with db._write_lock:                                           # noqa: SLF001
        for item, stamp, source, camera in fixed:
            key = capture_dates.from_timestamp(stamp).strftime("%Y-%m-%d")
            cur = conn.execute(
                "UPDATE assets SET captured_at=?, date_key=?, date_source=?, "
                "camera=COALESCE(NULLIF(camera,''), NULLIF(?,'')) WHERE id=? AND date_source=?",
                (stamp, key, source, camera, item.id, item.date_source))
            if cur.rowcount:
                item.captured_at, item.date_key, item.date_source = stamp, key, source
                item.camera = item.camera or camera
                done.append(item)
        conn.commit()
    return done


# ---------------------------------------------------------------------------
# 2-5. what the library's names, numbers and copies say
# ---------------------------------------------------------------------------

def _telling(phash: str | None) -> bool:
    """Whether a perceptual hash can tell pictures apart: a blank, a flat
    colour or a black frame hashes to nearly all zeros or all ones, and every
    one of them matches every other."""
    try:
        bits = bin(int(str(phash), 16)).count("1")
    except (TypeError, ValueError):
        return False
    return 8 <= bits <= 56


def same_picture(known: list[Item], asked: list[Item]) -> None:
    """Dated from a copy of the same picture that kept its camera date. Only
    when every dated copy agrees on the day: a group whose copies were taken
    years apart is a look-alike, not the same photograph."""
    groups: dict[str, list[int]] = defaultdict(list)
    hashes: dict[str, list[int]] = defaultdict(list)
    for item in known:
        if item.kind != "picture":
            continue
        if item.dup_group:
            groups[item.dup_group].append(item.day.toordinal())
        if _telling(item.phash):
            hashes[item.phash].append(item.day.toordinal())
    for item in asked:
        days = (groups.get(item.dup_group) if item.dup_group else None) or \
               (hashes.get(item.phash) if _telling(item.phash) else None)
        if not days or max(days) - min(days) > 2:
            continue
        first = date.fromordinal(min(days))
        item.evidence.append(Evidence(
            "same", first, "day", 0.95,
            SAID_SAME, {"date": first.isoformat()}))


def names(asked: list[Item]) -> None:
    for item in asked:
        found = name_years(item.rel_path, layout=True)
        if item.source_path:
            found += name_years(item.source_path, layout=False)
        if not found:
            continue
        kind, year, where = found[0]
        in_file = where in (item.filename, os.path.basename(item.source_path or ""))
        if kind == "decade":
            item.evidence.append(Evidence("name", decade_day(year), "decade", 0.6,
                                          SAID_DECADE_NAME,
                                          {"decade": year, "name": where}))
        else:
            item.evidence.append(Evidence("name", year_day(year), "year", 0.85 if in_file else 0.8,
                                          SAID_YEAR_NAME,
                                          {"year": year, "name": where}))


def counters(known: list[Item], asked: list[Item]) -> None:
    """Dated from the photographs the camera numbered either side of it."""
    series: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for item in known:
        found = counter_of(item.filename)
        if found:
            series[found[0]].append((found[1], item.day.toordinal()))
    for rows in series.values():
        rows.sort()
    for item in asked:
        found = counter_of(item.filename)
        if not found or found[0] not in series:
            continue
        rows = series[found[0]]
        number = found[1]
        numbers = [n for n, _ in rows]
        lo = bisect.bisect_left(numbers, number - COUNTER_WINDOW)
        hi = bisect.bisect_right(numbers, number + COUNTER_WINDOW)
        near = rows[lo:hi]
        same = [d for n, d in near if n == number]
        below = [(n, d) for n, d in near if n < number]
        above = [(n, d) for n, d in near if n > number]
        if same and max(same) - min(same) <= 2 and not _out_of_line(near, number, same[0]):
            day = date.fromordinal(min(same))
            item.evidence.append(Evidence(
                "counter", day, "day", 0.9,
                SAID_TWIN,
                {"number": number, "date": day.isoformat()}))
            continue
        if not below or not above:
            continue
        (n0, d0), (n1, d1) = below[-1], above[0]
        days = [d for _, d in near]
        if d1 < d0 or max(days) - min(days) > COUNTER_SPREAD_DAYS:
            continue
        guess = round(d0 + (d1 - d0) * (number - n0) / (n1 - n0))
        spread = d1 - d0
        precision, confidence = ("day", 0.85) if spread <= 3 else \
            ("month", 0.75) if spread <= 31 else ("month", 0.65)
        item.evidence.append(Evidence(
            "counter", date.fromordinal(guess), precision, confidence,
            SAID_BETWEEN,
            {"first": n0, "last": n1, "before": date.fromordinal(d0).isoformat(),
             "after": date.fromordinal(d1).isoformat()}))


def _out_of_line(near: list[tuple[int, int]], number: int, day: int) -> bool:
    """Whether the numbers around a twin disagree with its date: the same
    number on another camera, years apart."""
    days = [d for n, d in near]
    return bool(days) and (max(days) - min(days) > COUNTER_SPREAD_DAYS * 4)


def camera_years(known: list[Item]) -> dict[str, tuple[int, int, int]]:
    """Each camera's years, as (from, median, to), from the 5th to the 95th
    of every hundred of its dated photographs."""
    years: dict[str, list[int]] = defaultdict(list)
    for item in known:
        if item.camera and not is_scanner(item.camera):
            years[item.camera].append(item.day.year)
    spans = {}
    for camera, found in years.items():
        if len(found) < CAMERA_MIN:
            continue
        found.sort()
        spans[camera] = tuple(found[min(len(found) - 1, int(share * len(found)))]
                              for share in (0.05, 0.5, 0.95))
    return spans


def cameras(spans: dict[str, tuple[int, int, int]], asked: list[Item]) -> None:
    for item in asked:
        span = spans.get(item.camera)
        now = item.day
        if span is None or (now is not None and span[0] <= now.year <= span[2]):
            continue
        item.evidence.append(Evidence(
            "camera", year_day(span[1]), "year", 0.55,
            SAID_CAMERA,
            {"camera": item.camera, "start": span[0], "end": span[2]}))


# ---------------------------------------------------------------------------
# 6. the people in it
# ---------------------------------------------------------------------------

def faces(conn: sqlite3.Connection, known: list[Item], asked: list[Item],
          stop: Callable[[], bool]) -> dict[int, list[tuple[str, int]]]:
    """Each looked-at photograph's year from its named people's faces; and,
    by photograph, the people in it with a known year of birth."""
    from ...models.faces import engine as faces_mod                 # noqa: PLC0415
    from ...storage import db                                       # noqa: PLC0415
    from ..then_and_now import storage as born_store                # noqa: PLC0415

    np = faces_mod.np
    if np is None:
        return {}
    model = db.face_model_in_use(conn)
    dim = faces_mod.embed_dim_of(model)
    year_of = {i.id: i.day.year for i in known}
    looked = {i.id: i for i in asked}
    names = {int(r[0]): r[1] for r in conn.execute("SELECT id, name FROM people_clusters")}
    born = born_store.born(conn)
    dated: dict[int, tuple[list, list[int]]] = defaultdict(lambda: ([], []))
    wanted: dict[int, list[tuple[int, Any]]] = defaultdict(list)
    for asset_id, person_id, blob in conn.execute(
            "SELECT asset_id, person_id, embedding FROM faces WHERE person_id IS NOT NULL "
            "AND source IN ('confirmed', 'auto')"):
        asset_id, person_id = int(asset_id), int(person_id)
        if asset_id in year_of:
            vector = faces_mod.unpack(blob, dim)
            if vector is not None:
                dated[person_id][0].append(vector)
                dated[person_id][1].append(year_of[asset_id])
        elif asset_id in looked:
            wanted[asset_id].append((person_id, blob))
    matrices = {pid: (np.vstack(v).astype("float32"), np.array(y, dtype="float32"))
                for pid, (v, y) in dated.items() if len(y) >= FACES_MIN}
    people_born: dict[int, list[tuple[str, int]]] = {}
    for asset_id, found in wanted.items():
        if stop():
            break
        guesses: list[tuple[float, float, float, str]] = []
        for person_id, blob in found:
            if person_id in born:
                people_born.setdefault(asset_id, []).append(
                    (names.get(person_id) or "", int(born[person_id])))
            if person_id not in matrices:
                continue
            vector = faces_mod.unpack(blob, dim)
            if vector is None:
                continue
            vectors, years = matrices[person_id]
            sims = vectors @ vector.astype("float32")
            top = np.argsort(-sims)[:FACES_K]
            weights = np.clip(sims[top], 0, None) ** 2
            if float(sims[top[0]]) < 0.3 or float(weights.sum()) <= 0:
                continue
            mean = float((years[top] * weights).sum() / weights.sum())
            spread = math.sqrt(float((weights * (years[top] - mean) ** 2).sum() / weights.sum()))
            guesses.append((mean, spread, float(weights.sum()), names.get(person_id) or ""))
        usable = [g for g in guesses if g[1] <= 5]
        if not usable:
            continue
        total = sum(g[2] for g in usable)
        year = round(sum(g[0] * g[2] for g in usable) / total)
        spread = min(g[1] for g in usable)
        confidence = 0.6 if spread <= 1.5 else 0.5 if spread <= 3 else 0.35
        confidence = min(0.75, confidence + 0.05 * (len(usable) - 1))
        best = max(usable, key=lambda g: g[2])
        looked[asset_id].evidence.append(Evidence(
            "faces", year_day(year), "year", confidence,
            SAID_FACES,
            {"name": best[3], "year": year}))
    return people_born


# ---------------------------------------------------------------------------
# 7. how it looks
# ---------------------------------------------------------------------------

def looks(conn: sqlite3.Connection, known: list[Item], asked: list[Item], engine: Any,
          stop: Callable[[], bool], progress: Callable[[int, int], None]) -> None:
    """The year of the dated pictures it looks most like, from the vectors
    search already keeps; and for one that looks old, the decade the model
    says it looks like (only with the model those vectors were made by)."""
    try:
        import numpy as np                                          # noqa: PLC0415
    except ImportError:
        return
    top = conn.execute("SELECT model, dim, COUNT(*) n FROM embeddings GROUP BY model, dim "
                       "ORDER BY n DESC LIMIT 1").fetchone()
    if top is None:
        return
    model, dim = top[0], int(top[1])
    asked_ids = {i.id: i for i in asked if i.kind == "picture"}
    year_of = {i.id: i.day.year for i in known if i.kind == "picture"}
    refs: list[int] = sorted(year_of)
    if len(refs) > LOOK_REFERENCES:
        step = len(refs) / LOOK_REFERENCES
        refs = [refs[int(k * step)] for k in range(LOOK_REFERENCES)]
    ref_set = set(refs)
    ref_vectors, ref_years, cand_vectors, cand_ids = [], [], [], []
    for asset_id, blob in conn.execute(
            "SELECT asset_id, vector FROM embeddings WHERE model=? AND dim=?", (model, dim)):
        asset_id = int(asset_id)
        if asset_id in ref_set:
            ref_vectors.append(np.frombuffer(blob, dtype="float32"))
            ref_years.append(year_of[asset_id])
        elif asset_id in asked_ids:
            cand_vectors.append(np.frombuffer(blob, dtype="float32"))
            cand_ids.append(asset_id)
    if not cand_ids:
        return
    eras = None
    if engine is not None and str(getattr(engine, "model_id", "") or "") == model \
            and callable(getattr(engine, "embed_texts", None)):
        try:
            texts = engine.embed_texts([f"a photograph taken in the {d}s" for d in DECADES])
            eras = np.asarray(texts, dtype="float32")
            if eras.shape[1] != dim:
                eras = None
        except Exception as exc:                                   # noqa: BLE001
            log.info("dates: the decades could not be put to the model: %s", exc)
            eras = None
    matrix = np.vstack(ref_vectors).astype("float32") if ref_vectors else None
    years = np.array(ref_years, dtype="float32")
    for start in range(0, len(cand_ids), LOOK_CHUNK):
        if stop():
            return
        chunk = np.vstack(cand_vectors[start:start + LOOK_CHUNK]).astype("float32")
        if matrix is not None and len(years) >= LOOK_K:
            sims = chunk @ matrix.T
            best = np.argpartition(-sims, LOOK_K - 1, axis=1)[:, :LOOK_K]
            for row, asset_id in enumerate(cand_ids[start:start + LOOK_CHUNK]):
                near = best[row]
                s = sims[row, near]
                if float(s.max()) < 0.5:
                    continue
                w = np.clip(s, 0, None) ** 4
                if float(w.sum()) <= 0:
                    continue
                order = np.argsort(years[near])
                cumulative = np.cumsum(w[order])
                median = int(years[near][order][int(np.searchsorted(cumulative, cumulative[-1] / 2))])
                agree = float(w[np.abs(years[near] - median) <= 1].sum() / w.sum())
                confidence = min(0.55, 0.2 + 0.35 * agree)
                if agree >= 0.5:
                    evidence = Evidence("look", year_day(median), "year", confidence,
                                        SAID_LOOK_YEAR,
                                        {"year": median})
                else:
                    decade = median - median % 10
                    evidence = Evidence("look", decade_day(decade), "decade", confidence * 0.8,
                                        SAID_LOOK_DECADE,
                                        {"decade": decade})
                asked_ids[asset_id].evidence.append(evidence)
        if eras is not None:
            scores = chunk @ eras.T * 50.0
            scores -= scores.max(axis=1, keepdims=True)
            chances = np.exp(scores)
            chances /= chances.sum(axis=1, keepdims=True)
            for row, asset_id in enumerate(cand_ids[start:start + LOOK_CHUNK]):
                pick = int(np.argmax(chances[row]))
                decade = DECADES[pick]
                if decade >= 2000:
                    continue           # a digital-looking photograph: the dated ones say more
                chance = float(chances[row, pick])
                asked_ids[asset_id].evidence.append(Evidence(
                    "era", decade_day(decade), "decade", min(0.45, 0.15 + 0.3 * chance),
                    SAID_ERA, {"decade": decade}))
        progress(min(start + LOOK_CHUNK, len(cand_ids)), len(cand_ids))


# ---------------------------------------------------------------------------
# 8. putting it together
# ---------------------------------------------------------------------------

def decide(item: Item, born: list[tuple[str, int]], *, pile: bool) -> dict[str, Any] | None:
    """The date to offer for *item*, or None when nothing is sure enough or
    what was found agrees with the date it has."""
    floor_year = max((year for _, year in born), default=0)
    usable = [e for e in item.evidence if e.span()[1] >= floor_year]
    if not usable:
        return None
    usable.sort(key=lambda e: -e.confidence)
    best = usable[0]
    confidence = best.confidence
    lo, hi = best.span()
    for other in usable[1:]:
        olo, ohi = other.span()
        if olo - 1 <= hi and lo <= ohi + 1:
            confidence += 0.1 * other.confidence
        elif other.confidence >= 0.5 and (olo > hi + 3 or ohi < lo - 3):
            confidence -= 0.15
    confidence = max(0.0, min(0.97, confidence))
    day = best.day
    if floor_year and day.year < floor_year:
        day = year_day(floor_year)
    if confidence < (FLOOR_PILE if pile else FLOOR_ALONE):
        return None
    now = item.day
    if now is not None:
        if best.precision in ("day", "month") and abs(day.toordinal() - now.toordinal()) <= 31:
            return None
        if best.precision == "year" and (now.year == day.year or (not pile and abs(now.year - day.year) < 2)):
            return None
        if best.precision == "decade" and lo <= now.year <= hi:
            return None
    reasons = [e.reason() for e in usable[:4]]
    if born:
        name, year = max(born, key=lambda b: b[1])
        reasons.append({"method": "born", "text": SAID_BORN,
                        "args": {"name": name, "year": year}})
    if pile:
        reasons.append({"method": "pile", "text": SAID_PILE, "args": {"count": pile}})
    return {"asset_id": item.id, "date_key": day.isoformat(),
            "captured_at": capture_dates.to_timestamp(datetime.combine(day, datetime.min.time())),
            "precision": best.precision, "confidence": confidence, "method": best.method,
            "reasons": reasons, "was_date_key": item.date_key,
            "was_captured_at": item.captured_at, "was_source": item.date_source}


def runs(asked: list[Item], decided: dict[int, dict[str, Any]], piles: Counter) -> None:
    """Photographs numbered in a row in one folder, on one copy day, were
    taken together: one with no date of its own takes its run's."""
    groups: dict[tuple[str, str, str], list[tuple[int, Item]]] = defaultdict(list)
    for item in asked:
        found = counter_of(item.filename)
        if found and piles[item.date_key] >= PILE:
            groups[(item.folder, item.date_key, found[0])].append((found[1], item))
    for members in groups.values():
        members.sort(key=lambda m: m[0])
        run: list[Item] = []
        last = None
        for number, item in members + [(None, None)]:
            if item is not None and last is not None and number - last <= 3:
                run.append(item)
            else:
                _spread(run, decided, piles)
                run = [item] if item is not None else []
            last = number


def _spread(run: list[Item], decided: dict[int, dict[str, Any]], piles: Counter) -> None:
    placed = [decided[i.id] for i in run if i.id in decided]
    if len(run) < 3 or len(placed) < 2:
        return
    years = sorted((int(p["date_key"][:4]), p["confidence"]) for p in placed)
    total = sum(c for _, c in years)
    middle, seen = years[-1][0], 0.0
    for year, chance in years:
        seen += chance
        if seen >= total / 2:
            middle = year
            break
    agree = sum(c for y, c in years if abs(y - middle) <= 1) / total
    if agree < 0.6:
        return
    confidence = min(0.6, 0.9 * max(c for _, c in years))
    day = year_day(middle)
    for item in run:
        if item.id in decided or (item.day is not None and item.day.year == middle):
            continue
        decided[item.id] = {
            "asset_id": item.id, "date_key": day.isoformat(),
            "captured_at": capture_dates.to_timestamp(datetime.combine(day, datetime.min.time())),
            "precision": "year", "confidence": confidence, "method": "run",
            "reasons": [{"method": "run", "text": SAID_RUN,
                         "args": {"count": len(placed), "year": middle}},
                        {"method": "pile", "text": SAID_PILE,
                         "args": {"count": piles[item.date_key]}}],
            "was_date_key": item.date_key, "was_captured_at": item.captured_at,
            "was_source": item.date_source}


# ---------------------------------------------------------------------------
# the whole look, in the background
# ---------------------------------------------------------------------------

_state: dict[str, Any] = {"running": False, "stage": "", "value": 0, "max": 0,
                          "finished_at": None, "error": "", "summary": {}}
_lock = threading.Lock()
_stop = threading.Event()


def status() -> dict[str, Any]:
    with _lock:
        return dict(_state, summary=dict(_state["summary"]))


def _set(**values: Any) -> None:
    with _lock:
        _state.update(values)


def stop() -> None:
    _stop.set()


def look(conn: sqlite3.Connection, roots: Iterable[str], *, archive_db: Path | None = None,
         engine: Any = None) -> dict[str, Any]:
    """Look at every undated photograph once and keep the dates found
    (``storage.keep``). Returns what was found, by method."""
    from . import storage                                           # noqa: PLC0415

    started = time.monotonic()
    _set(stage="reading", value=0, max=0)
    items = read_items(conn, roots)
    known, asked = split(items)
    source_paths(archive_db, asked)
    _set(stage="reading again", max=len(asked))
    reread = read_again(conn, asked)
    if reread:
        again = {i.id for i in reread}
        known += reread
        asked = [i for i in asked if i.id not in again]
    piles = Counter(i.date_key for i in asked if i.date_source in WEAK and i.date_key)
    _set(stage="names and numbers")
    same_picture(known, asked)
    names(asked)
    counters(known, asked)
    cameras(camera_years(known), asked)
    _set(stage="faces")
    born = faces(conn, known, asked, _stop.is_set)
    _set(stage="looks", value=0, max=len(asked))
    looks(conn, known, asked, engine, _stop.is_set, lambda v, m: _set(value=v, max=m))
    if _stop.is_set():
        return {"stopped": True}
    decided: dict[int, dict[str, Any]] = {}
    for item in asked:
        pile = piles[item.date_key] if piles[item.date_key] >= PILE else 0
        found = decide(item, born.get(item.id, []), pile=pile)
        if found is not None:
            decided[item.id] = found
    runs(asked, decided, piles)
    storage.forget_waiting(conn)
    storage.keep(conn, decided.values())
    summary = {
        "looked_at": len(asked) + len(reread), "read_again": len(reread),
        "found": len(decided), "by_method": dict(Counter(d["method"] for d in decided.values())),
        "copy_days": sorted(((k, n) for k, n in piles.items() if n >= PILE),
                            key=lambda kn: -kn[1])[:10],
        "seconds": round(time.monotonic() - started, 1),
    }
    log.info("dates: looked at %d photographs, read %d again, found %d dates in %.0f s",
             summary["looked_at"], len(reread), len(decided), summary["seconds"])
    return summary


def start(open_conn: Callable[[], sqlite3.Connection], roots: list[str], *,
          archive_db: Path | None = None, engine: Any = None) -> bool:
    """Run :func:`look` on a thread of its own; False if one is running."""
    with _lock:
        if _state["running"]:
            return False
        _state.update(running=True, stage="starting", value=0, max=0, error="")
    _stop.clear()

    def run() -> None:
        try:
            summary = look(open_conn(), roots, archive_db=archive_db, engine=engine)
            _set(summary=summary, error="")
        except Exception as exc:                                    # noqa: BLE001
            log.exception("dates: the look failed")
            _set(error=str(exc))
        finally:
            _set(running=False, stage="", finished_at=time.time())

    threading.Thread(target=run, name="old-dates", daemon=True).start()
    return True
