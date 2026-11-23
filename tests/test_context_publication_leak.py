# ruff: noqa: S101
"""End-to-end regression: an unconfirmed conditional state must not become citable text.

Path: source fragment → service-state normalization → event editorial adapter
→ StoryCard → digest support index. Everything is deterministic; no LLM call and
no database (the adapter reads through a fake connection).
"""

from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest

from src.domain.event_payload import EventPayload, EvidenceItemPayload
from src.domain.service_state import ServiceStatePayload
from src.processing.operational_semantics import normalize_service_state_evidence
from src.publication.digest_narrative import build_digest_support_text_index
from src.publication.models import PublicationInput
from src.publication.publication_window import build_window_spec

_NOW = dt.datetime(2026, 10, 3, 13, tzinfo=dt.timezone.utc)
_FRAGMENT_ID = 7


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, payload: dict, fragment_text: str):
        self._payload = payload
        self._fragment_text = fragment_text

    async def execute(self, query, params):
        if "FROM story_revisions" in query:
            return _Cursor(
                [
                    (
                        90,
                        self._payload["headline"],
                        self._fragment_text,
                        self._fragment_text,
                        self._payload,
                        _NOW,
                        _NOW,
                    )
                ]
            )
        if "FROM source_fragments" in query:
            return _Cursor(
                [
                    (
                        _FRAGMENT_ID,
                        self._fragment_text,
                        1,
                        "telegram",
                        "Город",
                        "community",
                        "",
                        "city",
                        10,
                        101,
                        "",
                        "Житель",
                        _NOW,
                        None,
                        "",
                    )
                ]
            )
        raise AssertionError(query)


class _Repository:
    def __init__(self, publication_type: str):
        self.publication_type = publication_type

    async def get_run_by_id(self, conn, run_id):
        return SimpleNamespace(publication_type=self.publication_type, snapshot_at=_NOW)

    async def resolve_run_publication_window(self, conn, run):
        return build_window_spec(
            source_cutoff_at=_NOW,
            lookback_hours=24,
            previous_run_id=None,
            previous_source_cutoff_at=None,
        )


def _water_state(location: str = "") -> ServiceStatePayload:
    return ServiceStatePayload(
        subject_key="water_supply",
        subject_label="Водоснабжение",
        dimension="availability",
        state="UNAVAILABLE",
        location=location,
        expected_now=True,
        basis="direct_failure",
    )


def _adapt_story(fragment_text: str, payload: EventPayload):
    """Normalize the payload against its fragment, then run the adapter on it."""
    from src.publication.event_editorial_adapter import EventEditorialAdapter

    normalized, _audit = normalize_service_state_evidence(payload, {_FRAGMENT_ID: fragment_text})
    stored = normalized.to_dict()
    adapter = EventEditorialAdapter(
        uow=None,
        repo=_Repository("digest_grouped"),
    )
    return asyncio.run(
        adapter.adapt_inputs_on(
            _Connection(stored, fragment_text),
            274,
            inputs=[
                PublicationInput(
                    1, 274, 18051, 90, 1, "brief", 1, _NOW, fragment_ids=[_FRAGMENT_ID]
                )
            ],
        )
    )


def _card_texts(card) -> list[str]:
    elements = [
        *card.hard_facts,
        *card.community_observations,
        *card.useful_details,
    ]
    return [element.text for element in elements] + [card.topic, card.summary]


def _index_texts(analysis) -> list[str]:
    index = build_digest_support_text_index(
        evidence=analysis.evidence,
        cards=analysis.cards,
    )
    return list(index.values())


def test_unconfirmed_conditional_state_never_reaches_citable_card_or_index() -> None:
    fragment = "Если воды нет, обратитесь в водоканал."
    payload = EventPayload(
        headline="Водоснабжение",
        digest_summary="Вода по адресу не подаётся",
        evidence_items=(
            EvidenceItemPayload(
                text="Водоснабжение: нет воды",
                kind="service_access",
                publication_use="PUBLISH",
                source_fragment_ids=(_FRAGMENT_ID,),
                service_state=_water_state(),
            ),
        ),
        # LLM-written prose that restates the unconfirmed state.
        community_observations=("Воды нет на Горе.",),
        key_facts=("Вода не подаётся.",),
    )

    analysis = _adapt_story(fragment, payload).analysis

    assert analysis.cards, "the story must still produce a card"
    for card in analysis.cards:
        for text in _card_texts(card):
            assert "нет воды" not in text.lower()
            assert "воды нет" not in text.lower()
            assert "Воды нет на Горе" not in text
    for text in _index_texts(analysis):
        assert "нет воды" not in text.lower()
        assert "воды нет" not in text.lower()


@pytest.mark.parametrize(
    ("fragment", "location", "expected_fragment"),
    [
        # Required controls: short, independent, unconditional reports keep their state.
        ("Нет воды.", "", "Нет воды"),
        ("На Димитрова воды нет с 15:00.", "ул. Димитрова", "На Димитрова воды нет"),
    ],
)
def test_independent_short_reports_still_reach_citable_index(
    fragment: str, location: str, expected_fragment: str
) -> None:
    payload = EventPayload(
        headline="Водоснабжение",
        digest_summary=fragment,
        evidence_items=(
            EvidenceItemPayload(
                text=fragment,
                kind="service_access",
                publication_use="PUBLISH",
                source_fragment_ids=(_FRAGMENT_ID,),
                service_state=_water_state(location),
            ),
        ),
    )

    analysis = _adapt_story(fragment, payload).analysis

    assert analysis.cards
    index_texts = _index_texts(analysis)
    assert any(expected_fragment in text for text in index_texts)


def test_llm_operational_observation_cannot_restore_demoted_state() -> None:
    """A demoted conditional state must not return through payload.operational_observations.

    Production never carries this field into the adapter: revisions are stored with
    EventPayload.to_dict(), which drops operational_observations. The test keeps the
    legacy field on the in-memory payload anyway, so the stored round trip must still
    leave the demoted state out.
    """
    from src.domain.event_payload import OperationalObservationPayload

    fragment = "Если воды нет, обратитесь в водоканал."
    payload = EventPayload(
        headline="Водоснабжение",
        digest_summary="Вода не подаётся",
        evidence_items=(
            EvidenceItemPayload(
                text="Водоснабжение: нет воды",
                kind="service_access",
                publication_use="PUBLISH",
                source_fragment_ids=(_FRAGMENT_ID,),
                service_state=_water_state(),
            ),
        ),
        operational_observations=(
            OperationalObservationPayload(
                subject_key="water_supply",
                subject_label="Водоснабжение",
                dimension="availability",
                location="",
                entity="",
                state="UNAVAILABLE",
                detail="Воды нет.",
                source_fragment_ids=(_FRAGMENT_ID,),
            ),
        ),
    )

    analysis = _adapt_story(fragment, payload).analysis

    for card in analysis.cards:
        for text in _card_texts(card):
            assert "воды нет" not in text.lower()
            assert "нет воды" not in text.lower()
    for text in _index_texts(analysis):
        assert "воды нет" not in text.lower()
        assert "нет воды" not in text.lower()
