"""Reposts of country-wide air monitoring, which report nothing about the edition's city.

Regional groups forward posts about strategic bombers, launch areas and planned missile
strikes. The fragmenter splits such a post, so one paragraph («в районе пусковых рубежей они
будут ближе к 03:30») no longer says that «они» are bombers over another country's airfield
and reads like a local warning. The whole source message decides, not the single paragraph.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from src.processing.edition_scope import (
    _FIRST_PERSON_LOCAL_DEIXIS_RE,
    EditionScopeConfig,
    FragmentMessageContext,
    _contains_any_anchor,
    _norm_geo_text,
    _settlement_anchors,
)

# «Калибр», «ракета» or «борт» alone also occur in local reports, so they are not markers.
_STRATEGIC_AIR_RE = re.compile(
    r"\bту[\s-]?(?:22|95|160)|\bмиг[\s-]?31|\bмі[гґ][\s-]?31"
    r"|\bпусков\w*\s+(?:рубеж\w*|маневр\w*)|\bпускі?ов\w*\s+рубеж\w*"
    r"|\bстратег[иі]ч\w*\s+(?:ав[иі]ац\w*|бомбард\w*)"
    r"|\bбомбардиров?щик\w*|\bбомбардувальник\w*"
    r"|\bнос[иі]\w*\s+(?:крылатых|крилатих)\s+ракет"
)


def is_country_wide_air_monitoring(
    fragments: Sequence[FragmentMessageContext],
    *,
    scope: EditionScopeConfig,
    geo_context: object | None,
) -> bool:
    """Return True when every source message only follows bombers and launch areas.

    A message that names the edition's city or a district settlement, or speaks of the
    author's own place («у нас»), stays with Gate: it may warn about the city itself.
    """
    if not fragments:
        return False
    settlements = _settlement_anchors(scope, geo_context)  # type: ignore[arg-type]
    for fragment in fragments:
        texts = (
            *fragment.earlier_message_texts,
            fragment.text,
            *fragment.later_message_texts,
        )
        if not any(_STRATEGIC_AIR_RE.search(_norm_geo_text(text)) for text in texts):
            return False
        if _FIRST_PERSON_LOCAL_DEIXIS_RE.search(_norm_geo_text(fragment.text)):
            return False
        if any(_contains_any_anchor(text, settlements) for text in texts):
            return False
    return True
