# ruff: noqa: S101
"""Weekdays agree with their dates, and Ukrainian source words do not reach Russian prose."""

from __future__ import annotations

import datetime as dt

import pytest

from src.domain.edition_terminology import standardize_object_names
from src.processing.source_wording import restore_source_wording
from src.publication.article_calendar import (
    ArticleCalendar,
    repair_weekday_dates,
    weekday_date_mismatches,
)
from src.publication.article_context import (
    ArticleEditorialContext,
    ArticleSupport,
    PublicationWindow,
)
from src.publication.article_quality_policy import article_quality_policy
from src.publication.article_wording import repair_reader_wording
from src.publication.digest_narrative import (
    DigestEditorialItemDraft,
    DigestNarrativeBlockDraft,
    DigestNarrativeDraft,
    sanitize_digest_narrative_draft,
)
from src.publication.digest_place_areas import non_places_presented_as_places
from src.publication.source_language import (
    repair_source_language_words,
)

UTC = dt.timezone.utc
ZONE = "Europe/Kyiv"
SNAPSHOT = dt.datetime(2026, 12, 20, 17, 0, tzinfo=UTC)


def _support(text: str, sent_at: dt.datetime | None) -> ArticleSupport:
    return ArticleSupport(
        support_id="s1",
        text=text,
        source_text=text,
        support_kind="evidence",
        publication_use="PUBLISH",
        source_refs=(),
        fragment_ids=(1,),
        source_item_ids=(1,),
        observed_at=sent_at,
        temporal_role="CURRENT_WINDOW",
        evidence_kind="community_report",
        story_id="story:1",
        sent_at=sent_at,
    )


def _context(support: ArticleSupport, days: int = 7) -> ArticleEditorialContext:
    return ArticleEditorialContext(
        edition_slug="berdyansk",
        headline_candidates=(),
        support_index=(support,),
        support_by_id={support.support_id: support},
        recurring_topics=(),
        publication_window=PublicationWindow(
            snapshot_at=SNAPSHOT, lookback_start=SNAPSHOT - dt.timedelta(days=days)
        ),
        edition_timezone=ZONE,
    )


SENT_15 = _support("Все котельные остаются в работе.", dt.datetime(2026, 12, 15, 5, 29, tzinfo=UTC))
CALENDAR = ArticleCalendar(dt.date(2026, 12, 13), dt.date(2026, 12, 20))


@pytest.mark.parametrize(
    ("wrong", "right"),
    [
        ("В понедельник 15-го диспетчер сообщал", "Во вторник 15-го диспетчер сообщал"),
        ("утром в пятницу, 15 декабря,", "утром во вторник, 15 декабря,"),
        ("Четверг, 15 декабря: свет", "Вторник, 15 декабря: свет"),
        ("с четверга, 15 декабря", "со вторника, 15 декабря"),
        ("к среде, 15 декабря", "к вторнику, 15 декабря"),
    ],
)
def test_weekday_follows_a_date_the_sources_establish(wrong: str, right: str) -> None:
    assert repair_weekday_dates(wrong, CALENDAR, [SENT_15], ZONE) == right


@pytest.mark.parametrize(
    "text",
    [
        "Во вторник 15-го диспетчер сообщал",
        "в ночь с четверга на пятницу, 18–19 декабря",
        "в понедельник 15 домов остались без света",
        "«В понедельник 15-го дадут свет», — говорил житель",
        "в прошлый понедельник, 15 декабря",
    ],
)
def test_text_without_a_safe_correction_is_unchanged(text: str) -> None:
    assert repair_weekday_dates(text, CALENDAR, [SENT_15], ZONE) == text


def test_unsourced_date_is_reported_and_not_rewritten() -> None:
    # The source named the weekday; the model may have computed the date.
    support = _support("Обещали включить в пятницу.", dt.datetime(2026, 12, 16, 9, 0, tzinfo=UTC))
    text = "Свет обещали в пятницу, 19 декабря."

    assert repair_weekday_dates(text, CALENDAR, [support], ZONE) == text
    assert weekday_date_mismatches(text, CALENDAR) == ("«пятницу … 19» (19.12.2026 — суббота)",)
    assert article_quality_policy("WEEKDAY_DATE_MISMATCH").publication_effect == (
        "repair_recommended"
    )


def test_day_without_month_is_not_resolved_in_a_long_window() -> None:
    calendar = ArticleCalendar(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert calendar.resolve(15, None) is None
    assert calendar.resolve(15, "ноября") == dt.date(2026, 11, 15)


def test_date_before_new_year_resolves_to_the_old_year() -> None:
    calendar = ArticleCalendar(dt.date(2026, 12, 28), dt.date(2027, 1, 3))

    assert calendar.resolve(30, "декабря") == dt.date(2026, 12, 30)


def test_writer_receives_the_calendar_of_the_window() -> None:
    calendar = ArticleCalendar.from_context(_context(SENT_15))

    assert calendar is not None
    block = calendar.prompt_block()
    assert "15 декабря 2026 — вторник" in block
    assert "20 декабря 2026 — воскресенье" in block


def test_long_window_calendar_lists_mondays() -> None:
    calendar = ArticleCalendar.from_context(_context(SENT_15, days=365))

    assert calendar is not None
    block = calendar.prompt_block()
    assert "14 декабря 2026 — понедельник" in block
    assert "вторник" not in block


@pytest.mark.parametrize(
    ("wrong", "right"),
    [
        ("из-за прорыва водогона дома", "из-за прорыва водопровода дома"),
        ("Водогон прорвало", "Водопровод прорвало"),
        ("инструментом залякивания людей", "инструментом запугивания людей"),
        ("работ по перевязке водовода", "работ по переврезке водовода"),
        ("до окончания перефрезки водоводов", "до окончания переврезки водоводов"),
        ("перевязка раны", "перевязка раны"),
        ("житель написал: «прорыв водогона»", "житель написал: «прорыв водогона»"),
    ],
)
def test_known_source_words_are_translated(wrong: str, right: str) -> None:
    assert repair_source_language_words(wrong) == right
    assert repair_source_language_words(right) == right


def test_article_wording_combines_the_repairs() -> None:
    context = _context(SENT_15)

    assert (
        repair_reader_wording("В понедельник 15-го прорвало водогон.", context, [SENT_15])
        == "Во вторник 15-го прорвало водопровод."
    )


def test_digest_sanitizer_translates_known_source_words() -> None:
    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="b1",
                items=(
                    DigestEditorialItemDraft(
                        headline="Прорыв водогона",
                        body="Часть домов без воды из-за водогона.",
                    ),
                ),
            ),
        )
    )

    item = sanitize_digest_narrative_draft(draft).blocks[0].items[0]

    assert "водогон" not in f"{item.headline} {item.body}".lower()


WATER_MAIN = (
    "В связи с работами по переврезке водовода Самотёк 15 декабря с 08:00 "
    "будет ограничено водоснабжение."
)


@pytest.mark.parametrize(
    "phrase",
    [
        "перевязке водовода на Самотёк",
        "перевязке водовода на улице Самотёк",
        "переврезке водовода Самотек",
        "переврезке водовода «Самотёк»",
        "переврезке водовода на «Самотёк»",
    ],
)
def test_water_main_name_never_reads_as_a_place(phrase: str) -> None:
    support = _support(WATER_MAIN, dt.datetime(2026, 12, 15, 6, 0, tzinfo=UTC))
    text = f"15 декабря с 8:00 из-за работ по {phrase} воды не было."
    expected = "15 декабря с 8:00 из-за работ по переврезке водовода «Самотёк» воды не было."
    assert repair_reader_wording(text, _context(support), [support]) == expected
    assert repair_reader_wording(expected, _context(support), [support]) == expected


def test_object_name_repair_keeps_streets_quotes_and_common_words() -> None:
    for text in (
        "Ремонт водовода на улице Морозова",
        "«Чинят водовод на Самотёк», пишет житель",
        "Отопление работает самотёком",
    ):
        assert standardize_object_names(text, "berdyansk") == text


def test_named_water_main_without_its_noun_is_reported() -> None:
    assert non_places_presented_as_places("berdyansk", "Работы на Самотёк продолжаются.")
    assert not non_places_presented_as_places("berdyansk", "Переврезка водовода «Самотёк».")


def test_gate_restores_the_name_of_the_main() -> None:
    assert (
        restore_source_wording("Работы по перевязке водовода на Самотёк", [WATER_MAIN])
        == "Работы по переврезке водовода Самотёк"
    )
