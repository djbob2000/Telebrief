"""Run 470: traces of the residents' exchange and repeated statements in a digest."""

# ruff: noqa: S101

from types import SimpleNamespace

import pytest

from src.publication.digest_narrative import (
    _fix_chat_leaks,
    _fix_redundant_headline_and_body,
)
from src.publication.digest_quality_diagnostics import (
    _SOURCE_META_NARRATION_RE,
    _repeated_schedule,
    repeated_outage_item_indexes,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Света нет, а другой участник обсуждения спрашивает, ждать ли 17 дней.",
            "Света нет, а другой житель спрашивает, ждать ли 17 дней.",
        ),
        ("По словам участников чата, света нет.", "По словам жителей, света нет."),
        ("Жители в обсуждении пишут, что света нет.", "Жители пишут, что света нет."),
        ("В переписке жители ожидают свет к 18:00.", "Жители ожидают свет к 18:00."),
        (
            "В старом ответе на вопрос об отоплении говорилось, что его выключили.",
            "Ранее об отоплении говорилось, что его выключили.",
        ),
        # A public discussion, a contest participant and an exact quote are not kitchen.
        (
            "В обсуждении бюджета участвовали депутаты.",
            "В обсуждении бюджета участвовали депутаты.",
        ),
        ("Участник соревнований получил медаль.", "Участник соревнований получил медаль."),
        (
            "Житель сказал: «участник обсуждения прав».",
            "Житель сказал: «участник обсуждения прав».",
        ),
    ],
)
def test_exchange_between_residents_is_not_shown(text, expected):
    assert _fix_chat_leaks(text) == expected
    assert _fix_chat_leaks(expected) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Электричество отключили после 8 утра — автор ссылается на новость.",
        "В ответ на вопрос о воде житель объяснил, что нет света.",
        "Один из участников пишет, что автобус не ходит.",
    ],
)
def test_remaining_exchange_narration_goes_to_the_editor(text):
    assert _SOURCE_META_NARRATION_RE.search(text)


def test_headline_that_opens_the_body_leaves_its_attribution_there():
    headline = "Отопления нет по всему городу, сообщают жители"
    rest = "; один из них уточняет, что тепла нет с 8 утра."
    assert _fix_redundant_headline_and_body(headline, "Отопления нет по всему городу" + rest) == (
        "",
        headline + rest,
    )
    attributed = "По словам жителей, отопления нет по всему городу" + rest
    assert _fix_redundant_headline_and_body(headline, attributed) == ("", attributed)


@pytest.mark.parametrize(
    ("headline", "body", "kept"),
    [
        (
            "Без света и отопления, газ есть",
            "По сообщению жителя, в Бердянске нет света и отопления, но газ есть.",
            False,
        ),
        ("На Молокозаводе нет газа", "По сообщению жителя, на Молокозаводе газа нет.", False),
        # The sentence adds a cause or a figure, or the passage goes on.
        ("Взрыв и дым на РТС", "Утром был сильный взрыв и дым на РТС, загорелся склад.", True),
        ("На Горе нет света", "По словам жителя, на Горе нет света 10 дней.", True),
        ("На Горе нет света", "По словам жителя, на Горе нет света. Воду дают.", True),
    ],
)
def test_headline_is_dropped_only_when_the_body_adds_nothing(headline, body, kept):
    assert _fix_redundant_headline_and_body(headline, body) == (headline if kept else "", body)


def _items(*pairs):
    return [SimpleNamespace(headline=h, body=b) for h, b in pairs]


def test_second_item_on_a_citywide_outage_is_reported_for_merging():
    citywide = ("Отопления нет по всему городу", "Тепла нет с 8 утра, уточняет житель.")
    repeat = ("Без света и отопления", "В Бердянске нет света и отопления.")
    water = ("Вода на Азмоле", "На Азмоле днём нет воды, газ есть.")
    assert repeated_outage_item_indexes(_items(citywide, water, repeat)) == (0, 2)


def test_outages_at_two_named_places_stay_separate():
    items = _items(
        ("На Красной нет отопления", "На улице Красной нет отопления."),
        ("Детская больница без тепла", "В детской больнице нет света и тепла."),
    )
    assert repeated_outage_item_indexes(items) == ()


def test_same_schedule_twice_in_one_item_is_found():
    first = "Плановые работы идут 14–16 декабря с 08:00 до 18:00."
    assert _repeated_schedule(f"{first} Приказ: с 14 по 16 декабря, с 8:00 до 18:00.")
    assert not _repeated_schedule(f"{first} Ещё одни работы: 17–18 декабря с 08:00 до 18:00.")
