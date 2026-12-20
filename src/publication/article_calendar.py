"""Weekday and date agreement in article prose.

Writer models name the weekday of a date from memory and often use the calendar of an
earlier year («понедельник, 15 декабря» is right for 2025 and wrong for 2026). The writer
receives the calendar of the reporting window, and a weekday that still contradicts its
date is corrected here when the sources establish the date.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from dataclasses import dataclass

from src.publication.article_context import PublicationWindow
from src.timezones import get_timezone

_MONTHS: tuple[str, ...] = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)
# One row per weekday, Monday first: nominative, accusative, genitive, dative,
# instrumental, prepositional.
_FORMS: tuple[tuple[str, ...], ...] = (
    ("понедельник", "понедельник", "понедельника", "понедельнику", "понедельником", "понедельнике"),
    ("вторник", "вторник", "вторника", "вторнику", "вторником", "вторнике"),
    ("среда", "среду", "среды", "среде", "средой", "среде"),
    ("четверг", "четверг", "четверга", "четвергу", "четвергом", "четверге"),
    ("пятница", "пятницу", "пятницы", "пятнице", "пятницей", "пятнице"),
    ("суббота", "субботу", "субботы", "субботе", "субботой", "субботе"),
    ("воскресенье", "воскресенье", "воскресенья", "воскресенью", "воскресеньем", "воскресенье"),
)
_WEEKDAY_BY_FORM = {form: index for index, row in enumerate(_FORMS) for form in row}
_WEEKDAY = "(?P<weekday>" + "|".join(sorted(_WEEKDAY_BY_FORM, key=len, reverse=True)) + ")"
_DATE = rf"(?P<day>\d{{1,2}})(?:-?го\b|\s+(?P<month>{'|'.join(_MONTHS)})\b)"
# «в понедельник 15-го», «четверг, 18 декабря». A range («18–19 декабря») does not match.
_WEEKDAY_DATE_RE = re.compile(
    rf"(?<!\w)(?:(?P<before>[\w-]+)\s+)?{_WEEKDAY},?\s+{_DATE}", re.IGNORECASE
)
_QUOTED_RE = re.compile(r"«[^«»]*»|\"[^\"]*\"|“[^”]*”|„[^“”]*[“”]")
# An adjective or pronoun before the weekday agrees with its gender, so a swap would
# break the sentence: «в прошлый понедельник, 15 декабря».
_AGREEING_WORD_RE = re.compile(
    r"(?:[ыио]й|[аую]ю|[ая]я|[ое]е|[ое]го|[ое]му|[ыи]м|эт[оуаи]\w*|сам\w*|кажд\w*)$", re.IGNORECASE
)
_ACCUSATIVE_PREPOSITIONS = frozenset({"в", "во", "на", "за", "про"})
# «15-го» without a month is resolved only in a window this short.
_MAX_DAYS_WITHOUT_MONTH = 14
_MAX_CALENDAR_DAYS = 16


@dataclass(frozen=True)
class ArticleCalendar:
    """Local dates of the reporting window."""

    start: dt.date
    end: dt.date

    @classmethod
    def from_context(cls, context: object) -> ArticleCalendar | None:
        window = getattr(context, "publication_window", None)
        if not isinstance(window, PublicationWindow):
            return None
        zone = get_timezone(getattr(context, "edition_timezone", "") or "UTC")
        start, end = (
            (value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc))
            .astimezone(zone)
            .date()
            for value in (window.lookback_start, window.snapshot_at)
        )
        return cls(start, end)

    def resolve(self, day: int, month: str | None) -> dt.date | None:
        """The date nearest to the window end that the prose can mean."""
        if month is None:
            if (self.end - self.start).days > _MAX_DAYS_WITHOUT_MONTH:
                return None
            nearby = (self.end + dt.timedelta(days=n) for n in range(-14, 15))
            candidates = [date for date in nearby if date.day == day]
        else:
            month_number = _MONTHS.index(month.lower()) + 1
            candidates = []
            for year in range(self.end.year - 1, self.end.year + 2):
                try:
                    candidates.append(dt.date(year, month_number, day))
                except ValueError:
                    continue
        return min(candidates, key=lambda date: abs((date - self.end).days), default=None)

    def prompt_block(self) -> str:
        """The weekdays the writer may name; long windows list Mondays only."""
        days = [self.start + dt.timedelta(days=n) for n in range((self.end - self.start).days + 1)]
        # A few days ahead: announcements name future dates.
        days += [self.end + dt.timedelta(days=n) for n in range(1, 4)]
        label = "CALENDAR"
        if len(days) > _MAX_CALENDAR_DAYS + 3:
            days = [day for day in days if day.weekday() == 0]
            label = "CALENDAR (Mondays)"
        listed = "; ".join(
            f"{day.day} {_MONTHS[day.month - 1]} {day.year} — {_FORMS[day.weekday()][0]}"
            for day in days
        )
        return (
            f"{label}: {listed}. Take the weekday of a date only from this calendar, "
            "never from memory."
        )


def _outside_quotes(text: str) -> list[re.Match[str]]:
    quoted = [match.span() for match in _QUOTED_RE.finditer(text)]
    return [
        match
        for match in _WEEKDAY_DATE_RE.finditer(text)
        if not any(start <= match.start("weekday") < end for start, end in quoted)
    ]


def _mismatches(text: str, calendar: ArticleCalendar) -> list[tuple[re.Match[str], dt.date]]:
    found: list[tuple[re.Match[str], dt.date]] = []
    for match in _outside_quotes(text):
        date = calendar.resolve(int(match["day"]), match["month"])
        if date is not None and _WEEKDAY_BY_FORM[match["weekday"].lower()] != date.weekday():
            found.append((match, date))
    return found


def weekday_date_mismatches(text: str, calendar: ArticleCalendar) -> tuple[str, ...]:
    """Describe every weekday in the prose that contradicts its date."""
    return tuple(
        f"«{match['weekday']} … {match['day']}» ({date:%d.%m.%Y} — {_FORMS[date.weekday()][0]})"
        for match, date in _mismatches(text, calendar)
    )


def _date_is_sourced(date: dt.date, supports: Sequence[object], zone_name: str) -> bool:
    zone = get_timezone(zone_name or "UTC")
    for support in supports:
        sent_at = getattr(support, "sent_at", None) or getattr(support, "observed_at", None)
        if sent_at is not None:
            aware = sent_at if sent_at.tzinfo else sent_at.replace(tzinfo=dt.timezone.utc)
            if aware.astimezone(zone).date() == date:
                return True
        source = f"{getattr(support, 'text', '')} {getattr(support, 'source_text', '')}"
        if re.search(rf"(?<!\d){date.day}(?!\d)", source):
            return True
    return False


def repair_weekday_dates(
    text: str, calendar: ArticleCalendar | None, supports: Sequence[object], zone_name: str
) -> str:
    """Replace a weekday that contradicts a date established by the cited supports.

    When no cited support establishes the date, the date itself may be the mistake. The
    text then stays as it is, and the quality check reports it to the editor.
    """
    if calendar is None or not text:
        return text
    for match, date in reversed(_mismatches(text, calendar)):
        before = (match["before"] or "").lower()
        if _AGREEING_WORD_RE.search(before) or not _date_is_sourced(date, supports, zone_name):
            continue
        weekday = match["weekday"]
        row = _FORMS[_WEEKDAY_BY_FORM[weekday.lower()]]
        case = row.index(weekday.lower())
        if case == 0 and row[0] == row[1] and before in _ACCUSATIVE_PREPOSITIONS:
            case = 1
        replacement = _FORMS[date.weekday()][case]
        if weekday[:1].isupper():
            replacement = replacement.capitalize()
        start = match.start("weekday")
        head = text[:start]
        if before in {"в", "во", "с", "со"}:
            # «во вторник», «со вторника», but «в среду», «с четверга».
            preposition = before[0] + ("о" if date.weekday() == 1 else "")
            if match["before"][:1].isupper():
                preposition = preposition.capitalize()
            head = text[: match.start("before")] + preposition + text[match.end("before") : start]
        text = head + replacement + text[match.end("weekday") :]
    return text
