"""Say when a momentary safety report was sent.

«В Бердянске слышны выстрелы» tells a reader nothing without a time. Residents write
such remarks while it happens, so the send time of the message is the useful detail.
The time joins the fact text itself, so the writer, the editor and the checks all see
the same grounded value.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from src.domain.resident_clock import load_resident_clock
from src.editorial_models import EditorialAnalysis, StoryElement
from src.publication.evidence import PublicationEvidence

# A drone counts only in flight: «новая информация о дронах» is no moment.
_MOMENT_RE = re.compile(
    r"\b(?:(?<!не )стрел[яь]\w*|стрельб\w*|выстрел\w*|постреля\w*|взрыв\w*|прил[её]т\w*"
    r"|бах|бахну\w*|бахает|бахало|хлопок|хлопк\w*|грох[оа]\w*|жужж\w*|сирен\w*"
    r"|(?:дрон|беспилотн|бпла|шахед)\w*\W+(?:\w+\W+){0,3}(?:лет[яи]т|кружи?[тя]\w*|курс\w*))\b",
    re.IGNORECASE,
)
# The author already gives a time, or tells about the past, a whole period, silence or
# the aftermath. The send time would then date the wrong thing: «в марте при прилёте
# вынесло окна в морге» did not happen at the minute the resident wrote it.
_NOT_THIS_MOMENT_RE = re.compile(
    r"\b\d{1,2}[:.]\d{2}\b|\b20\d{2}\b"
    r"|\b(?:в|около|с|до|после)\s+\d{1,2}\s*(?:час|утра|вечера|ночи|дня)"
    r"|\b(?:вчера|позавчера|завтра|ноч\w*|утр\w*|дн[её]м|веч[ео]р\w*|весь\s+день|кажд\w+"
    r"|недел\w*|месяц\w*|назад|раньше|ранее|давно|предыдущ\w*|прошл\w*"
    r"|летом|зимой|весной|осенью|январ\w*|феврал\w*|март\w*|апрел\w*|мая|мае|июн\w*|июл\w*"
    r"|август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*"
    r"|(?:\d+|два|две|три|четыре|пять|шесть|семь)\s+(?:дня|дней|дні|днів|суток)|за\s+час"
    r"|спрашива\w*|тихо|тишин\w*|после\s+(?:\w+\s+)?(?:прил[её]т|обстрел|взрыв|удар|атак)\w*"
    r"|вынес\w*|выбил\w*|остал\w*|пострада\w*|поврежд\w*|разруш\w*|сгорел\w*)\b",
    re.IGNORECASE,
)
# A live remark is short; a longer post tells a story with its own chronology.
_MAX_LIVE_REMARK_CHARS = 160
_MONTHS = (
    "января февраля марта апреля мая июня июля августа сентября октября ноября декабря"
).split()
_SENT_TIME_RE = re.compile(
    r"; сообщение отправлено (?:\d{1,2} [а-я]+ )?около (?P<clock>\d{2}:\d{2})(?=\.)"
)


def sent_clock(text: str) -> str:
    """Return the send time that :func:`annotate_message_times` added, or an empty string."""
    match = _SENT_TIME_RE.search(text or "")
    return match["clock"] if match else ""


def _live_report_sent_at(item: Any) -> dt.datetime | None:
    """Return the send time of a live safety remark, or None for any other evidence."""
    if (
        isinstance(item, PublicationEvidence)
        and item.publication_use == "PUBLISH"
        and item.kind == "community_report"
        and item.sent_at is not None
        and item.sent_at.tzinfo is not None
        and "?" not in item.text
        and len(item.source_text.strip()) <= _MAX_LIVE_REMARK_CHARS
        and bool(_MOMENT_RE.search(item.text))
        and not _NOT_THIS_MOMENT_RE.search(f"{item.text}\n{item.source_text}")
    ):
        return item.sent_at
    return None


def annotate_message_times(
    analysis: EditorialAnalysis, *, edition_slug: str, snapshot_at: dt.datetime
) -> EditorialAnalysis:
    """Add one send time per Story, on the residents' clock, to its momentary report.

    The earliest report carries the time; repeating it on every remark of one Story
    would only clutter the item. Without a declared resident clock nothing changes.
    """
    zone = load_resident_clock(edition_slug)
    evidence: Mapping[str, Any] = analysis.evidence or {}
    if zone is None or not evidence:
        return analysis

    first: dict[int, tuple[dt.datetime, str]] = {}
    for item in evidence.values():
        sent_at = _live_report_sent_at(item)
        if sent_at is not None:
            candidate = (sent_at, item.text)
            first[item.story_id] = min(first.get(item.story_id, candidate), candidate)
    if not first:
        return analysis

    today = snapshot_at.astimezone(zone).date()
    rewritten: dict[str, tuple[str, str]] = {}
    for story_id, (sent_at, text) in first.items():
        local = sent_at.astimezone(zone)
        day = "" if local.date() == today else f"{local.day} {_MONTHS[local.month - 1]} "
        rewritten[f"story:{story_id}"] = (
            text,
            f"{text.rstrip(' .!…')}; сообщение отправлено {day}около {local:%H:%M}.",
        )

    def element(story_key: str, item: StoryElement) -> StoryElement:
        old, new = rewritten[story_key]
        return replace(item, text=new) if item.text == old else item

    def elements(story_key: str, items: Sequence[StoryElement]) -> list[StoryElement]:
        return [element(story_key, item) for item in items]

    return replace(
        analysis,
        evidence={
            key: replace(item, text=rewritten[story_key][1])
            if (story_key := f"story:{getattr(item, 'story_id', '')}") in rewritten
            and item.publication_use == "PUBLISH"
            and item.text == rewritten[story_key][0]
            else item
            for key, item in evidence.items()
        },
        cards=[
            replace(
                card,
                hard_facts=elements(card.id, card.hard_facts),
                community_observations=elements(card.id, card.community_observations),
                useful_details=elements(card.id, card.useful_details),
            )
            if card.id in rewritten
            else card
            for card in analysis.cards
        ],
    )
