"""One stable reason code on every refusal the API sends, on every platform.

An answer that something went wrong has always carried ``error`` (a sentence
for a person, in English, with ``said`` and ``params`` for the page to
translate) and ``status``. What it did not carry was anything a program could
rely on. The same bad folder was refused with three different sentences on
three routes, a Windows server and a Mac server worded a missing disk
differently, and a test, the browser or the Mac Viewer that wanted to know
*which* refusal it was had to compare English.

Every JSON refusal under ``/api/`` now also carries ``reason``: a short,
fixed, lower-case code. It never changes with the wording, the language or
the operating system. A route that knows exactly why gives its own
(:func:`refuse`, or ``reason=`` in a body it builds); anything else is given
the general one for its status (:data:`BY_STATUS`) on its way out
(:func:`stamp`), so there is no refusal without one.

The codes are listed here and nowhere else; ``tests/test_problems.py`` keeps
every code a route sends in this list.
"""
from __future__ import annotations

import json
from typing import Any, NoReturn

from werkzeug.exceptions import HTTPException, default_exceptions

# -- general, one per status ----------------------------------------------
BAD_REQUEST = "bad_request"
SIGNED_OUT = "signed_out"
FORBIDDEN = "forbidden"
NOT_FOUND = "not_found"
METHOD_NOT_ALLOWED = "method_not_allowed"
CONFLICT = "conflict"
GONE = "gone"
TOO_LARGE = "too_large"
UNSUPPORTED_TYPE = "unsupported_type"
TOO_MANY = "too_many_requests"
SERVER_ERROR = "server_error"
NOT_HERE = "not_available_here"
UNREACHABLE = "unreachable"
UNAVAILABLE = "unavailable"

# -- particular ------------------------------------------------------------
#: A folder or file name no file system on any platform can hold (a NUL or
#: another control character), or that is not text at all.
INVALID_PATH = "invalid_path"
#: A folder name past :data:`ninaivu.utils.folder_text.MAX_LENGTH`.
PATH_TOO_LONG = "path_too_long"
#: A folder that must be given whole (``/Volumes/Photos``, ``D:\\Photos``)
#: was given as a relative one.
PATH_NOT_ABSOLUTE = "path_not_absolute"
#: A number past what the index can hold (64 bits).
NUMBER_TOO_LARGE = "number_too_large"
#: The folder is not there, on a disk that is.
FOLDER_MISSING = "folder_missing"
#: The disk the folder was on is not plugged in.
DRIVE_DISCONNECTED = "drive_disconnected"
#: The network share the folder was on is not connected.
SHARE_DISCONNECTED = "share_disconnected"
#: A request that must be confirmed with the password first.
NEEDS_PASSWORD = "needs_password"

#: The general reason for each status.
BY_STATUS: dict[int, str] = {
    400: BAD_REQUEST, 401: SIGNED_OUT, 403: FORBIDDEN, 404: NOT_FOUND,
    405: METHOD_NOT_ALLOWED, 409: CONFLICT, 410: GONE, 413: TOO_LARGE,
    415: UNSUPPORTED_TYPE, 429: TOO_MANY, 500: SERVER_ERROR, 501: NOT_HERE,
    502: UNREACHABLE, 503: UNAVAILABLE,
}

#: Every reason the API may send. A reason not in here is a typo.
REASONS: frozenset[str] = frozenset({
    *BY_STATUS.values(), INVALID_PATH, PATH_TOO_LONG, PATH_NOT_ABSOLUTE,
    NUMBER_TOO_LARGE, FOLDER_MISSING, DRIVE_DISCONNECTED, SHARE_DISCONNECTED,
    NEEDS_PASSWORD,
})


def for_status(status: int) -> str:
    """The general reason for *status*: its own, or that of its class."""
    if status in BY_STATUS:
        return BY_STATUS[status]
    return SERVER_ERROR if status >= 500 else BAD_REQUEST


def refused(status: int, description: str, reason: str) -> HTTPException:
    """Werkzeug's own exception for *status* (so Flask finds the JSON error
    handler registered for that status), carrying *reason*."""
    if reason not in REASONS:
        raise ValueError(f"unknown reason {reason!r}")
    error = default_exceptions[status](description=description)
    error.reason = reason
    return error


def refuse(status: int, description: str, reason: str) -> NoReturn:
    """Stop the request with *status*, the sentence *description* (a
    ``said`` or ``Said``) and the stable *reason*."""
    raise refused(status, description, reason)


def stamp(response: Any) -> Any:
    """Give an ``/api/`` JSON refusal that has none the general reason for its
    status. Run after every request; anything else is left as it is."""
    if response.status_code < 400 or response.direct_passthrough \
            or response.mimetype != "application/json":
        return response
    try:
        body = json.loads(response.get_data())
    except (ValueError, UnicodeDecodeError, RuntimeError):
        return response
    if not isinstance(body, dict) or body.get("reason"):
        return response
    body["reason"] = for_status(response.status_code)
    response.set_data(json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n")
    return response
