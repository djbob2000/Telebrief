"""The clock residents of an edition actually live by.

It can differ from the edition timezone, which drives schedules. In Berdyansk residents
write «Да уже 15:13» in a message sent at 12:13 UTC, while the edition timezone is UTC+2.
A time shown to the reader must match the reader's clock.
"""

from __future__ import annotations

import datetime as dt
import re
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

_SLUG_RE = re.compile(r"[a-z0-9_-]+")


@lru_cache(maxsize=16)
def load_resident_clock(edition_slug: str) -> ZoneInfo | None:
    """Return the zone a city profile declares as ``stable_context.resident_clock``."""
    slug = (edition_slug or "").strip()
    if not _SLUG_RE.fullmatch(slug):
        return None
    try:
        with open(Path("data/city_profiles") / f"{slug}.yaml", encoding="utf-8") as handle:
            profile = yaml.safe_load(handle)
        name = profile["stable_context"]["resident_clock"]["timezone"]
        return ZoneInfo(str(name))
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError, ZoneInfoNotFoundError):
        return None


def to_resident_time(moment: dt.datetime, edition_slug: str) -> dt.datetime:
    """Convert an aware moment to the residents' clock; leave it as is when unknown."""
    zone = load_resident_clock(edition_slug)
    if zone is None or moment.tzinfo is None:
        return moment
    return moment.astimezone(zone)
