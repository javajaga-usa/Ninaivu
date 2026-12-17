"""On the Primary: sending the originals to the Secondary, each one checked.

A run goes through every library folder that is plugged in, a few hundred
files at a time. For each group it asks the Secondary which it already keeps
(the same path, size and fingerprint), and sends the rest one by one, each
as it is on the disk. The Secondary keeps a file only when what arrived has
the fingerprint the Primary named (:mod:`.hold`); a file that changed while
it was read is not kept, and goes again next run.

Only reads here: no original on this computer is opened for writing, moved
or removed. Fingerprints missing from the index are worked out and stored
there, as ``content_fingerprints`` would. What the Secondary confirmed is
written to ``mugil-sent.db`` in the state folder, which later stages read
before they answer for an original that is kept there.

It makes way for the household like the cloud backup does (the ``upload``
hold of server/workload.py), and on its own runs every
``mugil_copy_every_hours``.
"""

from __future__ import annotations

import contextlib
import functools
import http.client
import json
import logging
import os
import sqlite3
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlencode, urlsplit

from .. import lifecycle
from .. import __version__
from . import PRIMARY, pairing, role
from ..storage import fingerprints, library_id

log = logging.getLogger(__name__)

#: Files asked about at a time.
GROUP = 200
#: Files sent at once (Courier._send_many). The Secondary writes and syncs
#: each to its disk before it answers; a few under way keep the network busy
#: while it does, without crowding a home network or a small computer.
SEND_AT_ONCE = 4

#: How long one request may take to start answering, in seconds.
TIMEOUT = 60

#: How often the keeper looks at whether a run is owed, in seconds.
LOOK_EVERY = 10 * 60.0

#: After pairing, how long before the first copy starts by itself, in
#: seconds: long enough for the Secondary's household to say the library is
#: to be copied there by hand instead (mugil/adopt.py).
FIRST_COPY_AFTER = 60.0

#: After a run that did not finish, how long before one is tried by itself.
RETRY_AFTER = lifecycle.RULES["secondary"].retry_after

#: How often the keeper asks after the Secondary between runs, and how long
#: it may go unseen, or how full its disk may be, before somebody is told.
ASK_AFTER_EVERY = 60 * 60.0
AWAY_TOO_LONG = 24 * 60 * 60.0
NEARLY_FULL = 0.05

#: While the Secondary is away: the first wait before asking again, and the
#: longest, in seconds. It doubles in between.
AWAY_FIRST, AWAY_LONGEST = 30.0, 10 * 60.0
#: While it is away, how often the Primary looks for it at another address
#: (Courier._find_again), in seconds.
FIND_EVERY = 5 * 60.0

#: Answers that mean the Secondary is away (switched off, asleep, restarting,
#: off the network) rather than that it refused: the run waits for it.
AWAY = (0, 502, 503, 504)

#: The Secondary is taking in a copy of the library made by hand
#: (mugil/adopt.py): the run waits, as for one that is away, without
#: saying it is away.
NOT_YET = 425

#: The record of what the Secondary confirmed, in the state folder.
SENT = "mugil-sent.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sent (
    root     TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    size     INTEGER NOT NULL,
    mtime    REAL NOT NULL,
    algo     TEXT NOT NULL,
    digest   TEXT NOT NULL,
    sent_at  REAL NOT NULL,
    PRIMARY KEY (root, rel_path)
);
CREATE TABLE IF NOT EXISTS libraries (
    root    TEXT PRIMARY KEY,
    library TEXT NOT NULL,
    name    TEXT NOT NULL
);
"""


class PartnerError(Exception):
    """The Secondary could not be reached, or said no."""

    def __init__(self, message: str, status: int = 0,
                 answer: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.answer = answer or {}

    @property
    def replaced(self) -> bool:
        """The Secondary follows another Primary now: the index moved to it
        (pairing.py, "Moving the Primary")."""
        return self.status == 409 and bool(self.answer.get("replaced"))


@functools.lru_cache(maxsize=8)
def _tls_context(ca: str | None) -> ssl.SSLContext:
    """How the other computer's certificate is checked over HTTPS.

    With *ca*, the home authority it was paired with (pairing.ca_fingerprint),
    that authority is the only one trusted: the system's are not loaded, and
    a certificate it did not issue is refused. Its name is not checked
    against the address, because the address changes (another network,
    Tailscale) while only that computer holds the authority's key. Without
    one, the usual check: the system's authorities and the name."""
    if not ca:
        return ssl.create_default_context()
    context = ssl.create_default_context(cadata=ca)
    context.check_hostname = False
    return context


class Partner:
    """The Secondary, spoken to as one Ninaivu speaks to another."""

    def __init__(self, url: str, key: str | None = None, *, timeout: float = TIMEOUT,
                 ca: str | None = None) -> None:
        parts = urlsplit(str(url or "").strip().rstrip("/"))
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PartnerError("Give the other computer's console address, such as http://linux-pc:3000.")
        self.url = f"{parts.scheme}://{parts.netloc}"
        self._parts = parts
        self.key = key
        self.timeout = timeout
        # The authority it was paired with, when it serves HTTPS with its own.
        self.ca = ca if ca is not None else pairing.pinned_ca(key)

    def _connection(self) -> http.client.HTTPConnection:
        if self._parts.scheme == "https":
            return http.client.HTTPSConnection(self._parts.hostname, self._parts.port,
                                               timeout=self.timeout,
                                               context=_tls_context(self.ca or None))
        return http.client.HTTPConnection(self._parts.hostname, self._parts.port,
                                          timeout=self.timeout)

    def request(self, method: str, path: str, *, query: dict[str, Any] | None = None,
                body: Any = None, length: int | None = None, digest: str | None = None,
                headers: dict[str, str] | None = None, signed: bool = True) -> dict[str, Any]:
        target = path + (f"?{urlencode(query, quote_via=quote)}" if query else "")
        sending = dict(headers or {})
        # Not a browser page: the console's cross-origin guard lets a script
        # through when it says so (ninaivu/__init__.py).
        sending["X-Requested-With"] = "ninaivu-mugil"
        sending["X-Ninaivu-Version"] = __version__
        if body is None or isinstance(body, (bytes, dict, list)):
            data = b"" if body is None else (
                body if isinstance(body, bytes) else json.dumps(body).encode())
            if isinstance(body, (dict, list)):
                sending["Content-Type"] = "application/json"
            sending["Content-Length"] = str(len(data))
            digest = digest or pairing.body_digest(data)
        else:
            data = body
            sending["Content-Length"] = str(length)
        if signed:
            if not self.key:
                raise PartnerError("This computer is not paired with another.")
            sending.update(pairing.signed_headers(self.key, method, target, digest or ""))
        conn = self._connection()
        try:
            conn.request(method, target, body=data, headers=sending)
            response = conn.getresponse()
            raw = response.read(4 * 1024 * 1024)
        except (OSError, http.client.HTTPException) as exc:
            raise PartnerError(f"The other computer did not answer: {exc}") from exc
        finally:
            conn.close()
        try:
            answer = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            answer = {}
        if response.status >= 400:
            said = (answer or {}).get("refused") or (answer or {}).get("error")
            raise PartnerError(str(said or f"HTTP {response.status}"),
                               response.status, answer if isinstance(answer, dict) else None)
        return answer if isinstance(answer, dict) else {"answer": answer}

    def move_to(self, url: str) -> None:
        """Speak to the Secondary at *url* from now on (Courier._find_again)."""
        parts = urlsplit(str(url or "").strip().rstrip("/"))
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PartnerError("Not an address.")
        self.url = f"{parts.scheme}://{parts.netloc}"
        self._parts = parts

    def download(self, path: str, *, query: dict[str, Any], write: Callable[[bytes], Any]) -> int:
        """GET *path* and hand its body to *write* a piece at a time; the bytes."""
        target = path + (f"?{urlencode(query, quote_via=quote)}" if query else "")
        if not self.key:
            raise PartnerError("This computer is not paired with another.")
        sending = {"X-Requested-With": "ninaivu-mugil",
                   **pairing.signed_headers(self.key, "GET", target, pairing.body_digest(b""))}
        conn = self._connection()
        got = 0
        try:
            try:
                conn.request("GET", target, headers=sending)
                response = conn.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                raise PartnerError(f"The other computer did not answer: {exc}") from exc
            if response.status >= 400:
                raw = response.read(64 * 1024)
                try:
                    said = (json.loads(raw.decode("utf-8")) or {}).get("refused")
                except ValueError:
                    said = None
                raise PartnerError(str(said or f"HTTP {response.status}"), response.status)
            while True:
                try:
                    chunk = response.read(1024 * 1024)
                except (OSError, http.client.HTTPException) as exc:
                    raise PartnerError(f"The other computer stopped answering: {exc}") from exc
                if not chunk:
                    break
                got += len(chunk)
                # This computer's own disk failing is an OSError, not the other's.
                write(chunk)
        finally:
            conn.close()
        return got


@contextlib.contextmanager
def sent_record(state_dir: str | Path):
    conn = sqlite3.connect(Path(state_dir) / SENT, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


def move_root(state_dir: str | Path, old: str, new: str) -> dict[str, int]:
    """The library at *old* is now at *new* (storage/reroot.py): what the
    Secondary confirmed of it, and which of its libraries it is, go with it.
    Left at the old path, an original let go of could not be sent for, and
    the next run sent the whole library again as if it were a new one."""
    if not (Path(state_dir) / SENT).exists():
        return {}
    counts: dict[str, int] = {}
    with sent_record(state_dir) as conn:
        for table in ("sent", "libraries"):
            moved = conn.execute(f"UPDATE OR IGNORE {table} SET root=? WHERE root=?",
                                 (str(new), str(old))).rowcount
            conn.execute(f"DELETE FROM {table} WHERE root=?", (str(old),))
            if moved:
                counts[f"mugil {table}.root"] = int(moved)
    return counts


def confirmed(state_dir: str | Path, root: str) -> dict[str, Any]:
    """How many files of *root* the Secondary has confirmed, and their bytes."""
    if not (Path(state_dir) / SENT).exists():
        return {"files": 0, "bytes": 0}
    with sent_record(state_dir) as conn:
        row = conn.execute("SELECT COUNT(*) AS files, COALESCE(SUM(size), 0) AS bytes "
                           "FROM sent WHERE root=?", (str(root),)).fetchone()
    return {"files": row["files"], "bytes": row["bytes"]}


def _paired_secondary(hello: dict[str, Any]) -> dict[str, Any]:
    """*hello* when it came from the Secondary, ready or not."""
    if hello.get("role") != "secondary":
        raise PartnerError("The computer at that address is not the Secondary any more.", 409)
    return hello


def _ready(hello: dict[str, Any]) -> dict[str, Any]:
    """*hello* when the Secondary can keep originals now.

    A Secondary that is no longer one is a reason to stop; one whose
    originals disk is unplugged is away, and is waited for like a computer
    that is switched off."""
    if hello.get("role") != "secondary":
        raise PartnerError("The computer at that address is not the Secondary any more.", 409)
    if not hello.get("originals_ready"):
        raise PartnerError("The Secondary's originals folder cannot be reached.", 503)
    if (hello.get("manual") or {}).get("state", "ready") != "ready":
        raise PartnerError("The Secondary is still taking in a copy made by hand.", NOT_YET)
    return hello


def _still_to_send(conn: sqlite3.Connection, state_dir, roots: list[str]) -> int:
    """Bytes of the library the Secondary has not confirmed yet, about."""
    total = 0
    for root in roots:
        row = conn.execute("SELECT COALESCE(SUM(size), 0) FROM assets WHERE root=? AND trashed=0",
                           (str(root),)).fetchone()
        total += int(row[0] or 0) - int(confirmed(state_dir, root)["bytes"])
    return max(0, total)


class Courier:
    """Sends this computer's originals to the Secondary it is paired with."""

    def __init__(self, cfg, connect_db: Callable[[], sqlite3.Connection], *,
                 hold: Callable[[], str | None] | None = None,
                 partner: Callable[[str, str], Partner] = Partner,
                 notify: Callable[[str, str, str], None] | None = None,
                 file_backups: Callable[[sqlite3.Connection, int], Any] | None = None) -> None:
        self.cfg = cfg
        self.file_backups = file_backups
        self.connect_db = connect_db
        self.hold = hold or (lambda: None)
        self.partner = partner
        self.notify = notify or (lambda event, summary, detail: None)
        self._asked_at = 0.0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        #: The supervisor its keeper runs on; Ninaivu gives it its own.
        self.supervisor = None
        self._progress: dict[str, Any] = {}
        self.last: dict[str, Any] = {}
        self._first_copy_at = 0.0
        #: Set by soon(): the next look is for the first copy only.
        self._nudged = False

    # -- what it is doing ----------------------------------------------------

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"running": self.running, "progress": dict(self._progress),
                    "last": dict(self.last), "next_at": self.next_at(),
                    "every_hours": float(getattr(self.cfg, "mugil_copy_every_hours", 0) or 0)}

    def next_at(self) -> float:
        """When :meth:`owed` turns true by the clock alone, or 0 when the
        originals are sent only when asked, or cannot be sent from here."""
        every = float(getattr(self.cfg, "mugil_copy_every_hours", 0) or 0) * 3600
        if every <= 0 or role(self.cfg) != PRIMARY:
            return 0.0
        if self._first_copy_at:
            return self._first_copy_at
        last = self.last.get("finished") or 0
        if not last:
            return 0.0
        wait = every if self.last.get("complete", True) else min(every, RETRY_AFTER)
        return float(last) + wait

    def ready(self) -> str | None:
        """Why a run cannot start, or None."""
        if role(self.cfg) != PRIMARY:
            return "This computer is not the Primary."
        if pairing.load(self.cfg.state_dir) is None or not self.cfg.mugil_partner_url:
            return "Pair this computer with the Secondary first."
        if self.running:
            return "The originals are being sent already."
        return None

    # -- starting and stopping -------------------------------------------------

    def start(self) -> dict[str, Any]:
        problem = self.ready()
        if problem:
            return {"started": False, "reason": problem}
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_logged, name="mugil-courier",
                                        daemon=True)
        self._thread.start()
        return {"started": True}

    def stop(self, join: bool = False) -> None:
        self._stop.set()
        if join:
            from ..server.supervisor import supervisor_of        # noqa: PLC0415
            supervisor_of(self).stop_job(self.KEEPER, timeout=10)
            thread = self._thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=10)

    #: The keeper's thread, as before it moved to the supervisor.
    KEEPER = "mugil-keeper"

    def keep(self) -> None:
        """Send by itself every ``mugil_copy_every_hours``, while this is the Primary."""
        # A look every LOOK_EVERY seconds, or sooner when the first copy
        # after pairing falls due (_wait, asked afresh each round), kept by
        # the supervisor (server/supervisor.py). retry_most=0: a look that
        # fails is tried again at the next, as before.
        from ..server.supervisor import NETWORK, Job, every, supervisor_of  # noqa: PLC0415
        self._nudged = False
        supervisor_of(self).add(Job(
            self.KEEPER, self._look, every(self._wait), claims={NETWORK}, log=log,
            failure="Could not start sending the originals", retry_most=0,
            progress=lambda: {"sending": self.running}))

    def owed(self, now: float | None = None) -> bool:
        every = float(getattr(self.cfg, "mugil_copy_every_hours", 0) or 0) * 3600
        if every <= 0 or self.ready() is not None:
            return False
        now = time.time() if now is None else now
        last = self.last.get("finished") or 0
        wait = every if self.last.get("complete", True) else min(every, RETRY_AFTER)
        return now - last >= wait

    def soon(self, after: float = FIRST_COPY_AFTER) -> None:
        """Just paired: start the first copy in *after* seconds, not at the
        next look."""
        from ..server.supervisor import supervisor_of            # noqa: PLC0415
        self._first_copy_at = time.time() + after
        self._nudged = True
        supervisor_of(self).request(self.KEEPER)

    def _wait(self) -> float:
        """The wait before the next look: shorter while a first copy is due."""
        wait = LOOK_EVERY
        if self._first_copy_at:
            wait = min(wait, max(0.5, self._first_copy_at - time.time()))
        return wait

    def _look(self) -> None:
        # A look asked for by soon() only sees whether the first copy is due;
        # one that came on time looks after everything.
        looked, self._nudged = not self._nudged, False
        if self._first_copy_at and time.time() >= self._first_copy_at:
            self._first_copy_at = 0.0
            if self.ready() is None:
                self.start()
        if not looked:
            return
        if self.owed():
            self.start()
        self.look_after_the_secondary()

    def look_after_the_secondary(self, now: float | None = None) -> list[str]:
        """Ask after the Secondary now and then, and tell somebody when it has
        been away a day, or its originals disk is failing or nearly full.
        The events sent (the notifier keeps one of each from repeating)."""
        from . import machines                                   # noqa: PLC0415
        now = time.time() if now is None else now
        pair = pairing.load(self.cfg.state_dir)
        if role(self.cfg) != PRIMARY or pair is None or not self.cfg.mugil_partner_url:
            return []
        if not self.running and now - self._asked_at >= ASK_AFTER_EVERY:
            self._asked_at = now
            try:
                hello = self.partner(self.cfg.mugil_partner_url, pair.get("key")).request(
                    "GET", "/api/mugil/hello")
                machines.remember_hello(self.cfg.state_dir, hello)
            except PartnerError as exc:
                if exc.replaced:
                    self.step_down()
                    return ["replaced"]
        seen = machines.remembered(self.cfg.state_dir) or {}
        name = (seen.get("machine") or {}).get("name") or pair.get("partner_name") or "The Secondary"
        told = []
        since = float(seen.get("seen_at") or pair.get("paired_at") or now)
        if now - since >= AWAY_TOO_LONG:
            self.notify("secondary_away", f"{name} has not answered for a day",
                        f"The Primary last heard from {name} at "
                        f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(since))}. "
                        "Originals are not being copied to it until it is back.")
            told.append("secondary_away")
        health = seen.get("health") or {}
        smart = health.get("smart") or {}
        total = int(health.get("total_bytes") or 0)
        free = int(health.get("free_bytes") or 0)
        if smart.get("passed") is False:
            self.notify("secondary_disk", f"The originals disk on {name} reports a problem",
                        "Its own health check failed. Copy the originals to another disk soon.")
            told.append("secondary_disk")
        elif total and free / total < NEARLY_FULL:
            self.notify("secondary_disk", f"The originals disk on {name} is nearly full",
                        f"{free // (1024 ** 3)} GB free of {total // (1024 ** 3)} GB.")
            told.append("secondary_disk")
        return told

    # -- a run -----------------------------------------------------------------

    def _run_logged(self) -> None:
        started = time.time()
        totals = {"sent": 0, "bytes": 0, "already": 0, "changed": 0, "failed": 0,
                  "skipped_libraries": []}
        result: dict[str, Any] = {"started": started, **totals}
        try:
            outcome = self.run(totals)
            # The counts were made in *totals* as the run went; *result* was
            # copied from it before, when they were all nought.
            result.update(totals, **outcome)
        except PartnerError as exc:
            result.update(totals, complete=False, error=str(exc))
            if exc.replaced:
                self.step_down()
                result["stepped_down"] = True
        except Exception as exc:                          # noqa: BLE001 - said, not raised
            log.exception("Sending the originals stopped")
            result.update(totals, complete=False, error=str(exc))
        result["finished"] = time.time()
        with self._lock:
            self.last = result
            self._progress = {}

    def run(self, totals: dict[str, Any]) -> dict[str, Any]:
        pair = pairing.load(self.cfg.state_dir) or {}
        partner = self.partner(self.cfg.mugil_partner_url, pair.get("key"))
        hello = self._ask(lambda: _paired_secondary(partner.request("GET", "/api/mugil/hello")),
                          partner)
        if hello is None:
            return {"complete": False, "stopped": True}
        if pair.get("moved_in_at"):
            # The index was brought to this computer: it takes over as the
            # Primary before it sends anything (pairing.py, "Moving the Primary").
            partner = self.take_over(partner)
        from . import machines, wake                             # noqa: PLC0415
        machines.remember_hello(self.cfg.state_dir, hello)
        # What this computer keeps, told first: a Secondary being copied to
        # by hand says where each library goes and whether it fits.
        self._tell_about_this_one(partner)
        if (hello.get("manual") or {}).get("state", "ready") != "ready" \
                or not hello.get("originals_ready"):
            hello = self._ask(lambda: _ready(partner.request("GET", "/api/mugil/hello")), partner)
            if hello is None:
                return {"complete": False, "stopped": True}
            machines.remember_hello(self.cfg.state_dir, hello)
        # When to wake this computer for its catch-up, and how (mugil/wake.py).
        asked = wake.what_to_ask(self.cfg)
        try:
            partner.request("PUT", "/api/mugil/wake", body=asked)
            wake.remember_told(self.cfg.state_dir, asked)
        except PartnerError as exc:
            log.info("The Secondary was not told when to wake this computer: %s", exc)
        self._check_room(hello, totals)
        conn = self.connect_db()
        try:
            # Only the library folders plugged in now: one that is away has
            # nothing to read, and is sent when it is back.
            libraries = list(self.cfg.libraries)
            for number, root in enumerate(libraries, 1):
                if self._stop.is_set():
                    return {"complete": False, "stopped": True}
                totals["library_no"], totals["libraries"] = number, len(libraries)
                library = library_id.read_id(root)
                if not library:
                    totals["skipped_libraries"].append(str(root))
                    continue
                self._send_root(conn, partner, str(root), library, totals)
            # And what phones sent the Secondary while this computer was away
            # (mugil/inbox.py). A Secondary that cannot hand them over now
            # keeps them for the next run.
            if not self._stop.is_set():
                from . import inbox                              # noqa: PLC0415
                try:
                    totals["inbox"] = inbox.collect(self.cfg, conn, partner,
                                                    file_backups=self.file_backups,
                                                    stop=self._stop)
                except PartnerError as exc:
                    log.info("Could not collect the phones' files from the Secondary: %s", exc)
        finally:
            if threading.current_thread() is self._thread:
                # Each run is a thread of its own: its connection to the
                # index went with it unclosed, one more every run.
                conn.close()
        stopped = self._stop.is_set()
        return {"complete": not stopped and not totals["failed"], "stopped": stopped}

    def _tell_about_this_one(self, partner: Partner) -> None:
        conn = self.connect_db()
        try:
            libraries = []
            for root in list(self.cfg.libraries):
                row = conn.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM assets "
                                   "WHERE root=? AND trashed=0", (str(root),)).fetchone()
                libraries.append({"root": str(root), "name": Path(root).name or "Library",
                                  "files": int(row[0]), "bytes": int(row[1])})
        finally:
            if threading.current_thread() is self._thread:
                conn.close()
        try:
            partner.request("PUT", "/api/mugil/about-primary", body={
                "libraries": libraries, "algo": fingerprints.ALGO, "version": __version__})
        except PartnerError as exc:
            # An older Secondary does not know it; nothing depends on it.
            log.info("The Secondary was not told about this computer: %s", exc)

    def _check_room(self, hello: dict[str, Any], totals: dict[str, Any]) -> None:
        """Say so, before sending, when what is still to send will not fit on
        the Secondary's disk. The run still sends what fits (each original
        there is one more kept twice) and stops when the disk is full."""
        free = (hello.get("keeping") or {}).get("free_bytes")
        if free is None:
            return
        conn = self.connect_db()
        try:
            needed = _still_to_send(conn, self.cfg.state_dir, list(self.cfg.libraries))
        finally:
            if threading.current_thread() is self._thread:
                conn.close()
        from .hold import RESERVE                                # noqa: PLC0415
        if needed > max(0, int(free) - RESERVE):
            totals["short_of_room"] = {"needed": needed, "free": int(free)}
            with self._lock:
                self._progress["short_of_room"] = totals["short_of_room"]
            name = pairing.load(self.cfg.state_dir) or {}
            self.notify("secondary_disk", "The Secondary's disk is too small for the originals",
                        f"{needed // (1024 ** 3)} GB are still to be sent and "
                        f"{int(free) // (1024 ** 3)} GB are free on "
                        f"{name.get('partner_name') or 'the Secondary'}. What fits is sent; "
                        "give it a bigger disk for the rest.")

    def _ask(self, call: Callable[[], Any], partner: Partner) -> Any:
        """*call*, waiting for the Secondary for as long as it is away.

        Once the two are paired the Secondary is the always-on one, and when
        it is not (switched off, restarting, the network down) the Primary
        does not give up: it waits, asks again, and carries on from the file
        it had reached. None when the run was stopped while waiting."""
        pause = AWAY_FIRST
        while True:
            try:
                return call()
            except PartnerError as exc:
                if exc.status not in (*AWAY, NOT_YET):
                    raise
                waiting = "secondary_preparing" if exc.status == NOT_YET else "secondary_away"
                with self._lock:
                    self._progress.setdefault(waiting, time.time())
                log.info("The Secondary is not ready (%s); waiting %.0f s", exc, pause)
            while not self._stop.wait(pause):
                try:
                    _ready(partner.request("GET", "/api/mugil/hello"))
                except PartnerError as exc:
                    if exc.status not in (*AWAY, NOT_YET):
                        raise
                    # Not at its address: perhaps at another one now (a new
                    # address from the router, or the Secondary moved to
                    # another computer). Found and proven by the pairing's
                    # own key, it is spoken to there from now on.
                    if exc.status in AWAY and self._find_again(partner):
                        continue
                    pause = min(pause * 2, AWAY_LONGEST)
                    continue
                break
            if self._stop.is_set():
                return None
            with self._lock:
                self._progress.pop("secondary_away", None)
                self._progress.pop("secondary_preparing", None)
            pause = AWAY_FIRST

    def _wait_for_the_household(self) -> None:
        while not self._stop.is_set():
            why = self.hold()
            if not why:
                return
            with self._lock:
                self._progress["waiting"] = why
            self._stop.wait(30)
        with self._lock:
            self._progress.pop("waiting", None)

    def _send_root(self, conn: sqlite3.Connection, partner: Partner, root: str,
                   library: str, totals: dict[str, Any]) -> None:
        rows = conn.execute("SELECT id, rel_path, size, mtime FROM assets "
                            "WHERE root=? AND trashed=0 ORDER BY id", (root,)).fetchall()
        name = Path(root).name or "Library"
        # Kept, so an original can be sent for while its disk is away and
        # its library's own marker cannot be read (fetch.py).
        with sent_record(self.cfg.state_dir) as record:
            record.execute("INSERT OR REPLACE INTO libraries (root, library, name) VALUES (?,?,?)",
                           (root, library, name))
        with self._lock:
            # The counts of what was sent run across every library folder;
            # ``done`` of ``files`` is this folder's, numbered among them.
            kept = {k: self._progress[k] for k in ("short_of_room",) if k in self._progress}
            self._progress = {"library": root, "name": name, "files": len(rows), "done": 0,
                              "library_no": int(totals.get("library_no") or 1),
                              "libraries": int(totals.get("libraries") or 1),
                              **{k: totals[k] for k in ("sent", "bytes", "already") if k in totals},
                              **kept}
        for start in range(0, len(rows), GROUP):
            if self._stop.is_set():
                return
            self._wait_for_the_household()
            group = rows[start:start + GROUP]
            known = fingerprints.fingerprinted(conn, root, [r["rel_path"] for r in group])
            items = []
            for row in group:
                rel = row["rel_path"]
                if rel not in known:
                    try:
                        found = fingerprints.fingerprint_file(Path(root) / rel, self._stop.is_set)
                    except (OSError, fingerprints.Unchanged):
                        totals["failed"] += 1
                        continue
                    if found is None:
                        return
                    fingerprints.store(conn, [(row["id"], *found)])
                    known[rel] = (found[0], found[1])
                digest, size = known[rel]
                items.append({"path": rel, "size": size, "algo": fingerprints.ALGO,
                              "digest": digest, "mtime": float(row["mtime"] or 0)})
            if not items:
                continue
            # The name and the times are for a copy made by hand (mugil/adopt.py):
            # the folder it went into, and the times it may have lost.
            asked = {"library": library, "name": name, "items": [
                {k: i[k] for k in ("path", "size", "algo", "digest", "mtime")} for i in items]}
            answer = self._ask(lambda asked=asked: partner.request("POST", "/api/mugil/have", body=asked),
                               partner)
            if answer is None:
                return
            held = list(answer.get("have") or [])
            elsewhere = list(answer.get("elsewhere") or [])
            elsewhere += [False] * (len(items) - len(elsewhere))
            confirmed_now = []
            to_send = []
            stopped = False
            for index, (item, has) in enumerate(zip(items, held + [False] * (len(items) - len(held)))):
                if self._stop.is_set():
                    stopped = True
                    break
                if has:
                    totals["already"] += 1
                    confirmed_now.append(item)
                    continue
                if elsewhere[index]:
                    # The same content is kept there already, at another
                    # path: it copies its own, and nothing crosses the network.
                    outcome = self._ask(
                        lambda item=item: self._copy_there(partner, root, library, name, item),
                        partner)
                    if outcome == "kept":
                        totals["copied_there"] = totals.get("copied_there", 0) + 1
                        totals["sent"] += 1
                        confirmed_now.append(item)
                        continue
                    if outcome is None:
                        stopped = True
                        break
                to_send.append(item)
            failure = None
            if not stopped and to_send:
                sent, failure = self._send_many(partner, root, library, name, to_send)
                for item, outcome in sent:
                    if outcome == "kept":
                        totals["sent"] += 1
                        totals["bytes"] += item["size"]
                        confirmed_now.append(item)
                    elif outcome == "changed":
                        totals["changed"] += 1
                    elif outcome is not None:
                        totals["failed"] += 1
            self._record(root, confirmed_now, conn)
            if failure is not None:
                raise failure
            with self._lock:
                self._progress["done"] = min(len(rows), start + len(group))
                self._progress.update({k: totals[k] for k in ("sent", "bytes", "already")})

    def _find_again(self, partner: Partner, now: float | None = None) -> bool:
        """Look for the Secondary on the house network and the tailnet, when it
        does not answer at its address; True when it was found elsewhere and
        *partner* now speaks to it there. At most every :data:`FIND_EVERY`.

        A Secondary that answers the question is taken only when it answers a
        request signed with this pairing's key: another Ninaivu, or a stranger
        answering on the port, cannot."""
        from . import meeting                                    # noqa: PLC0415
        now = time.monotonic() if now is None else now
        if now - getattr(self, "_found_at", -FIND_EVERY) < FIND_EVERY:
            return False
        self._found_at = now
        pair = pairing.load(self.cfg.state_dir) or {}
        key = pair.get("key")
        if not key:
            return False
        try:
            found = meeting.discover()
        except OSError:
            return False
        scheme = partner._parts.scheme or "http"
        for other in found:
            if other.get("waiting"):
                continue                          # not paired: not this one
            address, port = str(other.get("address") or ""), int(other.get("port") or 0)
            if not address or not port:
                continue
            host = f"[{address}]" if ":" in address else address
            url = f"{scheme}://{host}:{port}"
            if url == partner.url:
                continue
            try:
                _paired_secondary(self.partner(url, key).request("GET", "/api/mugil/hello"))
            except PartnerError:
                continue
            log.warning("The Secondary was not at %s; found it at %s, and it is spoken to "
                        "there from now on", partner.url, url)
            partner.move_to(url)
            self.cfg.mugil_partner_url = url
            try:
                self.cfg.save()
                pairing.save(self.cfg.state_dir, {**pair, "partner_url": url})
            except OSError as exc:
                log.warning("Could not save the Secondary's new address: %s", exc)
            return True
        return False

    def step_down(self) -> None:
        """Another computer is the Primary now: the index moved to it, and the
        Secondary follows it. This one becomes a single computer again, its
        library as it was, instead of saying it is refused at every run until
        somebody unpairs it."""
        from . import SINGLE                                     # noqa: PLC0415
        name = (pairing.load(self.cfg.state_dir) or {}).get("partner_name") or "the Secondary"
        pairing.forget(self.cfg.state_dir)
        self.cfg.mugil_role = SINGLE
        self.cfg.mugil_partner_url = ""
        try:
            self.cfg.save()
        except OSError as exc:
            log.warning("Could not save this computer as a single computer: %s", exc)
        log.warning("Another computer has taken over as the Primary; this one is a single "
                    "computer again")
        self.notify("primary_replaced", "Another computer is the Primary now",
                    f"Its index was moved to another computer, and {name} keeps the originals "
                    "for that one now. This computer is a single computer again: its library "
                    "is as it was, and it sends nothing more.")
        self._stop.set()

    def take_over(self, partner: Partner) -> Partner:
        """Agree a new key with the Secondary over the one the index brought,
        so the computer the index came from no longer acts as the Primary.
        Returns the Secondary spoken to with the new key."""
        from . import display_name                               # noqa: PLC0415
        private, hello = pairing.move_hello()
        answer = self._ask(lambda: partner.request("POST", "/api/mugil/move", body={
            **hello, "name": display_name(self.cfg),
            "port": int(getattr(self.cfg, "port", 0) or 0)}), partner)
        if answer is None:
            raise PartnerError("Stopped before taking over as the Primary.", 0)
        pair = pairing.load(self.cfg.state_dir) or {}
        key = pairing.primary_move_key(private, pair.get("key") or "", answer)
        if key is None:
            raise PartnerError("The Secondary did not prove it holds the pairing.", 403)
        pair.pop("moved_in_at", None)
        pairing.save(self.cfg.state_dir, {**pair, "key": key, "took_over_at": time.time()})
        log.warning("Took over as the Primary: the computer this index came from no longer "
                    "sends to the Secondary")
        return self.partner(self.cfg.mugil_partner_url, key)

    def _send_many(self, partner: Partner, root: str, library: str, name: str,
                   items: list[dict[str, Any]]
                   ) -> tuple[list[tuple[dict[str, Any], str | None]], BaseException | None]:
        """Send *items*, :data:`SEND_AT_ONCE` at a time: each with its outcome,
        None for one not sent because the run was stopped.

        One at a time, every file waited for the Secondary to write it, sync
        it to its disk and answer before the next began: on a hard disk that
        sync is most of a photograph's time, and the network sat idle while
        it ran. A refusal that ends the run (no longer paired, the disk
        full) is raised once every file under way has finished."""
        def one(item: dict[str, Any]) -> str | None:
            if self._stop.is_set():
                return None
            return self._ask(lambda: self._send_file(partner, root, library, name, item), partner)

        workers = max(1, min(SEND_AT_ONCE, len(items)))
        if workers == 1:
            out: list[tuple[dict[str, Any], str | None]] = []
            for item in items:
                outcome = one(item)
                out.append((item, outcome))
                if outcome is None:
                    break
            return out, None
        results: list[tuple[dict[str, Any], str | None]] = []
        failure: BaseException | None = None
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mugil-send") as pool:
            futures = [(item, pool.submit(one, item)) for item in items]
            for item, future in futures:
                try:
                    results.append((item, future.result()))
                except BaseException as exc:                   # noqa: BLE001
                    if failure is None:
                        failure = exc
                        # Those not begun need not be: the run is ending.
                        for _, waiting in futures:
                            waiting.cancel()
                    results.append((item, None))
        # What was kept before the refusal is recorded by the caller first.
        return results, failure

    def _copy_there(self, partner: Partner, root: str, library: str, name: str,
                    item: dict[str, Any]) -> str:
        """Ask the Secondary to keep *item* from the same content it has."""
        try:
            before = os.stat(Path(root) / item["path"])
        except OSError:
            return "failed"
        if before.st_size != item["size"]:
            return "changed"
        try:
            partner.request("POST", "/api/mugil/originals/copy", body={
                "library": library, "name": name, "path": item["path"], "size": item["size"],
                "algo": item["algo"], "digest": item["digest"], "mtime": before.st_mtime})
        except PartnerError as exc:
            if exc.status in (*AWAY, 401, 403, 507):
                raise
            # Anything else (the kept copy went bad, an older Secondary that
            # does not know this): the file is sent as usual.
            return "send"
        return "kept"

    def _send_file(self, partner: Partner, root: str, library: str, name: str,
                   item: dict[str, Any]) -> str:
        path = Path(root) / item["path"]
        try:
            before = os.stat(path)
            if before.st_size != item["size"]:
                return "changed"
            with open(path, "rb") as handle:
                partner.request(
                    "PUT", "/api/mugil/originals",
                    query={"library": library, "name": name, "path": item["path"]},
                    body=handle, length=item["size"],
                    # Signed with the request, so nothing between the two
                    # computers can change what the file is said to be.
                    digest=f"{item['algo']}:{item['digest']}:{item['size']}:{before.st_mtime!r}",
                    headers={"Content-Type": "application/octet-stream"})
        except PartnerError as exc:
            if exc.status == 422:
                return "changed"
            if exc.status in (*AWAY, 401, 403, 404, 507):
                # Not this file's fault: the Secondary is away (the run waits
                # for it, :meth:`_ask`), full, or no longer paired (the run
                # stops and says why).
                raise
            log.warning("The Secondary did not keep %s: %s", path, exc)
            return "failed"
        except OSError as exc:
            log.warning("Could not read %s to send it: %s", path, exc)
            return "failed"
        return "kept"

    def read_back(self, count: int = 3, *, pick: Callable[[list, int], list] | None = None
                  ) -> dict[str, Any]:
        """A test restore from the Secondary: *count* files it confirmed,
        chosen at random, read back there end to end over the signed pairing,
        and the fingerprints it reports compared with the ones it confirmed.
        Nothing is copied or changed at either end."""
        import random                                            # noqa: PLC0415
        pair = pairing.load(self.cfg.state_dir)
        if role(self.cfg) != PRIMARY or pair is None:
            return {"started": False, "reason": "This computer is not a paired Primary."}
        with sent_record(self.cfg.state_dir) as record:
            rows = [dict(r) for r in record.execute(
                "SELECT s.root, s.rel_path, s.size, s.algo, s.digest, l.library FROM sent s "
                "JOIN libraries l ON l.root = s.root")]
        if not rows:
            return {"started": False, "reason": "The Secondary has confirmed no file yet."}
        sample = (pick or random.sample)(rows, min(int(count), len(rows)))
        partner = self.partner(self.cfg.mugil_partner_url, pair.get("key"))
        try:
            answer = partner.request("POST", "/api/mugil/originals/read-back", body={
                "items": [{"library": r["library"], "path": r["rel_path"]} for r in sample]})
        except PartnerError as exc:
            return {"started": False, "reason": str(exc)}
        read = list(answer.get("read") or [])
        files = []
        for row, got in zip(sample, read + [{}] * (len(sample) - len(read))):
            same = (not got.get("missing") and int(got.get("size", -1)) == int(row["size"])
                    and got.get("algo") == row["algo"] and got.get("digest") == row["digest"])
            files.append({"path": row["rel_path"], "ok": bool(same),
                          **({} if same else {"why": "not kept there" if got.get("missing")
                                              else "read back different"})})
        return {"started": True, "ok": all(f["ok"] for f in files), "checked": len(files),
                "files": files}

    def _record(self, root: str, items: list[dict[str, Any]],
                index: sqlite3.Connection | None = None) -> None:
        if not items:
            return
        now = time.time()
        with sent_record(self.cfg.state_dir) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO sent (root, rel_path, size, mtime, algo, digest, sent_at) "
                "VALUES (?,?,?,?,?,?,?)",
                [(root, i["path"], i["size"], i["mtime"], i["algo"], i["digest"], now)
                 for i in items])
        if index is not None:
            # And the ledger in the index, right after (ninaivu/copies/ledger.py),
            # with the fingerprint the Secondary confirmed.
            from ..copies import ledger                          # noqa: PLC0415
            ledger.confirm(index, "secondary",
                           [(root, i["path"], i["size"], i["mtime"]) for i in items], at=now,
                           expect=[f"{i['algo']}:{i['digest']}" for i in items])
            try:
                index.commit()
            except sqlite3.Error as exc:
                log.warning("the ledger was not told of the Secondary's copies: %s", exc)
