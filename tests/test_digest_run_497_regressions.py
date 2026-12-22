"""Reader complaints about the digest of 22 December 2026, on its real source texts."""

# ruff: noqa: S101, RUF001
import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from src.city_context import CityContextResolver
from src.domain.edition_terminology import standardize_edition_terminology
from src.domain.resident_clock import load_resident_clock, to_resident_time
from src.editorial_models import EditorialAnalysis, StoryCard, StoryElement
from src.processing.conversation import ConversationTimeline, TimelineLine
from src.processing.event_analysis import EventAnalysisPayload
from src.processing.event_triage import format_gate_fragment_excerpt
from src.publication.digest_message_time import annotate_message_times, sent_clock
from src.publication.digest_narrative import DigestNarrativeDraft
from src.publication.digest_presentation import (
    _resolved_geographic_scopes,
    build_digest_presentation_plan,
)
from src.publication.digest_quality_diagnostics import (
    DigestProseQualityAudit,
    audit_digest_prose_quality,
)
from src.publication.digest_status_chatter import (
    is_private_housing_search,
    is_unlocated_intact_home,
)
from src.publication.evidence import PublicationEvidence
from src.publication.story_quality import validate_story_publication_eligibility

SNAPSHOT = dt.datetime(2026, 12, 22, 7, 0, tzinfo=dt.UTC)
SHOTS = "По сообщению жителя, в Бердянске слышны выстрелы."


@pytest.fixture(scope="module")
def resolver() -> CityContextResolver:
    return CityContextResolver.from_yaml(Path("data/city_profiles/berdyansk.yaml"))


def _evidence(
    text: str,
    source: str,
    *,
    sent_at: dt.datetime | None = None,
    story_id: int = 1,
    index: int = 0,
    kind: str = "community_report",
) -> PublicationEvidence:
    return PublicationEvidence(
        evidence_id=f"story:{story_id}:evidence:{index}:frag:{index + 1}",
        story_id=story_id,
        text=text,
        source_text=source,
        kind=kind,
        publication_use="PUBLISH",
        fragment_id=index + 1,
        source_ref=f"telegram:source:1:item:{index + 1}:rev:1:frag:{index + 1}",
        source_id=1,
        source_item_id=index + 1,
        source_role="community",
        observed_at=sent_at,
        sent_at=sent_at,
    )


def _analysis(*items: PublicationEvidence) -> EditorialAnalysis:
    card = StoryCard(
        id="story:1",
        topic="Сообщение жителя",
        importance="medium",
        summary=items[0].text,
        community_observations=[
            StoryElement(text=item.text, source_refs=[item.source_ref]) for item in items
        ],
    )
    return EditorialAnalysis(cards=[card], evidence={item.evidence_id: item for item in items})


def _texts(analysis: EditorialAnalysis) -> list[str]:
    return [item.text for item in analysis.evidence.values()]


@pytest.mark.parametrize(
    "text",
    [
        "На Маяковского 1 все дома пострадали",
        "Житель сообщает о стрельбе, жужжании и летающих объектах в нагорной части города (Гора).",
        "По сообщению жителя, в Колонии сильно бахнуло; это не прилёт, возможно, причина в газе.",
        "По сообщению жителя, беспилотники летят над домами, дом дрожит.",
    ],
)
def test_harm_and_gunfire_reports_reach_the_digest(text: str) -> None:
    payload = EventAnalysisPayload.from_dict(
        {
            "headline": "Сообщение жителя",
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
    assert validate_story_publication_eligibility(payload) == (True, None)


def test_timeline_and_fragments_share_the_residents_clock() -> None:
    sent = dt.datetime(2026, 12, 22, 2, 26, tzinfo=dt.UTC)
    timeline = ConversationTimeline(
        lines=(TimelineLine("C1", 1, "Город", None, sent, "Никто не стреляет", (30,)),)
    )
    assert "C1 05:26 Никто не стреляет" in timeline.render([30], edition_slug="berdyansk")


def test_send_time_uses_the_residents_clock() -> None:
    sent = dt.datetime(2026, 12, 22, 1, 5, 38, tzinfo=dt.UTC)
    result = annotate_message_times(
        _analysis(_evidence(SHOTS, "Чуть чуть постреляли", sent_at=sent)),
        edition_slug="berdyansk",
        snapshot_at=SNAPSHOT,
    )
    expected = "По сообщению жителя, в Бердянске слышны выстрелы; сообщение отправлено около 04:05."
    assert _texts(result) == [expected]
    assert result.cards[0].community_observations[0].text == expected
    assert sent_clock(expected) == "04:05"


def test_send_time_names_the_day_when_it_is_not_today() -> None:
    sent = dt.datetime(2026, 12, 21, 16, 30, tzinfo=dt.UTC)
    result = annotate_message_times(
        _analysis(_evidence(SHOTS, "Стреляют", sent_at=sent)),
        edition_slug="berdyansk",
        snapshot_at=SNAPSHOT,
    )
    assert _texts(result)[0].endswith("сообщение отправлено 21 декабря около 19:30.")


def test_one_send_time_per_story() -> None:
    first = dt.datetime(2026, 12, 22, 1, 23, tzinfo=dt.UTC)
    result = annotate_message_times(
        _analysis(
            _evidence("Житель увидел взрыв.", "взрыв увидел", sent_at=first),
            _evidence(
                "С Дормаша немного стреляли.",
                "С дормаша чуть чуть стреляли",
                sent_at=first + dt.timedelta(minutes=1),
                index=1,
            ),
        ),
        edition_slug="berdyansk",
        snapshot_at=SNAPSHOT,
    )
    assert [sent_clock(text) for text in _texts(result)] == ["04:23", ""]


@pytest.mark.parametrize(
    ("text", "source", "kind"),
    [
        ("На Горе нет света.", "На Горе нет света", "community_report"),
        ("В 22:20 был взрыв.", "В 22-20 взрыв", "community_report"),
        ("Вчера были слышны взрывы.", "вчера бахало", "community_report"),
        ("Житель слышал хлопки всю ночь.", "бух бух всю ночь", "community_report"),
        (
            "По сообщению жителя, в марте при прилёте вынесло все окна в городском морге.",
            "в марте прилёт вынес окна в морге",
            "community_report",
        ),
        (
            "В городе уже три дня слышны прилёты.",
            "уже три дня прилёты слышим",
            "community_report",
        ),
        ("На улице никто не стреляет.", "Никто не стреляет", "community_report"),
        ("Появилась новая информация о дронах.", "новая инфа о дронах", "community_report"),
        ("Житель слышал взрыв.", "Взрыв. " + "Длинный рассказ о дне. " * 10, "community_report"),
        ("При обстреле никто не пострадал, взрывы стихли.", "Официально", "official_statement"),
    ],
)
def test_other_reports_get_no_send_time(text: str, source: str, kind: str) -> None:
    analysis = _analysis(
        _evidence(text, source, sent_at=SNAPSHOT - dt.timedelta(hours=2), kind=kind)
    )
    result = annotate_message_times(analysis, edition_slug="berdyansk", snapshot_at=SNAPSHOT)
    assert _texts(result) == [text]


def test_missing_send_time_is_an_editor_finding_and_never_a_blocker() -> None:
    fact = SimpleNamespace(
        fact_id="f1", text=f"{SHOTS.rstrip('.')}; сообщение отправлено около 04:05."
    )

    def audit(body: str) -> DigestProseQualityAudit:
        item = SimpleNamespace(
            item_id="i1",
            headline="",
            body=body,
            covered_story_ids=("1",),
            cited_support_ids=(),
            covered_fact_ids=("f1",),
        )
        draft = cast(
            DigestNarrativeDraft,
            SimpleNamespace(blocks=(SimpleNamespace(block_id="b", items=(item,)),)),
        )
        return audit_digest_prose_quality(
            draft, {}, SimpleNamespace(required_facts=(fact,)), edition_slug="berdyansk"
        )

    missing = audit("В Бердянске слышны выстрелы.")
    assert "MESSAGE_TIME_MISSING" in {warning.code for warning in missing.warnings}
    assert missing.is_publishable
    present = audit("Около 4:05 жители сообщили о выстрелах.")
    assert "MESSAGE_TIME_MISSING" not in {warning.code for warning in present.warnings}


def test_edition_without_a_resident_clock_is_unchanged() -> None:
    analysis = _analysis(_evidence(SHOTS, "Стреляют", sent_at=SNAPSHOT))
    assert annotate_message_times(analysis, edition_slug="", snapshot_at=SNAPSHOT) is analysis
    assert load_resident_clock("no-such-city") is None
    assert to_resident_time(SNAPSHOT, "no-such-city") == SNAPSHOT


def test_gate_reads_message_time_on_the_residents_clock() -> None:
    fragment = {
        "fragment_id": 1,
        "observed_at": dt.datetime(2026, 12, 22, 2, 26, tzinfo=dt.UTC),
        "source_role": "community",
        "source_name": "chat",
        "text": "Никто не стреляет",
    }
    line = format_gate_fragment_excerpt(fragment, edition_slug="berdyansk")
    assert "time=2026-12-22T05:26:00+03:00" in line


@pytest.mark.parametrize(
    ("facts", "sources", "private"),
    [
        (
            ["Сниму дом с газовым отоплением на акз/ртс, азовском. Не военные, семья."],
            ["Сниму дом с газовым отоплением на акз/ртс, азовском. Не военные, семья."],
            True,
        ),
        (["Семья ищет жильё с газовым отоплением."], [], True),
        (["Семья ищет жильё после пожара на улице Баха."], [], False),
        (["Житель сообщил, что купил квартиру на Лисках."], [], False),
        (["Семья ищет жильё.", "На АКЗ нет света."], [], False),
        (["Щенки ищут дом."], [], False),
    ],
)
def test_private_housing_search(facts: list[str], sources: list[str], private: bool) -> None:
    assert is_private_housing_search(facts, sources) is private


@pytest.mark.parametrize(
    ("fact", "source", "dropped"),
    [
        (
            "По сообщению жителя, его дом возле завода цел.",
            "Именно дома возле завода. Там целые это просто мой дом",
            True,
        ),
        ("По сообщению жителя, его дом возле Дормаша цел.", "Мой дом у дормаша цел", False),
        ("По сообщению жителя, его дом на Маяковского цел.", "На Маяковского мой дом цел", False),
        ("На улице Баха все дома целы.", "На Баха все дома целы", False),
    ],
)
def test_intact_home_needs_a_known_place(
    resolver: CityContextResolver, fact: str, source: str, dropped: bool
) -> None:
    assert is_unlocated_intact_home([fact], [source], resolver=resolver) is dropped


@pytest.mark.parametrize(
    ("text", "kept"),
    [("По сообщению жителя, его дом возле завода цел.", 0), ("Семья ищет дом.", 0), (SHOTS, 1)],
)
def test_presentation_plan_applies_the_rules(text: str, kept: int) -> None:
    analysis = _analysis(_evidence(text, text))
    plan = build_digest_presentation_plan(
        cards=analysis.cards,
        evidence=analysis.evidence,
        include_all_candidates=True,
        edition_slug="berdyansk",
    )
    assert len(plan.story_ids) == kept


def test_dormash_is_in_koloniia(resolver: CityContextResolver) -> None:
    koloniia = set(_resolved_geographic_scopes("Колония", resolver))
    for text in ("С дормаша чуть чуть стреляли", "возле завода «Дормаш»", "на Дормаше"):
        assert set(_resolved_geographic_scopes(text, resolver)) == koloniia
    assert not _resolved_geographic_scopes("Кто с южгидормаша?", resolver)


def test_dormash_is_capitalized_in_reader_text() -> None:
    text = standardize_edition_terminology("С дормаша немного стреляли.", "berdyansk")
    assert text == "С Дормаша немного стреляли."
