# ruff: noqa: S101
"""Unresolved-area facts of one service and state share a unit, capped at three facts."""

from __future__ import annotations

import dataclasses
import datetime as dt
from types import SimpleNamespace

from src.editorial_models import StoryCard
from src.publication.digest_composition import (
    DigestFactRecord,
    _is_missing_person_alert,
    _is_personal_help_request,
    _priority,
    build_digest_composition,
)
from src.publication.digest_presentation import DigestPresentationPlan, RequiredDigestFact
from src.publication.evidence import PublicationEvidence


def _fact(text: str, service: str) -> DigestFactRecord:
    return DigestFactRecord(
        fact_id="fact:test",
        story_ids=("story:test",),
        support_ids=("support:test",),
        rubric_id="health" if not service else "infrastructure",
        canonical_subject=service or "request",
        canonical_service=service,
        canonical_area="unknown:fact:test",
        canonical_place=(),
        original_location="",
        effective_time=None,
        observed_time=None,
        service_state="",
        epistemic_kind="community_report",
        source_publication_time=None,
        text=text,
    )


def _story(index: int) -> StoryCard:
    source_ref = f"telegram:source:1:item:{900000 + index}:rev:1:frag:{800000 + index}"
    return StoryCard(
        id=f"story:{index}",
        topic="power update",
        importance="high",
        summary="Power is off in an unnamed street.",
        representative_source_refs=[source_ref],
        rubric_id="infrastructure",
    )


def _fixture(count: int, state: str = "UNAVAILABLE"):
    cards = tuple(_story(i) for i in range(count))
    evidence: dict[str, PublicationEvidence] = {}
    facts = []
    for i, card in enumerate(cards):
        source_ref = card.representative_source_refs[0]
        evidence_id = f"{card.id}:evidence:0:frag:{800000 + i}"
        text = f"На улице {i}-й без света уже {i + 2} дня."
        evidence[evidence_id] = PublicationEvidence(
            evidence_id=evidence_id,
            story_id=i,
            text=text,
            source_text=text,
            kind="service_access",
            publication_use="PUBLISH",
            fragment_id=800000 + i,
            source_ref=source_ref,
            source_id=1,
            source_item_id=900000 + i,
            source_role="community",
            observed_at=dt.datetime(2026, 12, 5, 9, tzinfo=dt.timezone.utc),
        )
        facts.append(
            RequiredDigestFact(
                fact_id=f"power-street-{i}",
                rubric_id="infrastructure",
                subject_key="electricity",
                subject_label="Электроснабжение",
                story_ids=(card.id,),
                support_ids=(source_ref,),
                text=text,
                original_location=f"улица {i}",
                service_state=state,
            )
        )
    plan = DigestPresentationPlan(
        story_ids=tuple(card.id for card in cards), required_facts=tuple(facts)
    )
    return plan, cards, evidence


def _build(plan, cards, evidence):
    return build_digest_composition(
        plan,
        cards,
        evidence,
        edition_slug="berdyansk",
        snapshot_at=None,
        max_chars=4096,
        reserved_chars=0,
        include_statistics=False,
    )


def test_unresolved_facts_of_one_service_and_state_are_grouped_in_chunks_of_three() -> None:
    plan, cards, evidence = _fixture(4)

    result = _build(plan, cards, evidence)

    sizes = sorted(len(unit.fact_ids) for unit in result.units)
    assert sizes == [1, 3]
    covered = {fid for unit in result.units for fid in unit.fact_ids}
    assert covered == {fact.fact_id for fact in plan.required_facts}


def test_facts_without_a_service_state_stay_separate() -> None:
    plan, cards, evidence = _fixture(4, state="")

    result = _build(plan, cards, evidence)

    assert all(len(unit.fact_ids) == 1 for unit in result.units)


def _alert(text: str) -> bool:
    return _is_missing_person_alert(SimpleNamespace(text=text, canonical_service=""))


def test_missing_person_search_is_safety_information() -> None:
    assert _alert("В районе проспекта пропал человек с деменцией.")
    assert _alert("Разыскивается пропавший мужчина 70 лет.")
    # "пенсионер" is a person here, not the pension service.
    assert _alert("Пропал пенсионер, ушёл из дома утром.")
    # A lost connection or lost light is a service report, not a search.
    assert not _alert("У провайдера пропала связь.")
    assert not _alert("Пропал свет на улице.")
    assert not _alert("У пожилой соседки пропал свет.")
    assert not _alert("Пропал газ, 200 человек без отопления.")


def test_a_story_is_never_split_between_unresolved_units() -> None:
    plan, cards, evidence = _fixture(3)
    # The second Story reports two streets; with the third it would exceed three facts.
    extra = dataclasses.replace(
        plan.required_facts[1], fact_id="power-street-1b", text="На улице 1-й Б без света."
    )
    # Listed last, so a plain three-fact slice would put it in a unit apart from its Story.
    plan = dataclasses.replace(plan, required_facts=(*plan.required_facts, extra))

    result = _build(plan, cards, evidence)

    for story_id in plan.story_ids:
        owners = [unit for unit in result.units if story_id in unit.story_ids]
        assert len(owners) == 1, story_id


def test_personal_help_request_ranks_below_its_unchanged_score_without_a_service() -> None:
    card = SimpleNamespace(importance="high", rubric_id="health", story_kind="", topic="")
    fact = _fact("Житель просит срочно помочь открыть входную дверь, внутри больной человек.", "")
    assert _is_personal_help_request(fact.text)
    assert _priority(card, fact) <= 47


def test_personal_help_request_is_not_capped_when_it_names_a_service() -> None:
    card = SimpleNamespace(importance="high", rubric_id="infrastructure", story_kind="", topic="")
    fact = _fact("Житель просит помочь: в доме нет света уже две недели.", "power")
    assert _priority(card, fact) > 47
