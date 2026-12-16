"""Sharing one machine between the household and the background work.

Ninaivu's background jobs are long: a first scan's analysis is hours, a face
pass most of a day, a cloud upload of a family library several days, a storage
check a read of every file. They run on the same machine, and usually the same
disk, that is serving somebody the gallery — and the one thing a household
notices is a video that stutters because the indexer is hashing the drive it
is being read from.

Each job already had its own rules (the upload's hours and speed cap, the
indexer standing down for a consolidation). This is the rule *between* them and
the people using the app, in three modes an administrator picks from:

``balanced`` (the default)
    Background work carries on while people browse. Indexing, analysis and
    storage checks give way while a video is playing, and the cloud upload
    only takes its larger idle-time chunks when nobody is around.

``quiet``
    Background work waits while anybody is using the app, and resumes when
    they stop. New files are still indexed so they appear — just not while a
    video is playing.

``overnight``
    The heavy work — analysis, uploads, storage checks — waits for the night
    hours and runs flat out then. Indexing new files still happens straight
    away, so photographs appear when they arrive; only understanding them is
    left for the night. A video being watched at night still comes first.

**The daily catch-up** (``daily_catchup``, an opt-in switch beside the
modes) keeps the analysis for one stretch a day, starting at the time an
administrator sets, and runs it then only while the computer is idle: nobody
has used the family app for a few minutes, no video is playing, and the other
programs on it leave the processor almost free (server/idle.py). It stops
again the moment somebody opens the app or the computer gets busy, carries on
when it is quiet again, and what is left when the stretch ends waits for the
next day, from where it got to. Whatever the mode, then, analysis follows the
catch-up; indexing, uploads and storage checks still follow the mode.

``maintenance``
    The whole computer goes to the administrators' work, as downtime for the
    household: every job — indexing, analysis, the daily catch-up, uploads,
    storage checks — runs at once and flat out, with no making way and no
    waiting for the computer to be idle, and the Tuning profile is Peak
    (every core) for as long as it lasts. The family app shows family members
    a downtime notice instead of the gallery (``maintenance_gate`` in
    ninaivu/__init__.py); administrators keep the console and the app.
    Leaving it puts back the mode and the Tuning profile from before
    (:func:`set_mode`).

What is *not* governed here: a consolidation, a restore from Drive, an
approval — anything a person started on purpose and is waiting for.

**How it knows.** The family app tells it about each request, and it keeps two
timestamps: when somebody last asked for anything, and when a video or audio
file was last streamed (a byte-range request for an original, a converted copy
or a live photo's clip). Polling endpoints are left out, so a tab left open on
a table does not count as somebody browsing all day. The console is left out
too: an administrator watching a scan is not a household to make way for.

**How jobs use it.** A job asks :meth:`Workload.hold` between pieces of work —
per batch, per photograph, per chunk — and waits while it gets a reason back;
:meth:`Workload.wait_turn` does the waiting, in short slices, so a stop is
still instant. The reason is shown on the activity strip, so a job that is
waiting reads as waiting and not as stuck.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from typing import Any, Callable, Sequence

from ..cloud.limits import Window, format_clock, parse_clock
from ..words import said
from .idle import OtherLoad

__all__ = ["Workload", "MODES", "JOBS", "INDEX", "ANALYSIS", "UPLOAD", "CHECK",
           "MAINTENANCE", "set_mode", "leave_maintenance", "in_maintenance"]

BALANCED, QUIET, OVERNIGHT, MAINTENANCE = "balanced", "quiet", "overnight", "maintenance"
MODES = (BALANCED, QUIET, OVERNIGHT, MAINTENANCE)
#: The Tuning profile maintenance runs with: every core (server/tuning.py).
MAINTENANCE_PROFILE = "peak"

#: The kinds of background work this governs.
INDEX = "index"            # walking the library and thumbnailing new files
ANALYSIS = "analysis"      # the AI passes: tagging, videos, text, faces
UPLOAD = "upload"          # the cloud backup
CHECK = "check"            # the storage check
JOBS = (INDEX, ANALYSIS, UPLOAD, CHECK)

JOB_NAMES = {INDEX: said("Indexing new files"), ANALYSIS: said("Analysis"),
             UPLOAD: said("Cloud upload"), CHECK: said("Storage check")}

#: How recently somebody must have asked for something to count as using the
#: app. Long enough to cover somebody looking at a photograph for a minute
#: without the page asking for anything; short enough that walking away frees
#: the machine soon after.
BROWSING_SECONDS = 120.0

#: How recently a media byte range must have been served to count as a video
#: playing. A browser buffers ahead, so a playing video goes quiet for tens of
#: seconds at a time.
WATCHING_SECONDS = 45.0

#: How often a waiting job looks again.
POLL_SECONDS = 5.0

#: The work the daily catch-up keeps for its stretch of the day.
CATCHUP_JOBS = (ANALYSIS,)
#: How long nobody must have used the family app before the catch-up starts:
#: longer than BROWSING_SECONDS, as a minute's pause over one photograph is
#: not somebody who has gone to bed.
CATCHUP_QUIET_SECONDS = 300.0
#: How long, and how quiet, the rest of the computer must be before the
#: catch-up starts: under this share of every core for this many seconds.
CATCHUP_IDLE_SECONDS = 180.0
CATCHUP_IDLE_SHARE = 0.15
#: And when it stops again: the rest of the computer above this share over
#: the last this many seconds. Higher than the bar to start, so a program
#: that wakes for a moment does not stop the work and start it again.
CATCHUP_BUSY_SECONDS = 30.0
CATCHUP_BUSY_SHARE = 0.35

#: Requests that are not a person doing anything: pages polling for status,
#: the service worker, health checks.
_NOT_A_PERSON = ("/api/status", "/api/events", "/healthz", "/readyz", "/sw.js",
                 "/manifest.webmanifest", "/static/", "/favicon")

#: Requests a page makes on its own while nobody touches it: the photo
#: frame's next pictures and the hand-over banner's check. They count as
#: somebody using the app for the modes (a frame on the wall is being looked
#: at), but not for the daily catch-up, which a frame left on all night or a
#: tab left open otherwise kept from ever running (audit D-17). A page marks
#: any other such fetch with the ``X-Ninaivu-Background`` header, and a
#: picture with ``frame=1`` in its address.
_BACKGROUND = ("/api/frame/", "/api/handover/claims")
BACKGROUND_HEADER = "X-Ninaivu-Background"


def background_request(path: str, headers: Any = None, args: Any = None) -> bool:
    """Whether a request is one a page made on its own (:data:`_BACKGROUND`)."""
    if path.startswith(_BACKGROUND):
        return True
    if headers is not None and headers.get(BACKGROUND_HEADER):
        return True
    return args is not None and args.get("frame") == "1"


#: What a phone sends its photographs to: the phone inbox (WebDAV) and the
#: phone backup.
_PHONES = ("/dav", "/api/phone-backup/")

#: Where video and audio are streamed from.
_STREAMS = ("/api/file/", "/api/proxy/", "/api/live-video/")

#: Tailscale's addresses, kept as the ranges a caller gets when it names no
#: provider: what ``from_outside`` did before remote access became a choice.
_TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
_FORWARDED = ("X-Forwarded-For", "X-Real-IP", "Forwarded")

#: What a person away from home is sent that is heavy enough to share the
#: house's internet connection with the backup: pictures, video, downloads.
#: Not the pages' own polling, a few hundred bytes every few seconds: counted,
#: a console left open away from home held the backup for as long as it was.
_MEDIA = ("/api/thumb/", "/api/file/", "/api/proxy/", "/api/live-video/", "/api/preview/",
          "/api/download/", "/api/faces/thumb/", "/api/share/")

_own: tuple[float, tuple[frozenset[str], ...], frozenset[str]] = (0.0, (), frozenset())


def own_interfaces() -> tuple[frozenset[str], ...]:
    """This computer's own addresses, interface by interface, looked up at
    most once a minute. Loopback is always among them.

    Kept per interface because which addresses sit *together* says what an
    interface is: a global IPv6 address beside a private IPv4 one is the
    house's Wi-Fi, where the whole /64 is the household; the same global
    address alone is a VPS uplink or a tunnel, where the /64 is shared with
    strangers (``server/remote.py``)."""
    global _own
    now = time.monotonic()
    if _own[1] and now - _own[0] < 60:
        return _own[1]
    groups = [frozenset({"127.0.0.1", "::1"})]
    try:
        import psutil                                    # noqa: PLC0415
        for addresses in psutil.net_if_addrs().values():
            held = frozenset(str(address.address).split("%", 1)[0] for address in addresses
                             if address.family in (socket.AF_INET, socket.AF_INET6))
            if held:
                groups.append(held)
    except Exception:                                    # noqa: BLE001 - loopback at least
        pass
    _own = (now, tuple(groups), frozenset().union(*groups))
    return _own[1]


def own_addresses() -> frozenset[str]:
    """This computer's own addresses, its tailnet one among them, as one set.
    A request from one of them never left the computer: the console opened
    here at the Tailscale address came from 100.115.249.50, read as a device
    away from home, and held the backup."""
    own_interfaces()
    return _own[2]


def from_outside(remote_addr: str | None, headers: Any = None, trusted_proxies: int = 0,
                 own: frozenset[str] | set[str] | None = None,
                 outside_networks: Sequence[Any] | None = None) -> bool:
    """Whether a request came from outside the house network: a device on the
    household's tunnel, the internet, or anything through a proxy. What it is
    sent goes up the house's internet connection, which is what the cloud
    backup fills.

    A proxy Ninaivu trusts (``trusted_proxies``) has already put the real
    address in *remote_addr*; one it does not trust is taken as outside.
    This computer's own addresses (*own*, else :func:`own_addresses`) are not.
    *outside_networks* are the ranges the remote-access provider says are away
    from home (``server/remote.py``); without them, Tailscale's.
    """
    if not trusted_proxies and headers is not None and any(headers.get(h) for h in _FORWARDED):
        return True
    try:
        ip = ipaddress.ip_address(str(remote_addr or "").split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if str(ip) in (own if own is not None else own_addresses()):
        return False
    ranges = _TAILNET if outside_networks is None else outside_networks
    if any(ip in net for net in ranges if net.version == ip.version):
        return True
    return not (ip.is_private or ip.is_loopback or ip.is_link_local)


class Workload:
    """The household's claim on the machine, and each job's turn."""

    def __init__(self, cfg: Any, clock: Callable[[], float] = time.time) -> None:
        self.cfg = cfg
        self._clock = clock
        self._lock = threading.Lock()
        self._browsing_at = 0.0
        #: The same, leaving out what pages ask for on their own.
        self._person_at = 0.0
        self._watching_at = 0.0
        self._outside_at = 0.0
        #: The rest of the computer's use of the processor (server/idle.py).
        self.others = OtherLoad()
        #: Whether the catch-up was last allowed to run, for the two bars.
        self._catching_up = False
        #: When a phone last sent photographs (the phone inbox, the phone backup).
        self._phone_at = 0.0
        #: What the household and the memory leave for the analysis (server/pressure.py).
        from .pressure import Pressure                      # noqa: PLC0415
        self.pressure = Pressure(self)

    # -- what the household is doing ---------------------------------------

    def noticed(self, path: str, *, ranged: bool = False, background: bool = False) -> None:
        """A request from the family app. Cheap: called on every one.
        *background* is one a page made on its own (:func:`background_request`)."""
        if not path or path.startswith(_NOT_A_PERSON):
            return
        now = self._clock()
        with self._lock:
            self._browsing_at = now
            if not background:
                self._person_at = now
            if path.startswith(_PHONES):
                self._phone_at = now
            if ranged and path.startswith(_STREAMS):
                self._watching_at = now

    def noticed_outside(self, path: str) -> None:
        """Media sent outside the house (see :func:`from_outside`), from the
        family app or the console alike."""
        if not path or not path.startswith(_MEDIA):
            return
        with self._lock:
            self._outside_at = self._clock()

    def browsing(self) -> bool:
        return self._clock() - self._browsing_at < BROWSING_SECONDS

    def phone_backup(self) -> bool:
        """A phone has sent photographs in the last two minutes."""
        return self._clock() - self._phone_at < BROWSING_SECONDS

    def outside(self) -> bool:
        """Somebody has used Ninaivu from outside the house in the last two minutes."""
        return self._clock() - self._outside_at < BROWSING_SECONDS

    def watching(self) -> bool:
        return self._clock() - self._watching_at < WATCHING_SECONDS

    # -- the settings ------------------------------------------------------

    @property
    def mode(self) -> str:
        mode = str(getattr(self.cfg, "workload_mode", BALANCED) or BALANCED)
        return mode if mode in MODES else BALANCED

    def night(self) -> Window:
        start = getattr(self.cfg, "workload_night_start", "23:00") or "23:00"
        end = getattr(self.cfg, "workload_night_end", "06:00") or "06:00"
        return Window(start, end)

    def is_night(self) -> bool:
        night = self.night()
        return not night.always_open and night.is_open(self._clock())

    @property
    def maintenance(self) -> bool:
        return self.mode == MAINTENANCE

    @property
    def maintenance_since(self) -> float | None:
        return maintenance_snapshot(self.cfg)["since"] if self.maintenance else None

    @property
    def catchup_on(self) -> bool:
        # In maintenance the catch-up starts the owed work at once, whether
        # or not it is switched on: that is what the downtime is for.
        return bool(getattr(self.cfg, "daily_catchup", False)) or self.maintenance

    def catchup_window(self) -> Window:
        """The catch-up's stretch of the day: from ``daily_catchup_at`` for
        ``daily_catchup_hours``. 24 hours or more is the whole day, so the
        catch-up then waits only for the computer to be idle."""
        if self.maintenance:
            return Window("", "")
        start = parse_clock(str(getattr(self.cfg, "daily_catchup_at", "") or "02:00"))
        if start is None:
            start = parse_clock("02:00")
        try:
            hours = float(getattr(self.cfg, "daily_catchup_hours", 6) or 6)
        except (TypeError, ValueError):
            hours = 6.0
        if hours >= 24:
            return Window("", "")
        end = (start + max(1, round(hours * 60))) % (24 * 60)
        return Window(format_clock(start), format_clock(end))

    def catchup_hold(self) -> str | None:
        """Why the daily catch-up's work should wait right now; None when it
        may run, or when the catch-up is switched off."""
        if not self.catchup_on:
            return None
        if self.maintenance:
            # Nobody to make way for, and no waiting for the computer to be idle.
            self._catching_up = True
            return None
        if not self.catchup_window().is_open(self._clock()):
            self._catching_up = False
            return said("saved for the daily catch-up")
        reason = None
        if self.watching():
            reason = said("someone is watching a video")
        elif self._clock() - self._person_at < CATCHUP_QUIET_SECONDS:
            reason = said("someone is using Ninaivu")
        elif self._busy():
            reason = said("this computer is busy with other work")
        self._catching_up = reason is None
        return reason

    def _busy(self) -> bool:
        """Is the rest of the computer too busy for the catch-up? Two bars:
        quiet for a few minutes to start, clearly busy to stop."""
        if self._catching_up:
            share = self.others.share(CATCHUP_BUSY_SECONDS)
            return share is not None and share > CATCHUP_BUSY_SHARE
        share = self.others.share(CATCHUP_IDLE_SECONDS)
        if share is None:
            # Not yet measured for long enough; nothing to measure with at all
            # is taken as idle.
            return self.others.measurable
        return share > CATCHUP_IDLE_SHARE

    # -- the rule ------------------------------------------------------------

    def upload_full_speed(self) -> bool:
        """The household asked for the backup to go at full speed (cloud_full_speed)."""
        return bool(getattr(self.cfg, "cloud_full_speed", False))

    def hold(self, job: str) -> str | None:
        """Why *job* should wait right now, in words for the strip; or None."""
        if self.maintenance:
            return None                     # downtime: the computer is the admins'
        if job == UPLOAD and self.outside():
            # Whatever that person opens comes up the same internet connection
            # the backup fills: at full speed, all of it, and a phone away from
            # home waited seconds for each photograph. In every mode, and at
            # full speed too; people at home use the house network, not that.
            return said("someone is using Ninaivu from outside the house")
        if job == UPLOAD and self.upload_full_speed():
            return None
        if job == ANALYSIS and (short := self.pressure.hold()):
            # In every mode, and in the catch-up: out of memory, the whole
            # computer slows, the gallery with it (server/pressure.py).
            return short
        if job in CATCHUP_JOBS and self.catchup_on:
            return self.catchup_hold()
        mode = self.mode
        watching = self.watching()
        if mode == OVERNIGHT:
            if job in (ANALYSIS, UPLOAD, CHECK) and not self.is_night():
                return f"saved for the night ({self.night().label()})"
            if job != UPLOAD and watching:
                return said("someone is watching a video")
            return None
        if mode == QUIET:
            if watching:
                return said("someone is watching a video")
            if job != INDEX and self.browsing():
                return said("someone is using Ninaivu")
            return None
        # Balanced. The upload goes over the internet and reads far less than
        # it sends, and people at home use the house network, so it is left to
        # its own pacing (somebody outside the house is handled above).
        if job != UPLOAD and watching:
            return said("someone is watching a video")
        return None

    def boost(self, job: str) -> bool:
        """May *job* use its faster, idle-time pace right now?"""
        if self.hold(job):
            return False
        if self.maintenance:
            return True
        if job == UPLOAD and self.upload_full_speed():
            return True
        if job in CATCHUP_JOBS and self.catchup_on:
            return True                     # its own stretch, and idle: flat out
        if self.mode == OVERNIGHT and self.is_night():
            return not self.watching()
        if self.mode == QUIET:
            return False
        return not self.browsing() and not self.watching()

    def room(self, job: str, size: int) -> int:
        """How many of *size* workers *job* may keep busy right now. All of
        them in maintenance; otherwise what the household, the other programs
        and the memory leave (server/pressure.py)."""
        if self.maintenance or job != ANALYSIS:
            return max(1, int(size))
        return self.pressure.room(size)

    def wait_turn(self, job: str, stop: threading.Event | None = None,
                  on_hold: Callable[[str | None], None] | None = None) -> bool:
        """Wait until *job* may carry on. False if *stop* was set instead.

        *on_hold* is told the reason when the wait starts, and None when it
        ends, so the job can say so where people will see it.
        """
        reason = self.hold(job)
        if not reason:
            return not (stop is not None and stop.is_set())
        if on_hold is not None:
            on_hold(reason)
        try:
            while reason:
                if stop is not None:
                    if stop.wait(POLL_SECONDS):
                        return False
                else:
                    time.sleep(POLL_SECONDS)
                reason = self.hold(job)
        finally:
            if on_hold is not None:
                on_hold(None)
        return not (stop is not None and stop.is_set())

    # -- what the console shows ------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        now = self._clock()
        night = self.night()
        return {
            "mode": self.mode,
            "modes": list(MODES),
            "night_start": format_clock(night.start) if night.start is not None else "",
            "night_end": format_clock(night.end) if night.end is not None else "",
            "night_label": night.label(),
            "is_night": self.is_night(),
            "maintenance": maintenance_snapshot(self.cfg),
            "browsing": self.browsing(),
            "watching": self.watching(),
            "catchup": self._catchup_snapshot(),
            "last_seen": self._browsing_at or None,
            "seconds_since_seen": (round(now - self._browsing_at)
                                   if self._browsing_at else None),
            "jobs": [{"job": job, "name": JOB_NAMES[job], "holding": self.hold(job),
                      "boost": self.boost(job)} for job in JOBS],
        }

    def _catchup_snapshot(self) -> dict[str, Any]:
        window = self.catchup_window()
        share = self.others.share(CATCHUP_BUSY_SECONDS) if self.catchup_on else None
        return {
            "on": self.catchup_on,
            "at": format_clock(window.start) if window.start is not None else "",
            "label": window.label(),
            "open": window.is_open(self._clock()),
            "holding": self.catchup_hold(),
            "others_percent": round(share * 100) if share is not None else None,
            "measurable": self.others.measurable,
        }


# -- maintenance ---------------------------------------------------------------

def in_maintenance(cfg: Any) -> bool:
    return str(getattr(cfg, "workload_mode", "") or "") == MAINTENANCE


def maintenance_snapshot(cfg: Any) -> dict[str, Any]:
    """Whether the household's downtime is on, since when, and what comes back after."""
    before = getattr(cfg, "maintenance_before", None) or {}
    on = in_maintenance(cfg)
    back = before.get("mode") if before.get("mode") in MODES else BALANCED
    return {"on": on, "since": before.get("since") if on else None,
            "returns_to": (back if back != MAINTENANCE else BALANCED) if on else None}


def set_mode(cfg: Any, mode: str, now: float | None = None) -> bool:
    """Choose *mode*, keeping maintenance's swap of the Tuning profile in step:
    going in remembers the mode and profile from before and sets Peak; coming
    out puts the profile back. True when the Tuning profile changed, so the
    caller re-tunes the running server (tuning.apply). Does not save."""
    if mode not in MODES:
        raise ValueError(mode)
    old = str(getattr(cfg, "workload_mode", BALANCED) or BALANCED)
    profile = getattr(cfg, "tuning_profile", "auto")
    if mode == MAINTENANCE and old != MAINTENANCE:
        cfg.maintenance_before = {"mode": old if old in MODES else BALANCED,
                                  "tuning_profile": profile,
                                  "since": time.time() if now is None else now}
        cfg.tuning_profile = MAINTENANCE_PROFILE
    elif old == MAINTENANCE and mode != MAINTENANCE:
        before = getattr(cfg, "maintenance_before", None) or {}
        cfg.tuning_profile = str(before.get("tuning_profile") or "auto")
        cfg.maintenance_before = {}
    cfg.workload_mode = mode
    return getattr(cfg, "tuning_profile", "auto") != profile


def leave_maintenance(cfg: Any) -> bool:
    """Back to the mode from before maintenance (Balanced if that is not
    known). As :func:`set_mode`; nothing happens outside maintenance."""
    if not in_maintenance(cfg):
        return False
    return set_mode(cfg, maintenance_snapshot(cfg)["returns_to"] or BALANCED)


def valid_clock(value: Any) -> str | None:
    """``HH:MM`` for a time of day, or None if it is not one."""
    minutes = parse_clock(str(value or "").strip())
    return format_clock(minutes) if minutes is not None else None
