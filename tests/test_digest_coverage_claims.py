"""Material-fact coverage requires a rendered claim, except for a real template draft."""

# ruff: noqa: S101
from __future__ import annotations

from types import SimpleNamespace

from src.publication.digest_coverage import build_digest_coverage_trace
from src.publication.digest_presentation import RequiredDigestFact

_FACT = RequiredDigestFact(
    fact_id="fact:water",
    rubric_id="infrastructure",
    subject_key="water_supply",
    subject_label="Водоснабжение",
    story_ids=("story:1",),
    support_ids=("sup:water",),
    text="На Димитрова вода есть целый день.",
)


def _item(*, claims=(), cited=(), body="Вода: есть целый день."):
    return SimpleNamespace(
        headline="Вода",
        body=body,
        claims=tuple(claims),
        covered_story_ids=("story:1",),
        cited_support_ids=tuple(cited),
    )


def _story_presentation():
    return SimpleNamespace(story_id="story:1", mode="DETAIL_ONLY")


def _group_plan(required_facts):
    group = SimpleNamespace(
        group_id="group:water",
        covered_story_ids=("story:1",),
        cited_support_ids=(),
        reader_text="",
        required_facts=tuple(required_facts),
    )
    return SimpleNamespace(
        required_facts=(),
        city_situation=SimpleNamespace(groups=(group,)),
        story_presentations=(_story_presentation(),),
        story_ids=("story:1",),
        composition=None,
    )


def _draft(blocks, situation_items=()):
    return SimpleNamespace(
        blocks=(SimpleNamespace(block_id="block:1", items=tuple(blocks)),) if blocks else (),
        situation_items=tuple(situation_items),
    )


def test_group_fact_is_not_covered_by_unrelated_detail_text() -> None:
    """A narrative draft without situation items must cite the fact to cover it."""
    plan = _group_plan([_FACT])
    draft = _draft([_item(cited=("sup:other",))])

    trace = build_digest_coverage_trace(plan, draft, allow_incomplete_coverage=True)

    assert [fact.covered for fact in trace.facts] == [False]


def test_plan_fact_is_not_covered_by_unrelated_detail_text() -> None:
    plan = SimpleNamespace(
        required_facts=(_FACT,),
        city_situation=None,
        story_presentations=(_story_presentation(),),
        story_ids=("story:1",),
        composition=None,
    )
    draft = _draft([_item(cited=("sup:other",))])

    trace = build_digest_coverage_trace(plan, draft, allow_incomplete_coverage=True)

    assert [fact.covered for fact in trace.facts] == [False]


def test_fact_covered_by_its_own_rendered_claim_and_story_is_covered() -> None:
    """Narrative situation items (group path) cover the fact through their own claim."""
    plan = _group_plan([_FACT])
    plan.story_presentations = (SimpleNamespace(story_id="story:1", mode="DASHBOARD_ONLY"),)
    claim = SimpleNamespace(
        text="На Димитрова вода есть целый день.",
        covered_fact_ids=("fact:water",),
        cited_support_ids=("sup:water",),
        covered_story_ids=("story:1",),
    )
    situation_item = SimpleNamespace(
        group_id="group:water",
        label="Вода",
        body="На Димитрова вода есть целый день.",
        claims=(claim,),
        cited_support_ids=("sup:water",),
        covered_story_ids=("story:1",),
    )
    draft = _draft([], situation_items=[situation_item])

    trace = build_digest_coverage_trace(plan, draft)

    assert [fact.covered for fact in trace.facts] == [True]
    assert trace.story_coverage == 1.0


def test_template_draft_without_blocks_keeps_fact_coverage() -> None:
    """The deterministic template mode renders plan groups directly; that stays covered."""
    plan = _group_plan([_FACT])
    draft = _draft([])

    trace = build_digest_coverage_trace(plan, draft, allow_incomplete_coverage=True)

    assert [fact.covered for fact in trace.facts] == [True]


def test_empty_required_facts_keep_vacuous_full_coverage() -> None:
    plan = SimpleNamespace(
        required_facts=(),
        city_situation=None,
        story_presentations=(),
        story_ids=(),
        composition=None,
    )

    trace = build_digest_coverage_trace(plan, _draft([]))

    assert trace.material_fact_coverage == 1.0
