# ruff: noqa: S101
"""LLM-written card topic and summary are framing, not citable evidence.

Source → StoryCard → Writer-visible support text, without any LLM call.
"""

from __future__ import annotations

from src.editorial_models import StoryCard, StoryElement
from src.publication.digest_narrative import (
    build_digest_support_text_index,
    plan_digest_narrative_blocks,
)
from src.publication.digest_presentation import (
    _card_allowed_supports,
    card_synthesis_is_citable,
    citable_card_summary,
    citable_card_topic,
)

PLACE_FROM_PARENT = "В Бердянском районе свет есть."
RUBRIC = {"id": "utilities", "title": "Коммунальная обстановка"}


def _answer_card() -> StoryCard:
    """A card whose only own element is «Да есть.»; the place comes from the parent question."""
    return StoryCard(
        id="story:114263",
        topic="Свет в Бердянском районе",
        importance="medium",
        summary=PLACE_FROM_PARENT,
        community_observations=[
            StoryElement(text="Да есть.", source_refs=["fragment:674252"], status="attributed"),
        ],
    )


def test_answer_without_own_place_is_not_completed_by_card_synthesis() -> None:
    card = _answer_card()

    index = build_digest_support_text_index(evidence={}, cards=[card])
    assert index["fragment:674252"] == "Да есть."
    assert "story:114263:summary" not in index
    assert "story:114263:topic" not in index
    assert not any("Бердянск" in text for text in index.values())

    plan = plan_digest_narrative_blocks(cards=[card], evidence={}, rubrics=[RUBRIC])
    notes = [note for block in plan.blocks for note in block.canonical_notes]
    support_ids = [sid for block in plan.blocks for sid in block.support_ids]
    assert notes == ["Да есть."]
    assert "story:114263:summary" not in support_ids
    assert "story:114263:topic" not in support_ids


def test_own_element_with_place_and_state_remains_citable() -> None:
    card = StoryCard(
        id="story:9",
        topic="Свет в Бердянском районе",
        importance="medium",
        summary=PLACE_FROM_PARENT,
        community_observations=[
            StoryElement(
                text="В Бердянском районе свет есть.",
                source_refs=["fragment:9"],
                status="attributed",
            ),
        ],
    )

    index = build_digest_support_text_index(evidence={}, cards=[card])
    assert index["fragment:9"] == "В Бердянском районе свет есть."
    assert index["story:9"] == "В Бердянском районе свет есть."
    assert "story:9:summary" not in index


def test_summary_only_card_synthesis_is_withheld_from_citation() -> None:
    # A card with no structured elements has no own evidence in the card itself.
    # Its synthesized summary and topic are still withheld from citation.
    card = StoryCard(
        id="story:7",
        topic="Вода на Горе",
        importance="medium",
        summary="На Горе нет воды.",
    )

    assert not card_synthesis_is_citable(card)
    assert citable_card_summary(card) == ""
    assert citable_card_topic(card) == ""


def test_card_with_elements_exposes_no_summary_or_topic_support() -> None:
    card = _answer_card()

    assert not card_synthesis_is_citable(card)
    assert citable_card_summary(card) == ""
    assert citable_card_topic(card) == ""
    assert "story:114263:summary" not in _card_allowed_supports(card)
    assert "story:114263:topic" not in _card_allowed_supports(card)
