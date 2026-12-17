"""The states of background work, and the rules for trying again, in one place.

Ninaivu does a great deal in the background: describing photographs and
finding faces (the job engine's tasks), the second copy, the off-site copy,
Google Drive uploads, the Secondary's copy, scheduled backup bundles,
imports from another disk. Each grew its own words for where it stood
(``waiting``, ``held``, ``halted``, ``paused``, ``idle``) and its own constants
for what happens after a failure, scattered over a dozen modules: a reader
could not say, without reading all of them, which work is tried again by
itself, how often and after how long, and which is set aside for a person.

This module is the one vocabulary and the one table of rules.

**States.** Every piece of background work is in one of six:

``queued``       owed, and waiting its turn (for a worker, the schedule, the
                 daily catch-up window, a moment nobody is browsing)
``running``      being done now
``paused``       not moving, on purpose or for a reason that will pass by
                 itself: a person pressed Pause, the computer is short of
                 memory, the disk or share is away, the model is not here
``interrupted``  was running when Ninaivu stopped or a worker died; it is
                 put back in the queue at the next start, and the attempt is
                 not charged to it (a stop is not the file's fault)
``failed``       tried as often as its rule allows; set aside, with its
                 error, until its rule says to try again or a person does
``completed``    done; nothing more is owed

and moves only along :data:`TRANSITIONS`.

**Retry rules.** :data:`RULES` gives each kind of work its
:class:`RetryRule`: how many attempts before it is set aside, whether an
interruption costs an attempt, how long after a failed run the schedule
tries again (and whether that wait doubles), and after how long a set-aside
item is tried once more. The modules that do the work read their constants
from here, so the table is the truth, and ``docs/development/background-work.md``
prints it for people.
"""
from __future__ import annotations

from dataclasses import dataclass

QUEUED = "queued"
RUNNING = "running"
PAUSED = "paused"
INTERRUPTED = "interrupted"
FAILED = "failed"
COMPLETED = "completed"

#: Every state, in the order a piece of work usually goes through them.
STATES: tuple[str, ...] = (QUEUED, RUNNING, PAUSED, INTERRUPTED, FAILED, COMPLETED)

#: Where each state may go next. ``running`` back to ``queued`` is a failure
#: with attempts left, or work handed back unstarted by a stop.
TRANSITIONS: dict[str, frozenset[str]] = {
    QUEUED: frozenset({RUNNING, PAUSED, COMPLETED}),
    RUNNING: frozenset({COMPLETED, FAILED, QUEUED, PAUSED, INTERRUPTED}),
    PAUSED: frozenset({QUEUED, RUNNING}),
    INTERRUPTED: frozenset({QUEUED}),
    FAILED: frozenset({QUEUED}),
    COMPLETED: frozenset({QUEUED}),
}


def allowed(before: str, after: str) -> bool:
    """Whether work may go from *before* to *after*."""
    return after in TRANSITIONS.get(before, frozenset())


def move(before: str, after: str) -> str:
    """*after*, or ValueError when work may not go there from *before*."""
    if not allowed(before, after):
        raise ValueError(f"background work cannot go from {before!r} to {after!r}")
    return after


@dataclass(frozen=True)
class RetryRule:
    """What happens to one kind of work after it does not finish.

    ``attempts``        times one item is tried before it is set aside as
                        ``failed`` (0: a run is never given up, only retried)
    ``interruption_free``  an interruption (a stop, a crash, a worker that
                        died) gives the attempt back
    ``retry_after``     seconds after a run that did not finish before the
                        schedule tries again by itself (0: only when asked)
    ``retry_most``      with doubling, the longest that wait grows to
    ``failed_again_after``  seconds a set-aside item waits before it is tried
                        once more by itself (0: only when a person asks)
    ``why``             in a sentence, for the documentation
    """

    attempts: int
    interruption_free: bool
    retry_after: float
    retry_most: float = 0.0
    failed_again_after: float = 0.0
    why: str = ""

    @property
    def doubles(self) -> bool:
        return self.retry_most > self.retry_after > 0

    def after_failure(self, attempts: int) -> str:
        """The state of an item that failed on its *attempts*-th try."""
        if self.attempts and attempts >= self.attempts:
            return FAILED
        return QUEUED

    def after_interruption(self, attempts: int) -> int:
        """The attempts charged to an item after an interruption."""
        return max(0, attempts - 1) if self.interruption_free else attempts

    def wait(self, failures_in_a_row: int) -> float:
        """Seconds before the next run by itself after *failures_in_a_row*
        runs that did not finish (1 for the first)."""
        if self.retry_after <= 0:
            return 0.0
        if not self.doubles:
            return self.retry_after
        return min(self.retry_most, self.retry_after * 2 ** max(0, failures_in_a_row - 1))

    def due_again(self, failed_at: float, now: float) -> bool:
        """Whether an item set aside at *failed_at* is tried again by itself."""
        return self.failed_again_after > 0 and now - failed_at >= self.failed_again_after


HOUR = 3600.0
DAY = 24 * HOUR

#: The rule for each kind of background work.
RULES: dict[str, RetryRule] = {
    # The job engine's tasks: one photograph's worth of one derivation.
    "tasks": RetryRule(
        attempts=2, interruption_free=True, retry_after=0.0, failed_again_after=14 * DAY,
        why="A worker can die for reasons that are not the photograph's, so one death "
            "is not proof; two are. A file set aside is tried again a fortnight later, "
            "in case the reason was a drive that dropped or a decoder fixed since."),
    # The second copy on another disk or a share (storage/mirror.py).
    "second_copy": RetryRule(
        attempts=0, interruption_free=True, retry_after=HOUR,
        why="A run that did not finish (the disk unplugged, stopped, full) is tried "
            "again within the hour, not a whole day later; it carries on from what "
            "it had recorded."),
    # The off-site copy to a bucket (cloud/offsite.py).
    "offsite": RetryRule(
        attempts=0, interruption_free=True, retry_after=HOUR,
        why="The same as the second copy's: soon, not a day later."),
    # The Secondary's copy of the Primary's library (mugil/courier.py).
    "secondary": RetryRule(
        attempts=0, interruption_free=True, retry_after=HOUR,
        why="The same as the second copy's."),
    # One file's upload to Google Drive (cloud/store.py, cloud/engine.py).
    "cloud_upload": RetryRule(
        attempts=5, interruption_free=True, retry_after=4.0, retry_most=300.0,
        why="Google asks for exponential backoff on 429 and 5xx. A file that fails "
            "five times stays in the list with its error for a person to look at: "
            "a queue that retries a broken file for ever never reaches the ones "
            "behind it."),
    # A scheduled backup bundle of the index (storage/backup.py).
    "backup_bundle": RetryRule(
        attempts=0, interruption_free=True, retry_after=HOUR, retry_most=DAY,
        why="An hour after a failed bundle, doubling with each failure in a row, "
            "to at most a day; a success starts it again at an hour."),
    # Files an import from another disk could not read the first time
    # (archive/scanner.py): tried again at the end of the same run.
    "import_file": RetryRule(
        attempts=2, interruption_free=True, retry_after=30.0,
        why="A passing reason (a disk asleep, a share reconnecting) gets one more "
            "try at the end of the same run, half a minute later."),
}
