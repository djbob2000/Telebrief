"""The closed wording repairs shared by draft preparation and editor patches."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from src.domain.edition_terminology import standardize_object_names
from src.publication.article_calendar import ArticleCalendar, repair_weekday_dates
from src.publication.article_kitchen import repair_chat_kitchen_phrases
from src.publication.source_language import repair_source_language_words

if TYPE_CHECKING:
    from src.publication.article_context import ArticleEditorialContext, ArticleSupport


def repair_reader_wording(
    text: str,
    context: ArticleEditorialContext | None,
    supports: Sequence[ArticleSupport],
) -> str:
    """Fix chat-kitchen phrases, known untranslated words, object names and wrong weekdays."""
    repaired = repair_source_language_words(repair_chat_kitchen_phrases(text))
    if context is None:
        return repaired
    repaired = standardize_object_names(repaired, context.edition_slug)
    return repair_weekday_dates(
        repaired, ArticleCalendar.from_context(context), supports, context.edition_timezone
    )
