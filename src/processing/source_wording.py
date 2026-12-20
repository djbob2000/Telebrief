"""Undo small wording changes by which an extraction alters what its source states.

A model paraphrases source text and may "explain" a name on the way: «переврезка
водовода Самотёк» became «перевязка водовода на улице Самотёк», and planned «работы»
became «аварийные работы». Each repair is closed: it only removes or restores words
that the source itself decides, and it never adds a fact.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from src.domain.event_payload import EventPayload

_STREET_PHRASE_RE = re.compile(
    r"(?P<head>[А-Яа-яЁё]{5,})\s+(?:на|по)\s+(?:улице|ул\.)\s*(?P<name>[А-ЯЁ][а-яё-]{3,})"
)
# A pipe with a proper name: «водовода на Самотёк». Other nouns are left alone, because
# residents often drop a correct «на» («отключили Горького»).
_NAMED_PIPE_RE = re.compile(
    r"(?P<head>\b(?:[Вв]одовод|[Вв]одопровод|[Тт]рубопровод|[Кк]оллектор)[а-яё]*)\s+(?:на|по)\s+"
    r"(?P<name>[А-ЯЁ][а-яё-]{3,})"
)
_HEAD_STEM_LENGTH = 5
_EMERGENCY_WORKS_RE = re.compile(r"\bаварийн\w+\s+(?=работ)", re.IGNORECASE)
_EMERGENCY_SIGNAL_RE = re.compile(
    r"авар[иі]|прорыв|прорив|порыв|порив|поврежд|пошкодж|обрыв|обрив", re.IGNORECASE
)
_BANDAGING_RE = re.compile(r"(?P<head>п)еревязк(?=[аиеоу])", re.IGNORECASE)
_RECONNECTION_RE = re.compile(r"перевр[еі]зк", re.IGNORECASE)


def _fold(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _drop_invented_street(text: str, source: str) -> str:
    """«водовода на улице Самотёк» → «водовода Самотёк» when the source names the main."""

    def restore(match: re.Match[str]) -> str:
        head = re.escape(_fold(match["head"])[:_HEAD_STEM_LENGTH])
        name = re.escape(_fold(match["name"]))
        named_object = re.search(rf"\b{head}\w*\s+[«\"]?{name}\b", source)
        named_street = re.search(rf"\b(?:ул\.?|улиц\w*|вул\.?|вулиц\w*)\s*{name}\b", source)
        if named_object and not named_street:
            return f"{match['head']} {match['name']}"
        return match.group()

    return _NAMED_PIPE_RE.sub(restore, _STREET_PHRASE_RE.sub(restore, text))


def restore_source_wording(text: str, source_texts: Sequence[str]) -> str:
    """Return the text without the street, works type or term that its sources contradict."""
    source = _fold("\n".join(source_texts))
    if not text or not source.strip():
        return text
    restored = _drop_invented_street(text, source)
    if not _EMERGENCY_SIGNAL_RE.search(source):
        restored = _EMERGENCY_WORKS_RE.sub("", restored)
    if _RECONNECTION_RE.search(source) and "перевязк" not in source:
        restored = _BANDAGING_RE.sub(lambda m: f"{m['head']}ереврезк", restored)
    return restored


def restore_payload_source_wording(
    payload: EventPayload, source_texts: Sequence[str]
) -> EventPayload:
    """Apply the closed wording repairs to every text the publications read."""
    return replace(
        payload,
        headline=restore_source_wording(payload.headline, source_texts),
        digest_summary=restore_source_wording(payload.digest_summary, source_texts),
        evidence_items=tuple(
            replace(item, text=restore_source_wording(item.text, source_texts))
            for item in payload.evidence_items
        ),
    )
