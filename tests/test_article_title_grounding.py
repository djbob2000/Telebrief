# ruff: noqa: S101
"""Automatic title evidence prefers the reporting window over older matches."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest

from src.article_generator import _ground_draft_in_coverage_plan
from src.publication.article_context import (
    ArticleEditorialContext,
    ArticleSupport,
    PublicationWindow,
)
from src.publication.article_models import ArticleClaimAtom, StructuredArticleDraft
from src.publication.article_validator import validate_article_draft

SNAPSHOT = dt.datetime(2026, 12, 20, 17, 0, tzinfo=dt.timezone.utc)
TITLE = "Бердянск: в Колонии отключили отопление"


def _support(support_id: str, text: str, role: str) -> ArticleSupport:
    return ArticleSupport(
        support_id=support_id,
        text=text,
        source_text=text,
        support_kind="evidence",
        publication_use="PUBLISH",
        source_refs=(),
        fragment_ids=(1,),
        source_item_ids=(1,),
        observed_at=None,
        temporal_role=role,  # type: ignore[arg-type]
        evidence_kind="community_report",
        story_id=f"story:{support_id}",
    )


CURRENT = _support("new", "В Колонии отключили отопление.", "CURRENT_WINDOW")
OLD = _support("old", "В Колонии отключили отопление 15 раз.", "HISTORICAL_CONTEXT")


def _ground(title: str, *supports: ArticleSupport) -> tuple[list[str], set[str]]:
    context = ArticleEditorialContext(
        headline_candidates=(),
        support_index=supports,
        support_by_id={s.support_id: s for s in supports},
        recurring_topics=(),
        publication_window=PublicationWindow(
            snapshot_at=SNAPSHOT, lookback_start=SNAPSHOT - dt.timedelta(days=7)
        ),
        edition_timezone="UTC",
    )
    parsed = _ground_draft_in_coverage_plan(
        {"title": title, "lead": "", "sections": []}, SimpleNamespace(stories=()), context
    )
    ids = list(parsed["title_support_ids"])
    draft = StructuredArticleDraft(
        title=title,
        title_support_ids=tuple(ids),
        lead="",
        lead_support_ids=(),
        sections=(),
        title_claims=(ArticleClaimAtom(text=title, cited_support_ids=tuple(ids)),),
    )
    issues = validate_article_draft(draft, context).issues
    return ids, {i.code for i in issues if i.unit_id == "TITLE" and i.blocking}


def test_one_old_match_does_not_make_a_current_title_historical() -> None:
    ids, blockers = _ground(TITLE, OLD, CURRENT)

    assert ids == ["new"]
    assert blockers == set()


def test_title_about_old_material_only_stays_blocked() -> None:
    ids, blockers = _ground(TITLE, OLD)

    assert ids == ["old"]
    assert "HISTORICAL_CONTEXT_UNFRAMED" in blockers


@pytest.mark.parametrize(
    "detail",
    ["на 15 дней", "в 15:30", "и на Слободке", "после взрыва в школе"],
)
def test_detail_known_only_from_old_material_stays_blocked(detail: str) -> None:
    old = _support("old", f"В Колонии отключили отопление {detail}.", "HISTORICAL_CONTEXT")

    ids, blockers = _ground(f"{TITLE} {detail}", old, CURRENT)

    assert ids == ["old", "new"]
    assert "HISTORICAL_CONTEXT_UNFRAMED" in blockers
