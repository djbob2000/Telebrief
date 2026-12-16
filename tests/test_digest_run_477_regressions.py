"""Reader complaints about the digest of 16 December 2026, on its real source texts."""

# ruff: noqa: S101, RUF001
from pathlib import Path

import pytest

from src.city_context import CityContextResolver
from src.domain.edition_geography import normalize_edition_place_government
from src.processing.fragments import split_into_fragments
from src.processing.source_wording import restore_source_wording
from src.publication.digest_place_areas import non_places_presented_as_places
from src.publication.digest_status_chatter import (
    is_phone_list_notice,
    is_question_only_report,
    is_unlocated_service_remark,
)

WATER_NOTICE = """Хоть иногда новости читайте....
‼ Филиал «Бердянское ПУВКХ» ГУП ЗО «Вода Запорожья» информирует!

Уважаемые жители города Бердянска!

⚙️  В связи с проведением подрядной организацией работ по переврезке водовода Самотёк 15 декабря 2026 года с 08:00 будет временно ограничено водоснабжение по адресам:

📍 от проспекта Ленина до проспекта Пролетарский;

📍 от улицы Коммунаров до улицы Горького.

💧  Подача воды будет восстановлена после завершения работ.

Без централизованного водоснабжения временно останутся 3766 абонентов."""

PHONE_LIST = """🚒 **Пожарная**
+79900000001
+79900000002
 🚓 **Полиция**
**         102**
+79900000003
🚑** Скорая помощь**
        **103**
+79900000004"""


@pytest.fixture(scope="module")
def resolver() -> CityContextResolver:
    return CityContextResolver.from_yaml(Path("data/city_profiles/berdyansk.yaml"))


def test_water_main_is_not_turned_into_a_street() -> None:
    extracted = (
        "15 декабря 2026 года с 08:00 в связи с проведением работ по перевязке "
        "водовода на улице Самотёк будет временно ограничено водоснабжение"
    )
    assert restore_source_wording(extracted, [WATER_NOTICE]) == (
        "15 декабря 2026 года с 08:00 в связи с проведением работ по переврезке "
        "водовода Самотёк будет временно ограничено водоснабжение"
    )


def test_planned_works_are_not_called_emergency_works() -> None:
    text = "Подача воды будет восстановлена после завершения аварийных работ."
    assert "аварийных" not in restore_source_wording(text, [WATER_NOTICE])
    assert restore_source_wording(text, ["Из-за аварии на водоводе воды нет"]) == text


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Ремонт водовода на улице Морозова", "Ремонт водовода на Морозова"),
        ("Ремонт водовода на улице Морозова", "Ремонт водовода Морозова, ул. Морозова"),
        ("На улице Морозова нет света", "Морозова без света"),
    ],
)
def test_real_street_keeps_its_street_word(text: str, source: str) -> None:
    assert restore_source_wording(text, [source]) == text


def test_profile_blocks_samotek_street_but_not_the_water_main() -> None:
    assert non_places_presented_as_places("berdyansk", "Работы на водоводе на улице Самотёк.")
    assert not non_places_presented_as_places("berdyansk", "Переврезка водовода Самотёк.")


def test_outage_address_list_stays_with_its_notice() -> None:
    fragments = split_into_fragments(WATER_NOTICE)
    notice = next(f for f in fragments if "Самотёк" in f.text_content)
    assert notice.is_candidate
    assert "от проспекта Ленина до проспекта Пролетарский" in notice.text_content
    assert "от улицы Коммунаров до улицы Горького" in notice.text_content
    assert "3766" not in notice.text_content


def test_pinned_tag_without_an_open_list_is_still_dropped() -> None:
    fragments = split_into_fragments("Продаётся уютный дом у моря\n\n📍 БРД, район жд")
    assert not fragments[-1].is_candidate


def test_pinned_report_after_a_colon_stays_separate() -> None:
    assert len(split_into_fragments("Новости за сегодня:\n\n📍 На Горе нет света")) == 2


@pytest.mark.parametrize(
    ("facts", "sources"),
    [
        (
            [
                "По сообщению жителя Бердянска, электричества нет, водоснабжения нет, батареи холодные.",
                "По сообщению жителя Бердянска, водоснабжения нет.",
                "По сообщению жителя Бердянска, батареи холодные (отопление отсутствует).",
            ],
            ["А у меня все заипись. Света нет, воды нет, батареи холодные.\nВсе под контролем. 😁"],
        ),
        (
            ["По сообщению жителя, с 14 по 16 число ведутся работы, не будет отопления."],
            ["С 14 по 16 число ведутся работы, не будет отопления"],
        ),
        (
            ["По сообщению жителя, в Бердянске есть договор, газ подключён и человек оплачивает."],
            ["По факту 😁договор есть ,газ подключен🥹и человек оплачивать"],
        ),
        (["С 9:30, а до этого 17 дней не было"], ["С 9:30,а до этого 17 дней не было"]),
    ],
)
def test_unlocated_remark_stays_out(
    facts: list[str], sources: list[str], resolver: CityContextResolver
) -> None:
    assert is_unlocated_service_remark(
        facts, sources, resolver=resolver, city_name=resolver.city_name
    )


@pytest.mark.parametrize(
    ("fact", "source"),
    [
        (
            "На улице Пионерская в частном секторе дали свет",
            "Ул Пионерская частный сектор дали свет",
        ),
        (
            "В доме МФЦ больше часа назад выключили свет",
            "Я живу в доме мфц, больше часа назад выключили",
        ),
        (
            "С 14 по 16 число ведутся работы на котельной, не будет отопления",
            "С 14 по 16 на котельной работы",
        ),
        ("В Бердянске нет воды", "В Бердянске нет воды"),
        ("Батареи холодные на Лисках", "батареи холодные на лисках"),
        ("Комендантский час в Бердянске сегодня начинается с 22:00.", "Сегодняшнего дня с 22:00"),
        ("По сообщению жителя, дали свет", "дали свет"),
    ],
)
def test_useful_report_survives(fact: str, source: str, resolver: CityContextResolver) -> None:
    assert not is_unlocated_service_remark(
        [fact], [source], resolver=resolver, city_name=resolver.city_name
    )


def test_phone_list_post_is_not_news() -> None:
    fact = "В сообществе Бердянск опубликованы телефоны пожарной, полиции и скорой помощи."
    assert is_phone_list_notice([fact], [PHONE_LIST, PHONE_LIST])


def test_news_with_a_phone_survives() -> None:
    assert not is_phone_list_notice(
        ["Водоканал открыл телефон для заявок об авариях."],
        [
            "Водоканал открыл новый номер для заявок об авариях в частном секторе: +79900000001, +79900000002. Звонить можно круглосуточно, бригады выезжают в день обращения."
        ],
    )
    assert not is_phone_list_notice(
        ["График СФР: Пн-Чт с 8:00 до 17:00, Пт с 8:00 до 15:45"],
        ["Пн-Чт: с 8:00 до 17:00, Пт: с 8:00 до 15:45. Адрес: ул. Консульская, д.23"],
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Житель многофункционального центра сообщает, что в его доме выключили свет",
            "Житель дома, где расположен МФЦ, сообщает, что в его доме выключили свет",
        ),
        ("По словам жителя МФЦ, света нет", "По словам жителя дома, где расположен МФЦ, света нет"),
        ("Посетитель МФЦ сообщает", "Посетитель МФЦ сообщает"),
    ],
)
def test_speaker_lives_in_the_building_not_in_the_office(text: str, expected: str) -> None:
    assert normalize_edition_place_government(text, "berdyansk") == expected


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (
            [
                "Житель спрашивает, кто будет лечить людей, и выражает обеспокоенность "
                "возможным закрытием больницы и отключением электричества."
            ],
            True,
        ),
        (["Житель спрашивает, где в Бердянске бахнуло."], True),
        (
            ["Жительница спрашивает, включили ли свет, и сообщает, что света так и не дали."],
            False,
        ),
        (["Житель спрашивает, есть ли свет в центре; другой житель отвечает, что нет."], False),
        (["Житель сообщает, что на Кирова нет отопления, и спрашивает, не порыв ли это."], False),
        (["Житель спрашивает, когда дадут свет.", "На Морозова свет дали."], False),
        ([], False),
    ],
)
def test_only_unanswered_questions_stay_out(facts: list[str], expected: bool) -> None:
    assert is_question_only_report(facts) is expected
