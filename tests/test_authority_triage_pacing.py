# ruff: noqa: S101
"""Background Gate pacing: an hour between backlog batches, never before new work.

The chain continues after a batch with progress, and new material dispatches its
batch through the same queueing lock, so a backlog drains one batch per
``triage_interval_seconds``. The publication window still runs its own batch without
the pause, so fresh material reaches the digest.
"""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from authority_fakes import (
    Retries,
    Uow,
    build_service,
    config_namespace,
    keep_batch,
    now,
    scope_patch,
    target,
)

import src.jobs.event_authority as jobs


@pytest.fixture(autouse=True)
def _edition_scope():
    with scope_patch():
        yield


@pytest.fixture
def deferred(monkeypatch):
    """Record every background job the code schedules, with its options."""
    calls: list[dict] = []

    class _Defer:
        def __init__(self, options: dict) -> None:
            self.options = options

        async def defer_async(self, **job_args):
            calls.append({**self.options, "args": job_args})

    monkeypatch.setattr(
        jobs.process_background_authority_batch,
        "configure",
        lambda **options: _Defer(options),
    )
    return calls


@pytest.fixture
def logged(monkeypatch):
    """Skip the cycle telemetry query; the log itself is not under test here."""
    monkeypatch.setattr(jobs, "log_authority_complete", lambda **kw: None)

    async def no_backlog(edition_id, *, shard_index, shard_count):
        return None

    monkeypatch.setattr(jobs, "_load_background_backlog", no_backlog)


def _wire_batch(monkeypatch, service, *, batch, remaining, cfg):
    runtime = SimpleNamespace(
        uow=Uow(), config=SimpleNamespace(settings=SimpleNamespace(event_pipeline=cfg))
    )
    monkeypatch.setattr(jobs, "get_runtime", lambda: runtime)
    loads = {"count": 0}

    async def load_targets(edition_id, *, limit, shard_index=0, shard_count=1):
        loads["count"] += 1
        return list(batch)[:limit] if loads["count"] == 1 else list(remaining)[:limit]

    monkeypatch.setattr(jobs, "_load_background_targets", load_targets)
    monkeypatch.setattr(
        jobs.EventAuthorityService,
        "from_runtime",
        classmethod(lambda cls, rt, config=None: service),
    )


def _continuations(deferred, shard_id=0):
    return [
        call
        for call in deferred
        if str(call.get("queueing_lock", "")).startswith(f"authority-background-queue:5:{shard_id}")
    ]


@pytest.mark.asyncio
async def test_unpaced_chain_runs_the_next_batch_immediately(monkeypatch, deferred, logged):
    service, _ = build_service(singleton_enabled=False, responses=[keep_batch()], retries=Retries())
    cfg = config_namespace(singleton_enabled=False)
    _wire_batch(monkeypatch, service, batch=[target(1, 10)], remaining=[target(2, 20)], cfg=cfg)

    await jobs.process_background_authority_batch.func(5, 0)

    continuations = _continuations(deferred)
    assert len(continuations) == 1
    assert continuations[0]["schedule_at"] is None
    assert continuations[0]["queueing_lock"] == "authority-background-queue:5:0"


@pytest.mark.asyncio
async def test_paced_chain_waits_an_hour_before_the_next_batch(monkeypatch, deferred, logged):
    service, _ = build_service(singleton_enabled=False, responses=[keep_batch()], retries=Retries())
    cfg = config_namespace(singleton_enabled=False)
    cfg.triage_interval_seconds = 3600
    _wire_batch(monkeypatch, service, batch=[target(1, 10)], remaining=[target(2, 20)], cfg=cfg)

    before = now() + dt.timedelta(seconds=3600)
    await jobs.process_background_authority_batch.func(5, 0)
    after = now() + dt.timedelta(seconds=3600)

    continuations = _continuations(deferred)
    assert len(continuations) == 1
    scheduled_at = continuations[0]["schedule_at"]
    assert before <= scheduled_at <= after
    assert continuations[0]["args"] == {"edition_id": 5, "shard_id": 0}


@pytest.mark.asyncio
async def test_only_one_continuation_is_pending_per_shard(monkeypatch, deferred, logged):
    # New material can finish its own batch while a paced continuation waits.
    # Both must share one lock, otherwise a second chain drains the backlog.
    service, _ = build_service(singleton_enabled=False, responses=[keep_batch()], retries=Retries())
    cfg = config_namespace(singleton_enabled=False)
    cfg.triage_interval_seconds = 3600
    _wire_batch(monkeypatch, service, batch=[target(1, 10)], remaining=[target(2, 20)], cfg=cfg)

    await jobs.process_background_authority_batch.func(5, 0)
    await jobs._defer_background_authority_continuation(5, 0, delay_seconds=60)

    locks = {call["queueing_lock"] for call in _continuations(deferred)}
    assert locks == {"authority-background-queue:5:0"}


@pytest.mark.asyncio
async def test_new_material_waits_for_the_pause_before_its_batch(monkeypatch, deferred, logged):
    service, _ = build_service(singleton_enabled=False, responses=[keep_batch()], retries=Retries())
    cfg = config_namespace(singleton_enabled=False)
    cfg.triage_interval_seconds = 3600
    _wire_batch(monkeypatch, service, batch=[target(1, 10)], remaining=[], cfg=cfg)

    before = now() + dt.timedelta(seconds=3600)
    await jobs.dispatch_background_authority.func(5)
    after = now() + dt.timedelta(seconds=3600)

    assert len(deferred) == 1
    assert before <= deferred[0]["schedule_at"] <= after
    assert deferred[0]["queueing_lock"] == "authority-background-queue:5:0"
    assert deferred[0]["args"] == {"edition_id": 5, "shard_id": 0}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(0, 0), (3600, 3600), (-5, 0), (None, 0), (True, 0), ("3600", 0)],
)
def test_interval_reads_only_a_positive_integer(raw, expected):
    cfg = SimpleNamespace(triage_interval_seconds=raw)
    assert jobs._background_triage_interval(cfg) == expected


def test_missing_interval_keeps_the_chain_unpaced():
    assert jobs._background_triage_interval(SimpleNamespace()) == 0


def test_parser_reads_the_pause_from_settings():
    from src.config.parsers.publication import _parse_event_pipeline_config

    defaults = _parse_event_pipeline_config({"event_pipeline": {"mode": "event_first"}})
    assert defaults.triage_interval_seconds == 0
    parsed = _parse_event_pipeline_config(
        {"event_pipeline": {"mode": "event_first", "triage_interval_seconds": 3600}}
    )
    assert parsed.triage_interval_seconds == 3600


@pytest.mark.parametrize("raw", [-5, True, "3600"])
def test_parser_rejects_an_invalid_pause(raw):
    from src.config.parsers.publication import _parse_event_pipeline_config

    with pytest.raises(ValueError):
        _parse_event_pipeline_config(
            {"event_pipeline": {"mode": "event_first", "triage_interval_seconds": raw}}
        )
