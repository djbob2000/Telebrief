"""Run 499: a borrowed date, an invented «official version» and a recap ending."""

# ruff: noqa: S101, RUF001
from types import SimpleNamespace

import pytest

from src.processing.event_triage import _GATE_V2_SYSTEM_PROMPT
from src.processing.reply_parent_values import reply_parent_only_values
from src.publication.article_composition_links import (
    composition_link_findings,
    recapped_clauses,
)

PARENT = "Ее нет с 20.декабря. Водоканал не знает, будет ли сегодня свободен генератор."
REPLY = "Даже если генератор будет свободен...не уверена, что сегодня он поможет"


def _values(text: str, own: str, parent: str, places: tuple[str, ...] = ()) -> tuple[str, ...]:
    return reply_parent_only_values(
        text, own_texts=[own, "22"], parent_texts=[parent], place_names=places
    )


def test_a_date_of_the_parent_is_not_the_reply_s_own():
    assert _values("Генератор Водоканала, свободный с 20 декабря, может не помочь.", REPLY, PARENT)
    assert not _values("Генератор Водоканала может сегодня не помочь.", REPLY, PARENT)


@pytest.mark.parametrize(
    ("text", "own", "parent", "places"),
    [
        # The reply states the value itself.
        ("Света нет 7 суток.", "у нас тоже 7 сутки", "без света 7 суток", ()),
        # A direct answer confirms or denies the parent's value.
        ("Аптек, работающих до 19:30, нет.", "Нет таких", "какая аптека до 19:30?", ()),
        # A house number and a place name are referents.
        ("На Пионерской 57 отключили свет.", "Не удивили", "Пионерская 57 отключили", ()),
        ("На 8 Марта света нет.", "Уже выключили", "8 марта дали", ("8 Марта",)),
        # The day the reply was posted.
        ("22 декабря воды нет.", "воды нет", "обещали 22 декабря", ()),
    ],
)
def test_legitimate_values_are_kept(text, own, parent, places):
    assert _values(text, own, parent, places) == ()


def test_a_borrowed_switching_time_is_caught():
    assert _values(
        "Свет дали в 13:40 и вырубили в 14:30.",
        "А вот Вы даже соврали насчет света",
        "свет дали 13  40 в 14   30 вырубили",
    ) == ("13:40", "14:30")


def test_gate_keeps_the_direction_of_a_cause():
    assert "Keep the direction of a cause" in _GATE_V2_SYSTEM_PROMPT


def _article(*texts: str, source: str = "Удар по ремонтному подразделению"):
    paragraphs = [
        SimpleNamespace(text=text, cited_support_ids=("s1",), claims=()) for text in texts
    ]
    context = SimpleNamespace(
        support_by_id={"s1": SimpleNamespace(text=source, source_text=source)}
    )
    return SimpleNamespace(sections=[SimpleNamespace(paragraphs=paragraphs)]), context


def _codes(*texts: str, source: str = "Удар по ремонтному подразделению") -> list[str]:
    draft, context = _article(*texts, source=source)
    return [finding.code for finding in composition_link_findings(draft, context)]  # type: ignore[arg-type]


def test_official_report_is_not_the_version_of_what_residents_heard():
    text = "Официальная версия ночных событий появилась к вечеру."
    assert _codes(text) == ["UNSUPPORTED_OFFICIAL_ACCOUNT"]
    assert _codes(text, source="Официальная версия событий: удар") == []
    assert _codes("Официального объяснения ночным звукам нет.") == []


def test_closing_recap_is_sent_to_the_editor():
    body = (
        "Автобусы с автовокзала отходят по графику; груз можно передать через водителя автобуса.",
        "Воду в городе ищут по районам и по вечерам.",
        "На Пионерской открылся магазин.",
    )
    closing = (
        "Повестка не останавливается: автобусы с автовокзала отходят по графику, груз можно "
        "передать через водителя автобуса, а в Колонии нашлась собака с ошейником."
    )
    assert _codes(*body, closing) == ["CLOSING_RECAP"]
    assert _codes(*body, "В Колонии нашлась собака с ошейником.") == []


def test_attribution_alone_is_not_a_recap():
    assert (
        recapped_clauses(
            "По словам одного из жителей, воды нет.", ["По словам одного из жителей, тихо."]
        )
        == []
    )
