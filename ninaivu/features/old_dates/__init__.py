"""Dates for old photographs: a day, a year or a decade for a photograph whose
only date is the day it was copied, worked out on this computer from what
the library already knows, and offered to an administrator to accept or not.

``media.py`` works the dates out, ``storage.py`` keeps each one and what the
photograph's date was before it, and ``routes.py`` is the console's Dates
tab. Nothing here touches a photograph's file or its folder: an accepted
date is a row in the index, marked as estimated, and undo puts back the one
before it.
"""
from .. import Feature, Tables

MANIFEST = Feature(
    name="old_dates", title="Dates for old photographs",
    blueprints={"admin": ("api_admin",)}, routes="ninaivu.features.old_dates.routes",
    tables=Tables("ninaivu.features.old_dates.storage", "create"),
)
