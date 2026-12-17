"""The one check of a folder name a person typed, the same on every platform.

A folder typed into the console (a library, the archive, where the second
copy goes, where an export is read from, where a restore is put) reaches
``Path(...)`` and the file system. What each platform does with a bad one
differs: Python refuses a NUL with ``ValueError`` before any check of the
route's own (a 500), Windows refuses every control character and macOS and
Linux take all but NUL, and a 40,000-character name is a slow ``ENAMETOOLONG``
on one and a quiet "not there" on another. Each route had grown its own
partial answer, with its own sentence.

:func:`check` is the answer for all of them, run before the text is ever a
path: text, no control character (none is legal on Windows, so none is taken
anywhere, and a library made on a Mac can still move to a Windows PC), not
past :data:`MAX_LENGTH`, and, where the route needs it, whole. Its refusal
carries a stable reason from :mod:`ninaivu.problems`; the routes turn
it into a 400 with :func:`ninaivu.api._body.folder_text`.

It does not look at the disk. Whether the folder is there, is a library or
may be written to is each route's own business, asked after this.
"""
from __future__ import annotations

import ntpath
import posixpath
from typing import Any

from .. import problems
from ..words import said

#: Longer than any real folder (Linux's PATH_MAX is 4,096 bytes; Windows,
#: with long paths, takes more, but no folder a family picks comes near).
MAX_LENGTH = 4096


class BadFolder(ValueError):
    """A folder name refused: ``reason`` is the stable code, ``message`` the
    sentence for a person."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _whole(text: str) -> bool:
    """A whole path on this platform or another: ``/x``, ``~/x``, ``D:\\x``
    or ``\\\\server\\share``. The server may be a Mac asked about a Windows
    PC's disk (the Secondary), so either spelling counts."""
    return (posixpath.isabs(text) or text.startswith("~")
            or bool(ntpath.splitdrive(text)[0]) and ntpath.isabs(text))


def check(value: Any, *, whole: bool = False, empty_ok: bool = True) -> str:
    """*value* as a folder name, stripped of surrounding spaces, or
    :class:`BadFolder`. ``None`` is the empty name. *whole* refuses a
    relative one; *empty_ok* False refuses an empty one."""
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise BadFolder(problems.INVALID_PATH, said("Write the folder as text."))
    text = value.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise BadFolder(problems.INVALID_PATH,
                        said("That folder or file name has a character no folder can have."))
    if len(text) > MAX_LENGTH:
        raise BadFolder(problems.PATH_TOO_LONG, said("That folder name is too long."))
    if not text:
        if not empty_ok:
            raise BadFolder(problems.BAD_REQUEST, said("Choose a folder first."))
        return text
    if whole and not _whole(text):
        raise BadFolder(problems.PATH_NOT_ABSOLUTE, said("Give the whole path to the folder."))
    return text
