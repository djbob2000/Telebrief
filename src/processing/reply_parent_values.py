"""Dates, clock times and durations a reply's evidence took from its parent message.

A reply may inherit only the referent it needs («his generator», «that street»). Run 499:
the parent said the water had been off since 20 December, the reply spoke of a generator,
and the extraction published «a generator free since 20 December».

House, route and floor numbers are referents, so only dated or measured values count.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from src.domain.event_payload import EventPayload

_MONTH = (
    r"(?:январ|феврал|март|апрел|ма[йя]\b|июн|июл|август|сентябр|октябр|ноябр|декабр|"
    r"січ|лют|берез|квіт|трав|черв|лип|серп|верес|жовт|листопад|груд)"
)
_VALUE_RES = (
    # 18:00, 18.00, 18-12
    re.compile(r"(?<![\d.,/])([01]?\d|2[0-3])\s?[:.\-]\s?[0-5]\d(?![\d/])"),
    re.compile(r"(?<!\d)(\d{1,2})[\s.\-]{1,3}" + _MONTH, re.IGNORECASE),
    re.compile(
        r"(?<!\d)(\d{1,3})(?:\s*-?\s*(?:й|я|е|ю|го|х|ти))?\s*"
        r"(?:мин|час|сут|дн[яей]|день|ден[ья]|недел|тижн|месяц|місяц|год(?:а|у)?\b|лет\b|рок)",
        re.IGNORECASE,
    ),
)
_NUMBER_RE = re.compile(r"\d+")
# «Да», «Нет таких»: the reply confirms or denies the parent's own statement.
_DIRECT_ANSWER_RE = re.compile(
    r"^\W*(?:да|нет|нету|ага|угу|так|ні|точно|верно|именно|конечно|правда)\b", re.IGNORECASE
)


def _numbers(texts: Sequence[str]) -> set[int]:
    return {int(number) for text in texts for number in _NUMBER_RE.findall(text)}


def reply_parent_only_values(
    text: str,
    *,
    own_texts: Sequence[str],
    parent_texts: Sequence[str],
    place_names: Iterable[str] = (),
) -> tuple[str, ...]:
    """Return dated or measured values of ``text`` that only a reply parent states.

    ``own_texts`` holds everything the story may cite, with the day it was posted.
    ``place_names`` keeps a place such as «8 Марта» from being read as a date.
    """
    if not text or not any(parent.strip() for parent in parent_texts):
        return ()
    if any(_DIRECT_ANSWER_RE.match(own) for own in own_texts):
        return ()
    for name in place_names:
        if name and any(char.isdigit() for char in name):
            text = re.sub(re.escape(name), " ", text, flags=re.IGNORECASE)
    own_numbers = _numbers(own_texts)
    parent_numbers = _numbers(parent_texts)
    found = [
        match.group(0).strip()
        for pattern in _VALUE_RES
        for match in pattern.finditer(text)
        if int(match.group(1)) in parent_numbers and int(match.group(1)) not in own_numbers
    ]
    return tuple(dict.fromkeys(found))


def publish_items_with_parent_values(
    payload: EventPayload,
    *,
    own_texts: Sequence[str],
    parent_texts: Sequence[str],
    place_names: Iterable[str] = (),
) -> tuple[int, ...]:
    """Return indexes of PUBLISH evidence items that borrowed a value from a parent."""
    return tuple(
        index
        for index, item in enumerate(payload.evidence_items)
        if item.publication_use == "PUBLISH"
        and reply_parent_only_values(
            item.text, own_texts=own_texts, parent_texts=parent_texts, place_names=place_names
        )
    )
