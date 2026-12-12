"""Bounded background and publication authority job wrappers."""

from __future__ import annotations

import datetime as dt
import logging
import time

import procrastinate

from src.config_loader import load_config
from src.jobs.app import procrastinate_app
from src.processing.edition_scope import SCOPE_VERSION, resolve_edition_scope, scope_config_hash
from src.processing.event_authority import AuthorityBatchStats, EventAuthorityService
from src.processing.event_triage import TRIAGE_VERSION
from src.publication.orchestrator import PublicationOrchestrator
from src.repositories.event_authority import BackgroundBacklog, EventAuthorityRepository
from src.runtime import get_runtime

logger = logging.getLogger(__name__)
PUBLICATION_AUTHORITY_PRIORITY = 100
BACKGROUND_AUTHORITY_PRIORITY = -10


class AuthorityCoordinationBusy(RuntimeError):
    """No publication target progressed because assignment coordination was busy."""


PUBLICATION_AUTHORITY_CONTENTION_RETRY = procrastinate.RetryStrategy(
    max_attempts=5,
    wait=2,
    linear_wait=1,
    retry_exceptions={AuthorityCoordinationBusy},
)


def log_authority_complete(
    *,
    mode: str,
    intent_id: int | None,
    edition_id: int,
    stats: AuthorityBatchStats,
    remaining_gap: int | None,
    duration_ms: int,
    shard_id: int | None = None,
    backlog_before: int | None = None,
    backlog_after: int | None = None,
    progressed: bool | None = None,
    continuation_enqueued: bool | None = None,
    prompt_chars: int | None = None,
    block_reason: str | None = None,
    ready_targets: int | None = None,
    retry_wait_targets: int | None = None,
    exhausted_targets: int | None = None,
    oldest_ready_age_seconds: float | None = None,
    stop_reason: str | None = None,
) -> None:
    resolved_block_reason = block_reason or authority_block_reason(stats, remaining_gap or 0)
    logger.info(
        "event_first_authority_complete",
        extra={
            "mode": mode,
            "intent_id": intent_id,
            "edition_id": edition_id,
            "shard_id": shard_id,
            "backlog_before": backlog_before,
            "backlog_after": backlog_after,
            "progressed": progressed,
            "continuation_enqueued": continuation_enqueued,
            "ready_targets": ready_targets,
            "retry_wait_targets": retry_wait_targets,
            "exhausted_targets": exhausted_targets,
            "oldest_ready_age_seconds": (
                round(oldest_ready_age_seconds, 1) if oldest_ready_age_seconds is not None else None
            ),
            "stop_reason": stop_reason,
            "gate_calls": stats.gate_calls,
            "invalid_unresolved": stats.invalid_unresolved,
            "prompt_chars": prompt_chars,
            "block_reason": resolved_block_reason,
            "requested": stats.requested,
            "already_satisfied": stats.already_satisfied,
            "claimed": stats.claimed,
            "busy": stats.busy,
            "triaged": stats.triaged,
            "retry_wait": stats.retry_wait,
            "terminal": stats.terminal,
            "provider_failures": stats.provider_failures,
            "retry_calls": stats.retry_calls,
            "singleton_calls": stats.singleton_calls,
            "envelope_retries": stats.envelope_retries,
            "degenerate_envelopes": stats.degenerate_envelopes,
            "recovered_after_retry": stats.recovered_after_retry,
            "unresolved": stats.unresolved,
            "newly_exhausted": stats.newly_exhausted,
            "single_story_batches": stats.single_story_batches,
            "singleton_recovered": stats.singleton_recovered,
            "recovered_keep": stats.recovered_keep,
            "next_retry_at": (
                stats.next_retry_at.isoformat() if stats.next_retry_at is not None else None
            ),
            "invalid_reasons": stats.invalid_reasons,
            "remaining_gap": remaining_gap,
            "duration_ms": duration_ms,
        },
    )


def authority_block_reason(stats: AuthorityBatchStats, remaining_gap: int) -> str | None:
    if remaining_gap == 0:
        return None
    if stats.terminal > 0:
        return "terminal"
    # Publication readiness persists this value: an invalid Gate answer still blocks
    # the intent exactly as before, so it counts here alongside provider failures.
    if stats.provider_failures > 0 or stats.invalid_unresolved > 0:
        return "provider_failure"
    if stats.retry_wait > 0 and stats.triaged == 0:
        return "retry_wait"
    if stats.busy > 0 and stats.triaged == 0 and stats.already_satisfied == 0:
        return "coordination_busy"
    return "pending"


async def _load_background_targets(
    edition_id: int,
    *,
    limit: int,
    shard_index: int = 0,
    shard_count: int = 1,
):
    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = config.settings.event_pipeline
    async with runtime.uow.transaction() as conn:
        _slug, scope_config = await resolve_edition_scope(conn, config, edition_id)
        return await EventAuthorityRepository().list_background_targets(
            conn,
            edition_id=edition_id,
            triage_version=TRIAGE_VERSION,
            scope_version=SCOPE_VERSION,
            scope_config_hash=scope_config_hash(scope_config),
            now=dt.datetime.now(dt.timezone.utc),
            limit=limit,
            active_window_hours=cfg.active_window_hours,
            shard_index=shard_index,
            shard_count=shard_count,
        )


async def _load_background_backlog(
    edition_id: int, *, shard_index: int, shard_count: int
) -> BackgroundBacklog | None:
    """Telemetry: counts of ready, waiting and exhausted stories. Never fails the cycle."""
    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = config.settings.event_pipeline
    try:
        async with runtime.uow.transaction() as conn:
            _slug, scope_config = await resolve_edition_scope(conn, config, edition_id)
            return await EventAuthorityRepository().count_background_backlog(
                conn,
                edition_id=edition_id,
                triage_version=TRIAGE_VERSION,
                scope_version=SCOPE_VERSION,
                scope_config_hash=scope_config_hash(scope_config),
                now=dt.datetime.now(dt.timezone.utc),
                active_window_hours=cfg.active_window_hours,
                shard_index=shard_index,
                shard_count=shard_count,
            )
    except Exception as exc:  # noqa: BLE001 — telemetry must not change processing
        logger.warning("could not count background authority backlog: %s", exc)
        return None


def _background_stop_reason(
    stats: AuthorityBatchStats, *, can_continue: bool, remaining_after: int | None
) -> str:
    """Why this background chain stopped. Diagnostics only."""
    if stats.provider_failures > 0:
        return "provider_failure"
    if can_continue:
        return "continuation_scheduled" if remaining_after else "no_ready_targets"
    if stats.retry_wait > 0 and stats.triaged == 0:
        return "retry_wait"
    if stats.busy > 0 and stats.triaged == 0 and stats.already_satisfied == 0:
        return "coordination_busy"
    if stats.invalid_unresolved > 0 and stats.triaged == 0:
        return "invalid_no_progress"
    return "stopped_other"


async def _log_background_cycle(
    *,
    edition_id: int,
    shard_id: int,
    shard_count: int,
    stats: AuthorityBatchStats,
    stop_reason: str,
    duration_ms: int,
    backlog_before: int | None,
    remaining_after: int | None,
    progressed: bool,
    continuation_enqueued: bool,
) -> None:
    backlog = await _load_background_backlog(
        edition_id, shard_index=shard_id, shard_count=shard_count
    )
    oldest_age: float | None = None
    if backlog is not None and backlog.oldest_ready_last_seen_at is not None:
        oldest_age = (
            dt.datetime.now(dt.timezone.utc) - backlog.oldest_ready_last_seen_at
        ).total_seconds()
    log_authority_complete(
        mode="background",
        intent_id=None,
        edition_id=edition_id,
        stats=stats,
        remaining_gap=remaining_after,
        duration_ms=duration_ms,
        shard_id=shard_id,
        backlog_before=backlog_before,
        backlog_after=remaining_after,
        progressed=progressed,
        continuation_enqueued=continuation_enqueued,
        ready_targets=backlog.ready if backlog is not None else None,
        retry_wait_targets=backlog.retry_wait if backlog is not None else None,
        exhausted_targets=backlog.exhausted if backlog is not None else None,
        oldest_ready_age_seconds=oldest_age,
        stop_reason=stop_reason,
    )


async def defer_background_authority_retry(
    edition_id: int, shard_id: int, run_at: dt.datetime
) -> None:
    """Re-enqueue the background batch at the moment a deferred story becomes sendable.

    Without this a retry waits for unrelated new work or the periodic dispatch.
    The lock includes the run instant, so repeated deferrals for the same instant
    collapse into one job.
    """
    from procrastinate.exceptions import AlreadyEnqueued

    try:
        await process_background_authority_batch.configure(
            priority=BACKGROUND_AUTHORITY_PRIORITY,
            schedule_at=run_at,
            queueing_lock=(
                f"authority-background-retry:{edition_id}:{shard_id}:{int(run_at.timestamp())}"
            ),
        ).defer_async(edition_id=edition_id, shard_id=shard_id)
    except AlreadyEnqueued:
        return


def _background_triage_interval(cfg: object) -> int:
    """Seconds the background backlog chain waits between batches; 0 means unpaced."""
    raw = getattr(cfg, "triage_interval_seconds", 0)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return 0
    return int(raw)


def _background_batch_lock(edition_id: int, shard_id: int) -> str:
    """Queueing lock of the one background batch that may wait for a shard."""
    return f"authority-background-queue:{edition_id}:{shard_id}"


def _background_batch_run_at(delay_seconds: int) -> dt.datetime | None:
    """The instant the next background batch may start; None starts it at once."""
    if delay_seconds <= 0:
        return None
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=delay_seconds)


async def _defer_background_authority_continuation(
    edition_id: int, shard_id: int = 0, *, delay_seconds: int = 0
) -> None:
    """Queue the next backlog batch, waiting ``delay_seconds`` when the chain is paced.

    One waiting batch per edition and shard is enough: while it waits, new work
    collapses into the same lock, so the chain keeps its pace instead of growing
    parallel chains. A retry at a story's retry instant has its own lock and may
    run between paced batches.
    """
    from procrastinate.exceptions import AlreadyEnqueued

    try:
        await process_background_authority_batch.configure(
            priority=BACKGROUND_AUTHORITY_PRIORITY,
            schedule_at=_background_batch_run_at(delay_seconds),
            queueing_lock=_background_batch_lock(edition_id, shard_id),
        ).defer_async(edition_id=edition_id, shard_id=shard_id)
    except AlreadyEnqueued:
        return


@procrastinate_app.task(
    queue="authority",
    name="process_background_authority_batch",
    lock="authority-background:{edition_id}:{shard_id}",
)
async def process_background_authority_batch(edition_id: int, shard_id: int = 0) -> None:
    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = getattr(config.settings, "event_pipeline", None)
    if not getattr(cfg, "background_authority_enabled", False):
        return
    shard_count = getattr(cfg, "authority_shard_count", 1)
    targets = await _load_background_targets(
        edition_id,
        limit=config.settings.event_pipeline.triage_batch_size,
        shard_index=shard_id,
        shard_count=shard_count,
    )
    if not targets:
        await _log_background_cycle(
            edition_id=edition_id,
            shard_id=shard_id,
            shard_count=shard_count,
            stats=AuthorityBatchStats(),
            stop_reason="no_targets",
            duration_ms=0,
            backlog_before=0,
            remaining_after=0,
            progressed=False,
            continuation_enqueued=False,
        )
        return
    started = time.perf_counter()
    result = await EventAuthorityService.from_runtime(runtime, config).process_batch(
        targets, mode="background", coordination_scope=f"authority:{shard_id}"
    )
    progressed = result.stats.triaged > 0 or (
        result.stats.claimed > 0
        and result.stats.busy == 0
        and result.stats.provider_failures == 0
        and result.stats.retry_wait == 0
        and result.stats.invalid_unresolved == 0
    )
    can_continue = (
        progressed
        and result.stats.provider_failures == 0
        and not (result.stats.retry_wait > 0 and result.stats.triaged == 0)
        and not (
            result.stats.busy > 0
            and result.stats.triaged == 0
            and result.stats.already_satisfied == 0
        )
    )
    if result.stats.next_retry_at is not None:
        await defer_background_authority_retry(edition_id, shard_id, result.stats.next_retry_at)
    continuation_enqueued = False
    remaining_after: int | None = None
    if can_continue:
        remaining = await _load_background_targets(
            edition_id, limit=1, shard_index=shard_id, shard_count=shard_count
        )
        if remaining:
            remaining_after = len(remaining)
            await _defer_background_authority_continuation(
                edition_id, shard_id, delay_seconds=_background_triage_interval(cfg)
            )
            continuation_enqueued = True
        else:
            remaining_after = 0

    await _log_background_cycle(
        edition_id=edition_id,
        shard_id=shard_id,
        shard_count=shard_count,
        stats=result.stats,
        stop_reason=_background_stop_reason(
            result.stats, can_continue=can_continue, remaining_after=remaining_after
        ),
        duration_ms=int((time.perf_counter() - started) * 1000),
        backlog_before=len(targets),
        remaining_after=remaining_after,
        progressed=progressed,
        continuation_enqueued=continuation_enqueued,
    )
    from src.jobs.event_enrichment import defer_event_enrichment

    for target in result.enrichment_targets:
        await defer_event_enrichment(target.story_id, target.assignment_id)


async def request_background_authority_dispatch(edition_id: int) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = getattr(config.settings, "event_pipeline", None)
    if not getattr(cfg, "background_authority_enabled", False):
        return

    try:
        await dispatch_background_authority.configure(
            priority=BACKGROUND_AUTHORITY_PRIORITY,
            queueing_lock=f"authority-background-dispatch:{edition_id}",
        ).defer_async(edition_id=edition_id)
    except AlreadyEnqueued:
        return


@procrastinate_app.task(
    queue="maintenance",
    name="dispatch_background_authority",
    lock="authority-background-dispatch:{edition_id}",
)
async def dispatch_background_authority(edition_id: int) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = getattr(config.settings, "event_pipeline", None)
    if not getattr(cfg, "background_authority_enabled", False):
        return
    targets = await _load_background_targets(edition_id, limit=1)
    if not targets:
        return
    delay_seconds = _background_triage_interval(cfg)
    shard_count = getattr(cfg, "authority_shard_count", 1)
    for shard_id in range(shard_count):
        try:
            await process_background_authority_batch.configure(
                priority=BACKGROUND_AUTHORITY_PRIORITY,
                schedule_at=_background_batch_run_at(delay_seconds),
                queueing_lock=_background_batch_lock(edition_id, shard_id),
            ).defer_async(edition_id=edition_id, shard_id=shard_id)
        except AlreadyEnqueued:
            continue


@procrastinate_app.task(
    queue="maintenance",
    name="process_publication_authority_gap",
    lock="publication-authority-dispatch:{intent_id}",
)
async def process_publication_authority_gap(intent_id: int) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    orchestrator = PublicationOrchestrator(uow=runtime.uow, config=config)
    now = dt.datetime.now(dt.timezone.utc)
    async with runtime.uow.transaction() as conn:
        intent = await orchestrator.readiness_repo.get_refresh_run(conn, intent_id)
        if intent is None or intent.status not in {
            "collecting",
            "processing",
            "ready_waiting_slot",
        }:
            return
        if now >= intent.deadline_at:
            await _defer_publication_reconcile(intent_id)
            return

    cfg = config.settings.event_pipeline
    shard_count = getattr(cfg, "authority_shard_count", 1)
    for shard_id in range(shard_count):
        try:
            await process_publication_authority_batch.configure(
                priority=PUBLICATION_AUTHORITY_PRIORITY,
                queueing_lock=f"publication-authority:{intent_id}:{shard_id}",
            ).defer_async(intent_id=intent_id, shard_id=shard_id)
        except AlreadyEnqueued:
            pass


@procrastinate_app.task(
    queue="authority",
    name="process_publication_authority_batch",
    retry=PUBLICATION_AUTHORITY_CONTENTION_RETRY,
    lock="publication-authority:{intent_id}:{shard_id}",
)
async def process_publication_authority_batch(intent_id: int, shard_id: int = 0) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = config.settings.event_pipeline
    shard_count = getattr(cfg, "authority_shard_count", 1)
    orchestrator = PublicationOrchestrator(uow=runtime.uow, config=config)
    now = dt.datetime.now(dt.timezone.utc)
    async with runtime.uow.transaction() as conn:
        intent = await orchestrator.readiness_repo.get_refresh_run(conn, intent_id)
        if intent is None or intent.status not in {
            "collecting",
            "processing",
            "ready_waiting_slot",
        }:
            return
        if now >= intent.deadline_at:
            await _defer_publication_reconcile(intent_id)
            return
        eval_boundary = intent.knowledge_snapshot_at or min(now, intent.deadline_at)
        targets = await orchestrator.find_authority_gap_targets(
            conn,
            intent,
            evaluation_at=eval_boundary,
            shard_index=shard_id,
            shard_count=shard_count,
            only_actionable=True,
            now=now,
        )

    if not targets:
        await _defer_publication_reconcile(intent_id)
        return

    started = time.perf_counter()
    batch_targets = targets[: cfg.triage_batch_size]
    result = await EventAuthorityService.from_runtime(runtime, config).process_batch(
        batch_targets,
        mode="publication",
        coordination_scope=f"publication:{intent_id}:{shard_id}",
    )
    observed_at = dt.datetime.now(dt.timezone.utc)
    async with runtime.uow.transaction() as conn:
        eval_boundary = intent.knowledge_snapshot_at or min(observed_at, intent.deadline_at)
        remaining = await orchestrator.find_authority_gap_targets(
            conn, intent, evaluation_at=eval_boundary
        )
        remaining_gap = len(remaining)
        if hasattr(orchestrator.readiness_repo, "update_authority_diagnostics"):
            await orchestrator.readiness_repo.update_authority_diagnostics(
                conn,
                refresh_run_id=intent_id,
                observed_at=observed_at,
                gap_count=remaining_gap,
                block_reason=authority_block_reason(result.stats, remaining_gap),
                terminal_count=result.stats.terminal,
            )

    progressed = result.stats.triaged > 0 or result.stats.already_satisfied > 0
    continuation_enqueued = False
    quarantined = (
        result.stats.provider_failures > 0
        or result.stats.invalid_unresolved > 0
        or result.stats.retry_wait > 0
        or result.stats.terminal > 0
    )
    if remaining_gap > 0 and observed_at < intent.deadline_at:
        async with runtime.uow.transaction() as conn:
            shard_remaining = await orchestrator.find_authority_gap_targets(
                conn,
                intent,
                evaluation_at=eval_boundary,
                shard_index=shard_id,
                shard_count=shard_count,
                only_actionable=True,
                now=observed_at,
            )
        if (progressed or quarantined) and shard_remaining:
            try:
                await process_publication_authority_batch.configure(
                    priority=PUBLICATION_AUTHORITY_PRIORITY,
                    queueing_lock=f"publication-authority-continuation:{intent_id}:{shard_id}",
                ).defer_async(intent_id=intent_id, shard_id=shard_id)
                continuation_enqueued = True
            except AlreadyEnqueued:
                pass

    log_authority_complete(
        mode="publication",
        intent_id=intent_id,
        edition_id=intent.edition_id,
        stats=result.stats,
        remaining_gap=remaining_gap,
        duration_ms=int((time.perf_counter() - started) * 1000),
        shard_id=shard_id,
        backlog_before=len(targets),
        backlog_after=remaining_gap,
        progressed=progressed,
        continuation_enqueued=continuation_enqueued,
    )
    from src.jobs.event_enrichment import defer_event_enrichment

    for target in result.enrichment_targets:
        await defer_event_enrichment(target.story_id, target.assignment_id)
    if (
        result.stats.triaged == 0
        and result.stats.already_satisfied == 0
        and result.stats.busy > 0
        and result.stats.retry_wait == 0
        and result.stats.terminal == 0
        and result.stats.provider_failures == 0
        and result.stats.invalid_unresolved == 0
    ):
        await _defer_publication_reconcile(intent_id)
        raise AuthorityCoordinationBusy(
            f"publication intent {intent_id} shard {shard_id} authority targets are busy"
        )
    await _defer_publication_reconcile(intent_id)


async def _defer_publication_reconcile(intent_id: int) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    try:
        await reconcile_publication_intent.configure(
            priority=PUBLICATION_AUTHORITY_PRIORITY,
            queueing_lock=f"publication-authority-reconcile:{intent_id}",
        ).defer_async(intent_id=intent_id)
    except AlreadyEnqueued:
        return


@procrastinate_app.task(
    queue="maintenance",
    name="reconcile_publication_intent",
    lock="publication-authority-reconcile:{intent_id}",
)
async def reconcile_publication_intent(intent_id: int) -> None:
    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    orchestrator = PublicationOrchestrator(uow=runtime.uow, config=config)
    await orchestrator.reconcile(intent_id, now=dt.datetime.now(dt.timezone.utc))


@procrastinate_app.periodic(
    cron="0 */5 * * *", periodic_id="periodic-background-authority-dispatch"
)
@procrastinate_app.task(
    queue="maintenance",
    name="periodic_background_authority_dispatch",
    queueing_lock="periodic-background-authority-dispatch",
)
async def periodic_background_authority_dispatch(timestamp: int) -> None:
    del timestamp
    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = getattr(config.settings, "event_pipeline", None)
    if not getattr(cfg, "background_authority_enabled", False):
        return
    async with runtime.uow.transaction() as conn:
        cursor = await conn.execute("SELECT id FROM editions ORDER BY id")
        edition_ids = [int(row[0]) for row in await cursor.fetchall()]
    for edition_id in edition_ids:
        await request_background_authority_dispatch(edition_id)
