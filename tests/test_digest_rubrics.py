# ruff: noqa: S101
"""Deterministic presentation-rubric priority rules."""

from __future__ import annotations

import asyncio

import pytest

from src.config_loader import DigestRubricConfig, DigestRubricsConfig
from src.editorial_models import StoryCard
from src.publication.rubrics import DigestRubricClassifier


def _rubrics(*rubric_ids: str, fallback_id: str = "other") -> DigestRubricsConfig:
    items = [
        DigestRubricConfig(
            id=rubric_id,
            name=rubric_id,
            description=rubric_id,
            fallback=rubric_id == fallback_id,
        )
        for rubric_id in rubric_ids
    ]
    if fallback_id not in rubric_ids:
        items.append(
            DigestRubricConfig(
                id=fallback_id,
                name=fallback_id,
                description=fallback_id,
                fallback=True,
            )
        )
    return DigestRubricsConfig(items=tuple(items))


def _classify(card: StoryCard, rubrics: DigestRubricsConfig) -> str:
    classified, _ = asyncio.run(DigestRubricClassifier().classify([card], rubrics=rubrics))
    return classified[0].rubric_id


def _card(*, topic: str, summary: str, category: str) -> StoryCard:
    return StoryCard(
        id="story-1",
        topic=topic,
        importance="medium",
        summary=summary,
        category=category,
    )


def test_current_dog_training_course_overrides_legacy_economy_category() -> None:
    card = _card(
        topic="Курс дрессировки собак в ДОСААФ",
        summary="В Бердянске открыт курс дрессировки собак в ДОСААФ",
        category="economy",
    )

    actual = _classify(card, _rubrics("economy", "education_culture"))

    assert actual == "education_culture"


def test_taxi_booking_is_transport_despite_connection_context() -> None:
    card = _card(
        topic="Заказ такси через приложение в Бердянске",
        summary="Такси можно заказать через приложение, особенно когда нет связи.",
        category="communications",
    )
    assert _classify(card, _rubrics("mobility", "communications")) == "mobility"


def test_connection_outage_with_a_taxi_mention_remains_communications() -> None:
    card = _card(
        topic="В Бердянске пропала мобильная связь",
        summary="Из-за отключения связи жители не могут вызвать такси.",
        category="communications",
    )
    assert _classify(card, _rubrics("mobility", "communications")) == "communications"


def test_safety_event_during_courses_keeps_safety_priority() -> None:
    card = _card(
        topic="Пожар во время курсов в учебном корпусе",
        summary="Во время занятий в здании произошёл пожар",
        category="education_culture",
    )

    actual = _classify(card, _rubrics("education_culture", "safety"))

    assert actual == "safety"


def test_currency_exchange_rate_course_remains_in_economy() -> None:
    card = _card(
        topic="Курс доллара и евро в обменных пунктах",
        summary="Обменники обновили курсы валют на сегодня",
        category="economy",
    )

    actual = _classify(card, _rubrics("economy", "education_culture"))

    assert actual == "economy"


@pytest.mark.parametrize("price", ["500 рублей", "50 долларов"], ids=["rubles", "dollars"])
def test_paid_dog_training_course_remains_in_education(price: str) -> None:
    card = _card(
        topic="Платный курс дрессировки собак в ДОСААФ",
        summary=f"Жителей приглашают на курс дрессировки собак стоимостью {price}",
        category="economy",
    )

    actual = _classify(card, _rubrics("economy", "education_culture"))

    assert actual == "education_culture"


def test_past_schooling_mention_does_not_reclassify_economic_story() -> None:
    card = _card(
        topic="Владелец магазина расширяет торговлю",
        summary="Предприниматель, который учился в школе Бердянска, открыл новый магазин",
        category="economy",
    )

    actual = _classify(card, _rubrics("economy", "education_culture"))

    assert actual == "economy"


def test_bus_route_course_context_remains_in_mobility() -> None:
    card = _card(
        topic="Автобус №4 вернулся на обычный курс",
        summary="Маршрут снова проходит по прежней траектории",
        category="transport",
    )

    actual = _classify(card, _rubrics("mobility", "education_culture"))

    assert actual == "mobility"


def test_education_override_uses_a_configured_compatible_rubric_id() -> None:
    card = _card(
        topic="Открыт набор на курсы дрессировки собак",
        summary="ДОСААФ приглашает жителей на обучение",
        category="economy",
    )

    actual = _classify(card, _rubrics("economy", "education"))

    assert actual == "education"


def test_missing_education_destination_keeps_the_valid_fallback() -> None:
    card = _card(
        topic="Открыт набор на курсы дрессировки собак",
        summary="ДОСААФ приглашает жителей на обучение",
        category="economy",
    )

    actual = _classify(card, _rubrics("other"))

    assert actual == "other"


def test_dosaaf_enrollment_with_empty_category_is_classified_as_education() -> None:
    card = _card(
        topic="Бердянский клуб ДОСААФ открыл набор на дрессировку собак по программе ОКД",
        summary=(
            "Бердянский клуб служебного собаководства ЗРОО ДОСААФ объявил набор на курс "
            "дрессировки ОКД. Детали уточняются."
        ),
        category="",
    )

    actual = _classify(card, _rubrics("economy", "education_culture"))

    assert actual == "education_culture"


def test_enrollment_on_training_without_the_word_course_is_education() -> None:
    card = _card(
        topic="Бердянский клуб ДОСААФ открыл набор на дрессировку собак по программе ОКД",
        summary="Клуб служебного собаководства объявил набор на дрессировку собак.",
        category="general",
    )

    actual = _classify(card, _rubrics("economy", "education_culture"))

    assert actual == "education_culture"


@pytest.mark.parametrize(
    ("topic", "summary", "expected_rubric"),
    [
        (
            "В школе, где проводят курсы дрессировки, отключили свет",
            "После аварии здание осталось без электричества.",
            "infrastructure",
        ),
        (
            "Автобус №4 не идет к клубу, где открыт набор на курс дрессировки",
            "Маршрут изменен.",
            "mobility",
        ),
        (
            "Банкомат в школе, где проходят курсы, временно не работает",
            "Жителям недоступно снятие наличных.",
            "civic_services",
        ),
        (
            "Пожар в школе, где проходят курсы дрессировки",
            "В здании произошло возгорание.",
            "safety",
        ),
    ],
    ids=["school-power-outage", "club-transit", "school-atm", "school-fire"],
)
def test_higher_priority_story_with_course_location_keeps_its_rubric(
    topic: str,
    summary: str,
    expected_rubric: str,
) -> None:
    card = _card(topic=topic, summary=summary, category="")

    actual = _classify(
        card,
        _rubrics("education_culture", "infrastructure", "mobility", "civic_services", "safety"),
    )

    assert actual == expected_rubric


@pytest.mark.parametrize(
    ("topic", "summary"),
    [
        (
            "Житель сообщает о шумной ночи и множестве «бахов»",
            "Житель сообщает, что сегодня шумно и слышно много «бахов».",
        ),
        (
            "Житель сообщает о сильном звуке, от которого «чуть не вынесло двери»",
            "Житель сообщает о сильном звуке, от которого, по его словам, чуть не вынесло двери.",
        ),
        ("Ночью в районе порта сильно бахнуло", "Жители слышали один громкий удар."),
        ("Слышно «бах бах» со стороны порта", "Житель описывает звуки ночью."),
        ("В доме на Лермонтова выбило окна", "Жильцы заклеивают проёмы плёнкой."),
    ],
    ids=["bakhi-plural", "doors-blown-out", "bakhnulo", "bakh-bakh", "windows-blown-out"],
)
def test_blast_described_by_sound_or_effect_joins_the_safety_rubric(
    topic: str,
    summary: str,
) -> None:
    card = _card(topic=topic, summary=summary, category="")

    actual = _classify(card, _rubrics("focus", "infrastructure", "safety"))

    assert actual == "safety"


@pytest.mark.parametrize(
    ("topic", "summary"),
    [
        ("На улице Баха дали свет", "По сообщению жителя, на улице Баха, 42 появился свет."),
        ("В районе Баха свет есть", "Житель сообщает, что свет есть только в районе Баха."),
        (
            "У автовокзала постоянно слышен грохот генераторов",
            "Житель жалуется на шум генераторов у автовокзала.",
        ),
        ("Выбило автомат, в доме нет света", "Жильцы ждут электрика."),
        ("Рабочие вынесли двери при ремонте подъезда", "В подъезде меняют входную группу."),
    ],
    ids=["bach-street", "bach-district", "generator-noise", "tripped-breaker", "renovation-doors"],
)
def test_lookalike_words_do_not_reach_the_safety_rubric(topic: str, summary: str) -> None:
    card = _card(topic=topic, summary=summary, category="")

    actual = _classify(card, _rubrics("focus", "infrastructure", "safety"))

    assert actual != "safety"


def test_transport_topic_with_an_attack_as_cause_stays_in_mobility() -> None:
    card = _card(
        topic="Транспорт и перекрытие улицы",
        summary=(
            "По сообщению жителя, длинные автобусы 4 и 9 частично заменили на маленькие: "
            "улица перекрыта после ночной атаки."
        ),
        category="",
    )

    actual = _classify(card, _rubrics("mobility", "safety"))

    assert actual == "mobility"


def test_power_outage_on_a_street_named_transport_is_not_mobility() -> None:
    # Digest 2026-12-14: the street name «Транспортная» sent a power report to transport.
    card = _card(
        topic=(
            "Жители Бердянска сообщают о многодневных отключениях света — "
            "на улице Транспортной уже две недели"
        ),
        summary="По сообщению жителя, на улице Транспортной света нет уже две недели.",
        category="",
    )

    actual = _classify(card, _rubrics("mobility", "infrastructure"))

    assert actual == "infrastructure"


def test_buses_on_a_named_street_stay_in_mobility() -> None:
    card = _card(
        topic="Автобусы на улице Свободы",
        summary="По сообщению жителя, автобусы по улице Свободы уже ездят.",
        category="",
    )

    actual = _classify(card, _rubrics("mobility", "infrastructure"))

    assert actual == "mobility"


def test_attack_on_a_bus_named_in_the_topic_keeps_safety_priority() -> None:
    card = _card(
        topic="Атака дрона на автобус на Мелитопольском шоссе",
        summary="По сообщению жителя, дрон атаковал рейсовый автобус.",
        category="",
    )

    actual = _classify(card, _rubrics("mobility", "safety"))

    assert actual == "safety"
