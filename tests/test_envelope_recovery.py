# ruff: noqa: S101
"""A degenerate Gate answer is re-asked and never judges, drops or exhausts a Story."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest

from src.ai_providers import (
    ProviderCascadeError,
    TokenBudgetExhaustedError,
)
from src.config_loader import load_config
from src.domain.event_clusters import StoryClusterState
from src.processing import event_triage
from src.processing.event_triage import StoryTriageService

NOW = dt.datetime(2026, 10, 6, tzinfo=dt.timezone.utc)
SOURCE = "В Бердянске на Павлова свет есть."


class Cursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = iter(rows)

    async def fetchone(self) -> tuple[Any, ...] | None:
        return next(self.rows, None)

    def __aiter__(self) -> Cursor:
        return self

    async def __anext__(self) -> tuple[Any, ...]:
        row = next(self.rows, None)
        if row is None:
            raise StopAsyncIteration
        return row


class GateConnection:
    """In-memory SQL boundary that records what the Gate writes."""

    def __init__(self) -> None:
        self.decisions: list[tuple[Any, ...]] = []
        self.runs: list[tuple[Any, ...]] = []

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Cursor:
        query = " ".join(sql.split())
        if "FROM story_fragments sf" in query:
            return Cursor([(10, 100, SOURCE, 1, "Бердянск", "community", NOW, None)])
        if "JOIN source_fragments sib" in query:
            return Cursor([])
        if query.startswith("SELECT slug FROM editions"):
            return Cursor([("berdyansk",)])
        if query.startswith("INSERT INTO story_event_triage_runs"):
            self.runs.append(params)
            return Cursor([(len(self.runs),)])
        if query.startswith("INSERT INTO story_event_triage_decisions"):
            self.decisions.append(params)
            return Cursor([])
        if query.startswith("INSERT INTO story_edition_scope_decisions"):
            return Cursor([])
        raise AssertionError(f"Unexpected SQL boundary: {query}")


def good_answer(evidence_text: str = "На Павлова свет есть.") -> str:
    return json.dumps(
        {
            "results": [
                {
                    "story_id": 10,
                    "scope": "LOCAL",
                    "scope_confidence": 1.0,
                    "scope_reason": "Primary source names Berdyansk",
                    "scope_basis_fragment_ids": [100],
                    "retention": "KEEP",
                    "enrichment": "BRIEF",
                    "confidence": 1.0,
                    "reason": "Local report",
                    "exclusion_reason": None,
                    "brief_payload": {
                        "publishability": "brief",
                        "evidence_items": [
                            {
                                "text": evidence_text,
                                "kind": "community_report",
                                "publication_use": "PUBLISH",
                                "source_fragment_ids": [100],
                            }
                        ],
                    },
                }
            ]
        }
    )


class ScriptedProvider:
    """Each scripted step is (answer_text, routed_model[, finish_reason]) or an exception."""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls = 0
        self.last_metadata: dict[str, Any] = {}

    async def chat_completion(self, **kwargs: Any) -> str:
        self.calls += 1
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            self.last_metadata = {}
            raise step
        text, routed, *rest = step
        finish_reason = rest[0] if rest else "stop"
        self.last_metadata = {"routed_model": routed, "finish_reason": finish_reason}
        return text


def failure(exc: BaseException, routed: str | None) -> BaseException:
    exc.routed_model = routed  # type: ignore[attr-defined]
    exc.completion_tokens = 12000  # type: ignore[attr-defined]
    exc.finish_reason = "length"  # type: ignore[attr-defined]
    return exc


@pytest.fixture
def alerts(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    sent: list[dict[str, str]] = []

    def record(text: str, *, dedupe_key: str, **_: Any) -> bool:
        sent.append({"text": text, "dedupe_key": dedupe_key})
        return True

    monkeypatch.setattr(event_triage, "notify_admins", record)
    return sent


async def run_gate(
    monkeypatch: pytest.MonkeyPatch,
    script: list[Any],
    *,
    envelope_retries: int = 2,
    remaining_seconds: Any = None,
) -> tuple[Any, GateConnection, ScriptedProvider]:
    provider = ScriptedProvider(script)
    service = StoryTriageService(
        provider,
        envelope_retries=envelope_retries,
        envelope_retry_min_seconds=45.0,
    )

    async def no_hints(*args: Any, **kwargs: Any) -> list[Any]:
        return []

    monkeypatch.setattr(service, "_load_recent_subject_hints", no_hints)
    conn = GateConnection()
    story = StoryClusterState(10, [], "test", 0, 1, 1, NOW, NOW, 1, None, None, True, NOW)
    result = await service.triage_stories_batch(
        conn,
        [story],
        edition_id=1,
        scope_config=load_config("config.yaml").settings.edition_scopes["berdyansk"],
        scope_hash="test",
        source_cutoff_at=NOW,
        remaining_seconds=remaining_seconds,
    )
    return result, conn, provider


@pytest.mark.asyncio
async def test_empty_answer_is_reasked_and_the_story_is_judged(monkeypatch, alerts):
    result, conn, provider = await run_gate(
        monkeypatch, [("", "model/bad"), (good_answer(), "model/good")]
    )
    assert provider.calls == 2
    assert result.batch_error_kind is None
    assert result.deferred_story_ids == ()
    assert result.invalid_story_ids == ()
    assert result.envelope_retries == 1
    assert result.results[0].retention == "KEEP"
    assert len(conn.decisions) == 1
    assert alerts == []


@pytest.mark.asyncio
async def test_unreadable_answer_counts_as_a_degenerate_envelope(monkeypatch, alerts):
    result, _, provider = await run_gate(
        monkeypatch, [("not json", "model/bad"), (good_answer(), "model/good")]
    )
    assert provider.calls == 2
    assert result.results[0].retention == "KEEP"


@pytest.mark.asyncio
async def test_all_degenerate_answers_defer_without_judging_or_exhausting(monkeypatch, alerts):
    result, conn, provider = await run_gate(
        monkeypatch, [("", "model/bad")] * 3, envelope_retries=2
    )
    assert provider.calls == 3
    assert result.batch_error_kind == "degenerate_envelope"
    assert result.deferred_story_ids == (10,)
    assert result.invalid_story_ids == ()  # no singleton re-send for a degenerate envelope
    assert result.results == ()
    assert result.envelope_retries == 2
    assert result.degenerate_routed_model == "model/bad"
    assert conn.decisions == []
    # One failed run row per real call, each carrying the router's model.
    assert len(conn.runs) == 3
    assert [row[-1] for row in conn.runs] == ["model/bad"] * 3
    assert alerts == [
        {
            "text": alerts[0]["text"],
            "dedupe_key": "degenerate-envelope:model/bad",
        }
    ]


@pytest.mark.asyncio
async def test_token_cap_cut_off_is_not_reasked_and_the_batch_is_split(monkeypatch, alerts):
    cut = failure(TokenBudgetExhaustedError("cut off at finish_reason=length"), "model/bad")
    result, _, provider = await run_gate(monkeypatch, [cut], envelope_retries=2)
    assert provider.calls == 1  # the same prompt would cut off again
    assert result.batch_error_kind == "degenerate_envelope"
    assert result.deferred_story_ids == (10,)
    assert result.invalid_story_ids == (10,)  # recoverable: re-sent alone by the authority
    assert result.invalid_reasons == {10: "truncated_envelope"}
    assert alerts == []


@pytest.mark.asyncio
async def test_text_cut_off_at_the_cap_is_not_reasked(monkeypatch, alerts):
    cut_text = '{"results": [{"story_id": 10, "scope": "LOC'
    result, _, provider = await run_gate(
        monkeypatch, [(cut_text, "model/bad", "length"), (good_answer(), "model/good")]
    )
    assert provider.calls == 1
    assert result.batch_error_kind == "degenerate_envelope"
    assert result.invalid_story_ids == (10,)
    assert alerts == []


@pytest.mark.asyncio
async def test_empty_content_failure_from_the_cascade_is_degenerate(monkeypatch, alerts):
    cascade = ProviderCascadeError(
        "All AI provider slots failed",
        failure_kinds=["empty_completion"],
        failure_labels=["slot-a"],
    )
    result, _, provider = await run_gate(monkeypatch, [cascade] * 3, envelope_retries=2)
    assert provider.calls == 3
    assert result.batch_error_kind == "degenerate_envelope"


@pytest.mark.asyncio
async def test_zero_budget_makes_one_call_and_still_defers(monkeypatch, alerts):
    result, _, provider = await run_gate(
        monkeypatch, [("", "model/bad"), (good_answer(), "model/good")], envelope_retries=0
    )
    assert provider.calls == 1
    assert result.batch_error_kind == "degenerate_envelope"


@pytest.mark.asyncio
async def test_short_stage_deadline_stops_the_reask(monkeypatch, alerts):
    result, _, provider = await run_gate(
        monkeypatch,
        [("", "model/bad"), (good_answer(), "model/good")],
        envelope_retries=2,
        remaining_seconds=lambda: 10.0,
    )
    assert provider.calls == 1
    assert result.batch_error_kind == "degenerate_envelope"


@pytest.mark.asyncio
async def test_quota_failure_is_not_reasked(monkeypatch, alerts):
    result, _, provider = await run_gate(
        monkeypatch,
        [RuntimeError("error code: 402 - Payment Required"), (good_answer(), "model/good")],
    )
    assert provider.calls == 1
    assert result.batch_error_kind == "quota"
    assert result.deferred_story_ids == (10,)


@pytest.mark.asyncio
async def test_valid_answer_with_rejected_evidence_is_not_reasked(monkeypatch, alerts):
    # A judged answer is an answer, even when the stage rejects its Stories.
    result, _, provider = await run_gate(
        monkeypatch,
        [(good_answer("На Павлова нет воды."), "model/good"), (good_answer(), "model/good")],
    )
    assert provider.calls == 1
    assert result.envelope_retries == 0
    assert result.invalid_story_ids == (10,)
    assert result.batch_error_kind == "invalid_response"


@pytest.mark.asyncio
async def test_excluded_model_picks_defer_without_an_alert(monkeypatch, alerts):
    # The router picked the excluded model and the stage ran out of time: the Story waits.
    excluded = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
    result, conn, _ = await run_gate(
        monkeypatch, [(good_answer(), excluded)], remaining_seconds=lambda: 10.0
    )
    assert result.batch_error_kind == "degenerate_envelope"
    assert result.deferred_story_ids == (10,)
    assert conn.decisions == []
    assert alerts == []
