"""Service reports that the closed predicate list used to drop, on real texts."""

# ruff: noqa: S101, RUF001
import pytest

from src.processing.event_analysis import EventAnalysisPayload
from src.publication.digest_presentation import (
    _is_usable_fact_line,
    _load_digest_geography_resolver,
)
from src.publication.service_state_report import is_located_service_state
from src.publication.story_quality import validate_story_publication_eligibility


def _eligibility(text: str, headline: str = "Сообщение жителя") -> tuple[bool, str | None]:
    payload = EventAnalysisPayload.from_dict(
        {
            "headline": headline,
            "digest_summary": text,
            "evidence_items": [
                {
                    "kind": "community_report",
                    "text": text,
                    "publication_use": "PUBLISH",
                    "source_fragment_ids": [1],
                }
            ],
        }
    )
    return validate_story_publication_eligibility(payload, edition_slug="berdyansk")


@pytest.mark.parametrize(
    "text",
    [
        "По сообщению жителя, на улице Дюмина дали свет.",
        "По сообщению жителя, на Лисках идут 7-е сутки без света.",
        "По сообщению жителя, на улице Карла Маркса батареи ледяные.",
        "По сообщению жителя, на улице Пионерской газ еле идёт, конфорка даже тухнет.",
        "По сообщению жителя, по городу остановили 6 котельных.",
        "По сообщению жителя, в селе Осипенко насосы обесточены.",
        "На 8 Марта пообещали дать электричество завтра на сутки.",
        "У Слободці практично завжди немає світла, іноді є перепади електроенергії.",
        "Житель напоминает, что сегодня комендантский час действует с 22:00 до 5:00.",
        "У Бердянську сталася пожежа на оптовому овочевому ринку.",
        "По сообщению жителя, в Слободке дом сотрясся.",
    ],
)
def test_useful_reports_are_eligible(text: str) -> None:
    assert _eligibility(text) == (True, None)


def test_a_headline_about_the_situation_does_not_hide_a_located_state() -> None:
    text = "По сообщению жителя, на Димитрова света нет уже 12 дней."
    assert _eligibility(text, "Житель сообщает о ситуации со светом")[0]


@pytest.mark.parametrize(
    "text",
    [
        "По сообщению жителя, тепло зависит от света.",
        "По сообщению жителя, свет погасили.",
        "Житель выражает опасение, чтобы на первой котельной не порвало трубы.",
        "По предположению жителя, возможно, это была попытка запитать весь город.",
        "Житель ищет долгосрочную аренду квартиры в центре; среди условий — свет и вода.",
        "Житель просит подрядчиков дать воды в нагорной части города.",
        "По сообщению жителя, живые ёлки продают возле «Амстора».",
        "В цветочных вроде",
    ],
)
def test_chatter_stays_out(text: str) -> None:
    assert not _eligibility(text)[0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("На Азмоле свет не дали.", True),
        ("В доме 43 света не было.", False),
        ("В Бердянске есть свет.", False),
        ("Свет дали.", False),
        ("Когда будет свет на Азмоле", False),
        ("На Азмоле есть свет?", False),
        ("Свет дали. Магазин находится на Азмоле.", False),
    ],
)
def test_service_state_and_place_share_one_sentence(text: str, expected: bool) -> None:
    resolver = _load_digest_geography_resolver("berdyansk")
    assert is_located_service_state(text, resolver=resolver) is expected


def test_ice_cold_radiators_are_a_fact_and_an_icy_shower_is_not() -> None:
    assert _is_usable_fact_line("На улице Карла Маркса батареи ледяные.")
    assert not _is_usable_fact_line("Опять принимаем ледяной душ, спасибо.")
