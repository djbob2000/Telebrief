"""Procrastinate tasks for Event-First pipeline processing and coalescing."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import time
import uuid
from contextlib import aclosing
from typing import Any, cast

import procrastinate
import psycopg
from procrastinate.types import JSONValue

from src.config_loader import load_config
from src.embedding_providers import create_embedding_provider
from src.jobs.app import procrastinate_app
from src.llm_telemetry import llm_call_context
from src.processing.cluster_index import ClusterIndex, ClusterIndexCache
from src.processing.conversation import (
    ThinFragmentRouting,
    thin_routing_from_config,
    timeline_settings_from_config,
)
from src.processing.edition_scope import resolve_edition_scope, scope_config_hash
from src.processing.embeddings import (
    EmbeddingBatch,
    EmbeddingService,
    embed_batches_in_order,
    embedding_concurrency,
)
from src.processing.errors import RevisionClaimLostError, classify_processing_failure
from src.processing.event_analysis import EventAnalysisService
from src.processing.event_brief import EventBriefService
from src.processing.event_clustering import EventClusteringService
from src.processing.event_triage import StoryTriageService
from src.processing.fragments import split_into_fragments
from src.processing.providers import resolve_processing_provider
from src.processing.retry_policy import decide_retry
from src.repositories.event_analysis_runs import EventAnalysisRunRepository
from src.repositories.event_clusters import EventClusterRepository, StoryClusterState
from src.repositories.event_processing_claims import (
    EventProcessingClaimRepository,
    EventProcessingCycleClaim,
)
from src.repositories.event_retries import EventProcessingRetryRepository
from src.repositories.event_revision_processing import EventRevisionProcessingRepository
from src.repositories.fragments import FragmentRepository
from src.repositories.stories import StoryRepository
from src.runtime import get_runtime

logger = logging.getLogger(__name__)

_GATE_SPLIT_ERROR_KINDS = frozenset({"token_budget", "context_size", "other"})
_CLUSTER_UNIT_MAX_RETRIES = 3
_CLUSTER_CHUNK_SIZE = 20
# Kept for the life of the worker process; see ClusterIndexCache.
_CLUSTER_INDEX_CACHE = ClusterIndexCache()


def _should_split_gate(error_kind: str | None, batch_size: int) -> bool:
    """Return whether a deterministic Gate failure can be isolated by bisection."""
    return batch_size > 1 and (error_kind or "other") in _GATE_SPLIT_ERROR_KINDS


EVENT_REVISION_PROCESSING_RETRY_STRATEGY = procrastinate.RetryStrategy(
    max_attempts=2,
    wait=30,
    linear_wait=60,
)


@procrastinate_app.task(
    queue="processing",
    name="process_event_revisions",
    retry=EVENT_REVISION_PROCESSING_RETRY_STRATEGY,
)
async def process_event_revisions_task(revision_ids: list[int]) -> dict[str, int]:
    """Run Event-First processing with durable revision-state transitions."""
    runtime = get_runtime()
    processing_repo = EventRevisionProcessingRepository()
    config = getattr(runtime, "config", None) or load_config()
    claim_token = uuid.uuid4()
    async with runtime.uow.transaction() as state_conn:
        pending_ids = await processing_repo.claim_revision_ids(
            state_conn,
            revision_ids,
            claim_token=claim_token,
            lease_seconds=config.settings.event_pipeline.revision_claim_lease_seconds,
        )

    if not pending_ids:
        return {"revisions": 0, "fragments": 0, "candidates": 0, "assignments": 0}

    claim_lost = asyncio.Event()
    heartbeat_task = asyncio.create_task(
        _revision_claim_heartbeat(
            runtime,
            processing_repo,
            pending_ids,
            claim_token,
            config.settings.event_pipeline.revision_claim_lease_seconds,
            claim_lost,
        )
    )
    try:
        stats = await _process_event_revisions(
            pending_ids,
            claim_token=claim_token,
            claim_lost=claim_lost,
        )
        if claim_lost.is_set():
            raise RevisionClaimLostError("revision claim was lost after processing")
        async with runtime.uow.transaction() as state_conn:
            if not await processing_repo.claims_owned(
                state_conn, pending_ids, claim_token=claim_token
            ):
                raise RevisionClaimLostError("revision claim was lost before completion")
            await processing_repo.mark_succeeded(
                state_conn,
                pending_ids,
                claim_token=claim_token,
            )
        return stats
    except Exception as exc:
        async with runtime.uow.transaction() as state_conn:
            await processing_repo.mark_failed(
                state_conn,
                pending_ids,
                claim_token=claim_token,
                error_kind=classify_processing_failure(exc),
            )
        raise
    finally:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)


RECOVERY_RETRY_AFTER_SECONDS = 600
RECOVERY_MAX_REVISIONS_PER_SWEEP = 500


@procrastinate_app.periodic(
    cron="*/10 * * * *",
    periodic_id="requeue-unfinished-revisions",
)
@procrastinate_app.task(
    queue="maintenance",
    queueing_lock="requeue-unfinished-revisions",
)
async def requeue_unfinished_revisions(timestamp: int) -> None:
    """Re-defer revisions left failed, pending or abandoned, whatever the collector does.

    A collection scan requeues only the revisions it observes. After a provider
    outage the failed revisions would otherwise wait for a scan that happens to
    see the same messages again, and scheduled collection may be switched off.
    """
    del timestamp
    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = config.settings.event_pipeline
    batch_size = cfg.revision_processing_batch_size
    # Oldest first, with unfinished reply parents pulled in, so that a short
    # reply finds its parent's Story when it is clustered.
    thin_routing = thin_routing_from_config(cfg)
    async with runtime.uow.transaction() as conn:
        revision_ids = await EventRevisionProcessingRepository().list_recoverable_revision_ids(
            conn,
            retry_after_seconds=RECOVERY_RETRY_AFTER_SECONDS,
            limit=RECOVERY_MAX_REVISIONS_PER_SWEEP,
            reply_parent_hops=thin_routing.max_reply_hops if thin_routing else 0,
        )
        for start in range(0, len(revision_ids), batch_size):
            chunk = revision_ids[start : start + batch_size]
            await process_event_revisions_task.configure(connection=conn).defer_async(
                revision_ids=cast(JSONValue, chunk)
            )
    if revision_ids:
        logger.info("requeued %d unfinished revision(s) for processing", len(revision_ids))


async def _revision_claim_heartbeat(
    runtime: Any,
    repository: EventRevisionProcessingRepository,
    revision_ids: list[int],
    claim_token: uuid.UUID,
    lease_seconds: int,
    claim_lost: asyncio.Event,
) -> None:
    """Renew a revision lease while provider or clustering work is running."""
    interval = max(1.0, lease_seconds / 3)
    try:
        while True:
            await asyncio.sleep(interval)
            async with runtime.uow.transaction() as conn:
                renewed = await repository.renew_claims(
                    conn,
                    revision_ids,
                    claim_token=claim_token,
                    lease_seconds=lease_seconds,
                )
            if len(renewed) != len(revision_ids):
                claim_lost.set()
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("revision claim heartbeat failed; fencing processing phases")
        claim_lost.set()


async def _require_revision_claim(
    conn: Any,
    repository: EventRevisionProcessingRepository,
    revision_ids: list[int],
    claim_token: uuid.UUID,
    claim_lost: asyncio.Event,
) -> None:
    if claim_lost.is_set() or not await repository.claims_owned(
        conn, revision_ids, claim_token=claim_token
    ):
        claim_lost.set()
        raise RevisionClaimLostError("revision claim is no longer owned")


async def _process_event_revisions(
    revision_ids: list[int], *, claim_token: uuid.UUID, claim_lost: asyncio.Event
) -> dict[str, int]:
    """Ingest and cluster a batch of source item revisions."""
    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = config.settings.event_pipeline
    emb_cfg = config.embedding

    frag_repo = FragmentRepository()
    cluster_repo = EventClusterRepository()
    story_repo = StoryRepository()
    emb_service = EmbeddingService()
    clustering_service = EventClusteringService(cluster_repo=cluster_repo, story_repo=story_repo)

    emb_provider = create_embedding_provider(config, logger)

    stats = {"revisions": len(revision_ids), "fragments": 0, "candidates": 0, "assignments": 0}
    timings = {"load": 0.0, "embed": 0.0, "embed_provider": 0.0, "index": 0.0, "cluster": 0.0}
    started = time.monotonic()

    # 1. Load revisions and create deterministic fragments in a short transaction.
    async with runtime.uow.transaction() as conn:
        await _require_revision_claim(
            conn, EventRevisionProcessingRepository(), revision_ids, claim_token, claim_lost
        )
        cursor = await conn.execute(
            """
            SELECT sir.id, sir.text_content, COALESCE(si.first_collected_at, now()), COALESCE(se.edition_id, 1)
            FROM source_item_revisions sir
            JOIN source_items si ON si.id = sir.source_item_id
            JOIN sources s ON s.id = si.source_id
            LEFT JOIN source_editions se ON se.source_id = s.id
            WHERE sir.id = ANY(%s)
            ORDER BY sir.id ASC
            """,
            (revision_ids,),
        )

        rows = await cursor.fetchall()
        all_candidate_frags = []
        frag_meta: dict[int, tuple[int, dt.datetime]] = {}  # frag_id -> (edition_id, timestamp)

        for row in rows:
            rev_id = int(row[0])
            raw_text = str(row[1]) if row[1] is not None else ""
            collected_at = row[2]
            edition_id = int(row[3])

            new_frags = split_into_fragments(
                raw_text,
                max_chars=cfg.fragment_max_chars,
            )

            persisted = await frag_repo.create_fragments(conn, rev_id, new_frags)
            stats["fragments"] += len(persisted)

            for f in persisted:
                if f.is_candidate:
                    stats["candidates"] += 1
                    all_candidate_frags.append(f)
                    frag_meta[f.id] = (edition_id, collected_at)

    if not all_candidate_frags:
        return stats

    timings["load"] = time.monotonic() - started
    # 2. Read cache state and create audit rows in a short transaction. The
    # transaction is closed before any provider/network await below.
    async with runtime.uow.transaction() as conn:
        await _require_revision_claim(
            conn, EventRevisionProcessingRepository(), revision_ids, claim_token, claim_lost
        )
        prepared = await emb_service.prepare_embedding_batches(
            conn,
            all_candidate_frags,
            provider_name=emb_cfg.provider,
            model=emb_cfg.model,
            dimensions=emb_cfg.dimensions,
            batch_size=cfg.embedding_batch_size,
        )

    # 3. Provider calls are deliberately outside every pooled transaction. Up to
    # EMBEDDING_CONCURRENCY batches are in flight; each is persisted in batch
    # order, so checkpoints and claims behave as with one call at a time.
    embed_started = time.monotonic()

    async def _embed_batch(batch: EmbeddingBatch) -> list[list[float]]:
        try:
            with llm_call_context(stage="embedding"):
                vectors = await emb_provider.embed_many(
                    list(batch.texts),
                    purpose="story_document",
                    model=emb_cfg.model,
                    dimensions=emb_cfg.dimensions,
                )
            return vectors
        except Exception as exc:
            async with runtime.uow.transaction() as conn:
                await emb_service.record_batch_completion(
                    conn,
                    batch.audit_id,
                    status="failed",
                    error_kind=type(exc).__name__,
                )
            raise

    async with aclosing(
        embed_batches_in_order(prepared.batches, _embed_batch, concurrency=embedding_concurrency())
    ) as embedded:
        async for batch, vectors, call_seconds in embedded:
            # Summed per call: with overlap this can exceed the wall time in "embed".
            timings["embed_provider"] += call_seconds
            async with runtime.uow.transaction() as conn:
                await _require_revision_claim(
                    conn, EventRevisionProcessingRepository(), revision_ids, claim_token, claim_lost
                )
                await emb_service.persist_embedding_batch(
                    conn,
                    prepared,
                    batch,
                    vectors,
                    model=emb_cfg.model,
                    dimensions=emb_cfg.dimensions,
                )

    async with runtime.uow.transaction() as conn:
        await _require_revision_claim(
            conn, EventRevisionProcessingRepository(), revision_ids, claim_token, claim_lost
        )
        await emb_service.persist_cached_fragment_links(conn, prepared)
        embeddings_map = await emb_service.get_fragment_embeddings_map(
            conn, [f.id for f in prepared.candidates]
        )

    timings["embed"] = time.monotonic() - embed_started
    clusterable = [f for f in prepared.candidates if f.id in embeddings_map]
    cluster_started = time.monotonic()
    # 4. Each chunk of fragments owns one short transaction. A failure cannot
    # roll back earlier embedding checkpoints or earlier chunks.
    for start in range(0, len(clusterable), _CLUSTER_CHUNK_SIZE):
        chunk = clusterable[start : start + _CLUSTER_CHUNK_SIZE]
        await _cluster_chunk_with_retry(
            runtime,
            cluster_repo,
            clustering_service,
            chunk,
            embeddings_map=embeddings_map,
            frag_meta=frag_meta,
            processing_repo=EventRevisionProcessingRepository(),
            revision_ids=revision_ids,
            claim_token=claim_token,
            claim_lost=claim_lost,
            model=emb_cfg.model,
            dimensions=emb_cfg.dimensions,
            join_similarity=cfg.join_similarity,
            active_window_hours=cfg.active_window_hours,
            max_cluster_candidates=cfg.max_cluster_candidates,
            timings=timings,
            thin_routing=thin_routing_from_config(cfg),
        )
        stats["assignments"] += len(chunk)

    timings["cluster"] = time.monotonic() - cluster_started - timings["index"]
    logger.info(
        "revision batch timing revisions=%d fragments=%d candidates=%d assignments=%d "
        "load_s=%.2f embed_s=%.2f embed_provider_s=%.2f cluster_s=%.2f index_s=%.2f",
        stats["revisions"],
        stats["fragments"],
        stats["candidates"],
        stats["assignments"],
        timings["load"],
        timings["embed"],
        timings["embed_provider"],
        timings["cluster"],
        timings["index"],
    )
    if stats["assignments"] > 0 and getattr(cfg, "background_authority_enabled", False):
        from src.jobs.event_authority import request_background_authority_dispatch

        async with runtime.uow.transaction() as conn:
            edition_ids = await cluster_repo.list_dirty_edition_ids(conn)
        for edition_id in edition_ids:
            try:
                await request_background_authority_dispatch(edition_id)
            except Exception as exc:
                logger.warning(
                    "could not defer background authority dispatcher for edition %s: %s",
                    edition_id,
                    exc,
                )

    return stats


async def _load_cluster_indexes(
    runtime: Any,
    cluster_repo: EventClusterRepository,
    fragments: list[Any],
    frag_meta: dict[int, tuple[int, dt.datetime]],
    *,
    model: str,
    dimensions: int,
    active_window_hours: int,
    timings: dict[str, float],
) -> dict[int, ClusterIndex]:
    """Return one candidate index per edition for these fragments.

    Indexes are kept by the process between batches; a lookup prunes them to
    this chunk's window. The cutoff is the earliest fragment's window start, so
    every fragment sees a superset of its own candidates. If the index cannot be
    read, the chunk falls back to the database candidate query.
    """
    if not fragments:
        return {}
    started = time.monotonic()
    per_edition: dict[int, int] = {}
    for f in fragments:
        edition_id = frag_meta[f.id][0]
        per_edition[edition_id] = per_edition.get(edition_id, 0) + 1
    earliest = min(frag_meta[f.id][1] for f in fragments)
    active_since = earliest - dt.timedelta(hours=active_window_hours)
    indexes: dict[int, ClusterIndex] = {}
    try:
        async with runtime.uow.transaction() as conn:
            for edition_id, fragment_count in sorted(per_edition.items()):
                indexes[edition_id] = await _CLUSTER_INDEX_CACHE.get(
                    conn,
                    cluster_repo,
                    edition_id,
                    model=model,
                    dimensions=dimensions,
                    active_since=active_since,
                    extra_capacity=fragment_count,
                )
    except Exception as exc:
        # The batch still clusters correctly through the database candidate query.
        logger.warning("cluster candidate index unavailable, using database search: %s", exc)
        _CLUSTER_INDEX_CACHE.invalidate()
        indexes = {}
    timings["index"] += time.monotonic() - started
    return indexes


async def _cluster_chunk_with_retry(
    runtime: Any,
    cluster_repo: EventClusterRepository,
    clustering_service: EventClusteringService,
    chunk: list[Any],
    *,
    embeddings_map: dict[int, tuple[int, list[float]]],
    frag_meta: dict[int, tuple[int, dt.datetime]],
    processing_repo: EventRevisionProcessingRepository,
    revision_ids: list[int],
    claim_token: uuid.UUID,
    claim_lost: asyncio.Event,
    model: str,
    dimensions: int,
    join_similarity: float,
    active_window_hours: int,
    max_cluster_candidates: int,
    timings: dict[str, float],
    thin_routing: ThinFragmentRouting | None = None,
) -> None:
    """Cluster one chunk of fragments in one transaction, retrying conflicts.

    The in-memory indexes change as fragments are assigned. If the transaction
    does not commit, those changes never happened, so the indexes are dropped
    and rebuilt from the database before any retry.
    """
    for attempt in range(_CLUSTER_UNIT_MAX_RETRIES):
        indexes = await _load_cluster_indexes(
            runtime,
            cluster_repo,
            chunk,
            frag_meta,
            model=model,
            dimensions=dimensions,
            active_window_hours=active_window_hours,
            timings=timings,
        )
        try:
            async with runtime.uow.transaction() as conn:
                await _require_revision_claim(
                    conn, processing_repo, revision_ids, claim_token, claim_lost
                )
                for f in chunk:
                    sfe_id, vec = embeddings_map[f.id]
                    edition_id, collected_at = frag_meta[f.id]
                    index = indexes.get(edition_id)
                    result = await clustering_service.process_fragment(
                        conn,
                        f,
                        edition_id=edition_id,
                        fragment_embedding_id=sfe_id,
                        vector=vec,
                        model=model,
                        dimensions=dimensions,
                        item_timestamp=collected_at,
                        join_similarity=join_similarity,
                        active_window_hours=active_window_hours,
                        max_cluster_candidates=max_cluster_candidates,
                        candidate_index=index,
                        thin_routing=thin_routing,
                    )
                    if index is not None and result.state_change is not None:
                        index.apply(result.state_change)
            return
        except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
            _CLUSTER_INDEX_CACHE.invalidate()
            if attempt + 1 >= _CLUSTER_UNIT_MAX_RETRIES:
                raise
            await asyncio.sleep(0.05 * (attempt + 1))
        except BaseException:
            _CLUSTER_INDEX_CACHE.invalidate()
            raise
    raise RuntimeError("cluster chunk retries exhausted")


async def run_legacy_coalesce_dirty_stories(
    edition_id: int | None = None,
    force_settled: bool = False,
    story_ids: list[int] | None = None,
    source_cutoff_at: dt.datetime | None = None,
) -> dict[str, int]:
    """Coalesce dirty story clusters, triage/scope them in batches, and route to brief or rich analysis."""
    runtime = get_runtime()
    config = getattr(runtime, "config", None) or load_config()
    cfg = config.settings.event_pipeline

    cluster_repo = EventClusterRepository()
    story_repo = StoryRepository()
    fragment_repo = FragmentRepository()
    retry_repo = EventProcessingRetryRepository()
    analysis_runs_repo = EventAnalysisRunRepository()
    claim_repo = EventProcessingClaimRepository()

    ai_provider = resolve_processing_provider(runtime, config, logger)

    triage_service = StoryTriageService(
        ai_cascade=ai_provider,
        cluster_repo=cluster_repo,
        model=config.settings.ai_model,
        uow=runtime.uow,
        max_output_tokens=cfg.triage_max_output_tokens,
        reasoning_effort=cfg.triage_reasoning_effort,
        conversation_timeline=timeline_settings_from_config(cfg),
        envelope_retries=cfg.envelope_retries,
        envelope_retry_min_seconds=float(cfg.envelope_retry_min_seconds),
    )
    analysis_service = EventAnalysisService(
        ai_cascade=ai_provider,
        cluster_repo=cluster_repo,
        story_repo=story_repo,
        fragment_repo=fragment_repo,
        model=config.settings.ai_model,
        uow=runtime.uow,
        max_output_tokens=cfg.analysis_max_output_tokens,
        reasoning_effort=cfg.analysis_reasoning_effort,
        envelope_retries=cfg.envelope_retries,
        envelope_retry_min_seconds=float(cfg.envelope_retry_min_seconds),
    )
    brief_service = EventBriefService(
        story_repo=story_repo,
        cluster_repo=cluster_repo,
    )

    now = dt.datetime.now(dt.timezone.utc)
    stats = {
        "scanned": 0,
        "settled": 0,
        "gated": 0,
        "scope_local": 0,
        "scope_direct_impact": 0,
        "scope_out_of_scope": 0,
        "scope_uncertain": 0,
        "deferred": 0,
        "retry_backoff_skipped": 0,
        "retry_exhausted_skipped": 0,
        "triage_failures": 0,
        "analysis_failures": 0,
        "analysis_backoff_skipped": 0,
        "analysis_exhausted_skipped": 0,
        "analysis_budget_skipped": 0,
        "cycle_lease_skipped": 0,
        "cycle_lease_lost": 0,
        "stage_claim_skipped": 0,
        "triaged": 0,
        "analyzed": 0,
    }

    async with runtime.uow.transaction() as conn:
        if edition_id is not None:
            editions_to_process = [edition_id]
        else:
            editions_to_process = await cluster_repo.list_dirty_edition_ids(conn)

    if not editions_to_process:
        return stats
    triage_concurrency_str = os.environ.get("EVENT_PROCESSING_CONCURRENCY", "4")
    try:
        triage_concurrency = max(1, int(triage_concurrency_str))
    except (ValueError, TypeError):
        triage_concurrency = 4
    triage_sem = asyncio.Semaphore(triage_concurrency)

    async def _process_gate_batch(
        gate_batch: list[StoryClusterState],
        cur_ed_id: int,
        sc_cfg: Any,
        sc_hsh: str,
        cycle_claim: EventProcessingCycleClaim,
    ) -> dict[str, Any]:
        b_stats = {
            "gated": len(gate_batch),
            "triaged": 0,
            "deferred": 0,
            "retry_backoff_skipped": 0,
            "retry_exhausted_skipped": 0,
            "triage_failures": 0,
            "analysis_failures": 0,
            "analysis_backoff_skipped": 0,
            "analysis_exhausted_skipped": 0,
            "analysis_budget_skipped": 0,
            "cycle_lease_lost": 0,
            "stage_claim_skipped": 0,
            "scope_local": 0,
            "scope_direct_impact": 0,
            "scope_out_of_scope": 0,
            "scope_uncertain": 0,
            "analyzed": 0,
        }
        async with runtime.uow.transaction() as lease_conn:
            renewed_claim = await claim_repo.renew_cycle(
                lease_conn,
                cycle_claim,
                ttl_seconds=cfg.event_processing_cycle_lease_seconds,
            )
        if renewed_claim is None:
            b_stats["cycle_lease_lost"] = 1
            b_stats["deferred"] = len(gate_batch)
            return b_stats

        stage_claims = []
        claimed_stories: list[StoryClusterState] = []
        for state in gate_batch:
            async with runtime.uow.transaction() as claim_conn:
                stage_claim = await claim_repo.try_claim_stage(
                    claim_conn,
                    story_id=state.story_id,
                    latest_assignment_id=state.latest_assignment_id,
                    stage="triage",
                    owner_id=cycle_claim.owner_id,
                    ttl_seconds=cfg.event_processing_stage_lease_seconds,
                )
            if stage_claim is None:
                b_stats["stage_claim_skipped"] += 1
                continue
            stage_claims.append(stage_claim)
            claimed_stories.append(state)

        if not claimed_stories:
            b_stats["deferred"] = len(gate_batch)
            return b_stats

        async def _triage_batch_with_split(
            batch: list[StoryClusterState],
            *,
            allow_split: bool = True,
        ) -> Any:
            async with triage_sem:
                result = await triage_service.triage_stories_batch(
                    None,
                    batch,
                    edition_id=cur_ed_id,
                    scope_config=sc_cfg,
                    scope_hash=sc_hsh,
                    excerpt_chars=cfg.triage_excerpt_chars,
                    min_ignore_confidence=cfg.triage_min_ignore_confidence,
                    source_cutoff_at=source_cutoff_at,
                )
            failed_ids = set(result.deferred_story_ids)
            if not allow_split or not _should_split_gate(result.batch_error_kind, len(batch)):
                return result
            failed_batch = [state for state in batch if state.story_id in failed_ids]
            if len(failed_batch) <= 1:
                return result
            mid = len(failed_batch) // 2
            if mid <= 0:
                return result
            async with runtime.uow.transaction() as lease_conn:
                renewed = await claim_repo.renew_cycle(
                    lease_conn,
                    cycle_claim,
                    ttl_seconds=cfg.event_processing_cycle_lease_seconds,
                )
            if renewed is None:
                b_stats["cycle_lease_lost"] += 1
                return result
            async with runtime.uow.transaction() as slot_conn:
                slot_ok = await claim_repo.claim_triage_split_slot(
                    slot_conn,
                    cycle_claim,
                    max_calls=cfg.triage_split_max_extra_calls_per_cycle,
                    ttl_seconds=cfg.event_processing_cycle_lease_seconds,
                )
            if not slot_ok:
                return result
            left = await _triage_batch_with_split(failed_batch[:mid], allow_split=True)
            right = await _triage_batch_with_split(failed_batch[mid:], allow_split=True)
            resolved = [item for item in result.results if item.story_id not in failed_ids]
            combined_results = tuple(resolved) + tuple(left.results) + tuple(right.results)
            deferred_ids = tuple(left.deferred_story_ids) + tuple(right.deferred_story_ids)
            return result.__class__(
                results=combined_results,
                deferred_story_ids=deferred_ids,
                batch_error_kind=(left.batch_error_kind or right.batch_error_kind),
                prompt_hash=result.prompt_hash,
            )

        batch_result = await _triage_batch_with_split(claimed_stories)
        if stage_claims:
            b_stats["triaged"] = len(batch_result.results)
            results_by_id = {item.story_id: item for item in batch_result.results}

            deferred_set = set(batch_result.deferred_story_ids)
            if deferred_set:
                async with runtime.uow.transaction() as retry_conn:
                    retry_states = await retry_repo.get_for_assignments(
                        retry_conn,
                        [
                            (state.story_id, state.latest_assignment_id)
                            for state in claimed_stories
                            if state.story_id in deferred_set
                        ],
                        stage="triage",
                    )
                    error_kind = batch_result.batch_error_kind or "other"
                    for state in claimed_stories:
                        if state.story_id not in deferred_set:
                            continue
                        previous = retry_states.get((state.story_id, state.latest_assignment_id))
                        attempt_count = (previous.attempt_count if previous else 0) + 1
                        decision = decide_retry(
                            error_kind,
                            attempt_count=attempt_count,
                            max_attempts=cfg.triage_max_attempts_per_assignment,
                            base_backoff_seconds=cfg.provider_retry_backoff_seconds,
                            max_backoff_seconds=cfg.provider_retry_backoff_max_seconds,
                            now=now,
                        )
                        await retry_repo.record_failure(
                            retry_conn,
                            story_id=state.story_id,
                            latest_assignment_id=state.latest_assignment_id,
                            stage="triage",
                            error_kind=error_kind,
                            next_retry_at=decision.next_retry_at,
                            exhausted=decision.exhausted,
                            prompt_hash=batch_result.prompt_hash,
                        )
                        b_stats["triage_failures"] += 1

            stories_to_analyze: list[StoryClusterState] = []

            async with runtime.uow.transaction() as persist_conn:
                analysis_retry_states = await retry_repo.get_for_assignments(
                    persist_conn,
                    [(state.story_id, state.latest_assignment_id) for state in gate_batch],
                    stage="analysis",
                )
                for state in gate_batch:
                    if state.story_id in batch_result.deferred_story_ids:
                        b_stats["deferred"] += 1
                        continue

                    result = results_by_id.get(state.story_id)
                    if result is None:
                        b_stats["deferred"] += 1
                        continue

                    await retry_repo.clear(
                        persist_conn,
                        story_id=state.story_id,
                        latest_assignment_id=state.latest_assignment_id,
                        stage="triage",
                    )

                    if result.scope == "OUT_OF_SCOPE":
                        b_stats["scope_out_of_scope"] += 1
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            persist_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )
                        continue

                    if result.scope == "UNCERTAIN":
                        b_stats["scope_uncertain"] += 1
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            persist_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )
                        continue

                    if result.scope == "LOCAL":
                        b_stats["scope_local"] += 1
                    elif result.scope == "DIRECT_IMPACT":
                        b_stats["scope_direct_impact"] += 1
                    else:
                        raise AssertionError(f"validated unexpected scope {result.scope!r}")

                    if result.retention == "DROP":
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            persist_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )
                        continue

                    # In-scope KEEP: persist brief revision first
                    brief_revision = await brief_service.persist_brief(
                        persist_conn,
                        story_id=state.story_id,
                        assignment_id=state.latest_assignment_id,
                        payload=result.brief_payload,
                    )
                    if brief_revision is None and not await cluster_repo.is_current_assignment(
                        persist_conn,
                        story_id=state.story_id,
                        assignment_id=state.latest_assignment_id,
                    ):
                        continue

                    effective_enrichment = result.enrichment
                    if (
                        state.fragment_count >= cfg.direct_analysis_min_fragments
                        and state.unique_source_count >= cfg.direct_analysis_min_unique_sources
                    ):
                        effective_enrichment = "ANALYZE"

                    if effective_enrichment == "BRIEF":
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            persist_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )
                        continue

                    # effective_enrichment == "ANALYZE"
                    analysis_retry_state = analysis_retry_states.get(
                        (state.story_id, state.latest_assignment_id)
                    )
                    if (
                        analysis_retry_state is not None
                        and analysis_retry_state.exhausted_at is not None
                    ):
                        b_stats["analysis_exhausted_skipped"] += 1
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            persist_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )
                        continue
                    if (
                        analysis_retry_state is not None
                        and analysis_retry_state.next_retry_at is not None
                        and analysis_retry_state.next_retry_at > now
                    ):
                        b_stats["analysis_backoff_skipped"] += 1
                        continue

                    min_interval_delta = dt.timedelta(seconds=cfg.analysis_min_interval_seconds)
                    if (
                        state.last_analyzed_at is not None
                        and (now - state.last_analyzed_at) < min_interval_delta
                    ):
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            persist_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )
                        continue

                    new_fragment_count = await cluster_repo.count_fragments_after_assignment(
                        persist_conn,
                        story_id=state.story_id,
                        last_assignment_id=state.last_analyzed_assignment_id,
                    )
                    if new_fragment_count < cfg.analysis_min_new_fragments:
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            persist_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )
                        continue

                    calls_last_hour = await analysis_runs_repo.count_calls_since(
                        persist_conn,
                        story_id=state.story_id,
                        since=now - dt.timedelta(hours=1),
                    )
                    if calls_last_hour >= cfg.analysis_max_calls_per_story_per_hour:
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            persist_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )
                        continue

                    if not await claim_repo.claim_rich_slot(
                        persist_conn,
                        cycle_claim,
                        max_calls=cfg.rich_analysis_max_calls_per_cycle,
                        ttl_seconds=cfg.event_processing_cycle_lease_seconds,
                    ):
                        b_stats["analysis_budget_skipped"] += 1
                        continue

                    stories_to_analyze.append(state)

            for state in stories_to_analyze:
                outcome = await analysis_service.analyze_story_outcome(
                    None,
                    state.story_id,
                    max_representative_fragments=cfg.representative_fragment_limit,
                    max_input_chars=cfg.analysis_max_input_chars,
                )
                if outcome.succeeded:
                    b_stats["analyzed"] += 1
                    async with runtime.uow.transaction() as success_conn:
                        await retry_repo.clear(
                            success_conn,
                            story_id=state.story_id,
                            latest_assignment_id=state.latest_assignment_id,
                            stage="analysis",
                        )
                    continue

                if outcome.error_kind in {"no_evidence", "story_not_found", "superseded"}:
                    async with runtime.uow.transaction() as semantic_conn:
                        await retry_repo.clear(
                            semantic_conn,
                            story_id=state.story_id,
                            latest_assignment_id=state.latest_assignment_id,
                            stage="analysis",
                        )
                        if outcome.error_kind in {"no_evidence", "story_not_found"}:
                            if await cluster_repo.is_current_assignment(
                                semantic_conn,
                                story_id=state.story_id,
                                assignment_id=state.latest_assignment_id,
                            ):
                                await cluster_repo.mark_cluster_processed_without_analysis(
                                    semantic_conn,
                                    story_id=state.story_id,
                                    assignment_id=state.latest_assignment_id,
                                )
                    continue

                b_stats["analysis_failures"] += 1
                previous = analysis_retry_states.get((state.story_id, state.latest_assignment_id))
                attempt_count = (previous.attempt_count if previous else 0) + 1
                decision = decide_retry(
                    outcome.error_kind or "other",
                    attempt_count=attempt_count,
                    max_attempts=cfg.analysis_max_attempts_per_assignment,
                    base_backoff_seconds=cfg.provider_retry_backoff_seconds,
                    max_backoff_seconds=cfg.provider_retry_backoff_max_seconds,
                    now=now,
                )
                async with runtime.uow.transaction() as failure_conn:
                    await retry_repo.record_failure(
                        failure_conn,
                        story_id=state.story_id,
                        latest_assignment_id=state.latest_assignment_id,
                        stage="analysis",
                        error_kind=outcome.error_kind or "other",
                        next_retry_at=decision.next_retry_at,
                        exhausted=decision.exhausted,
                        prompt_hash=outcome.prompt_hash,
                    )
                    if decision.exhausted:
                        await cluster_repo.mark_cluster_processed_without_analysis(
                            failure_conn,
                            story_id=state.story_id,
                            assignment_id=state.latest_assignment_id,
                        )

            async with runtime.uow.transaction() as release_conn:
                for stage_claim in stage_claims:
                    await claim_repo.release_stage(release_conn, stage_claim)

        return b_stats

    for current_edition_id in editions_to_process:
        owner_id = f"pid-{os.getpid()}-{uuid.uuid4().hex}"
        async with runtime.uow.transaction() as claim_conn:
            cycle_claim = await claim_repo.acquire_cycle(
                claim_conn,
                edition_id=current_edition_id,
                owner_id=owner_id,
                ttl_seconds=cfg.event_processing_cycle_lease_seconds,
            )
        if cycle_claim is None:
            stats["cycle_lease_skipped"] += 1
            continue

        async with runtime.uow.transaction() as conn:
            fetch_limit = (
                max(cfg.live_batch_size, len(story_ids)) if story_ids else cfg.live_batch_size
            )
            dirty_stories = await cluster_repo.list_dirty_cluster_states(
                conn,
                current_edition_id,
                limit=fetch_limit,
                story_ids=story_ids,
            )
            _slug, scope_config = await resolve_edition_scope(conn, config, current_edition_id)
            scope_hash = scope_config_hash(scope_config)

        stats["scanned"] += len(dirty_stories)
        if not dirty_stories:
            async with runtime.uow.transaction() as release_conn:
                await claim_repo.release_cycle(release_conn, cycle_claim)
            continue

        # Filter settled stories: quiet window has passed since last fragment arrived (unless force_settled)
        if force_settled:
            settled = dirty_stories
        else:
            quiet_delta = dt.timedelta(seconds=cfg.analysis_quiet_seconds)
            settled = [s for s in dirty_stories if (now - s.last_seen_at) >= quiet_delta]

        stats["settled"] += len(settled)
        if not settled:
            async with runtime.uow.transaction() as release_conn:
                await claim_repo.release_cycle(release_conn, cycle_claim)
            continue

        async with runtime.uow.transaction() as retry_conn:
            retry_states = await retry_repo.get_for_assignments(
                retry_conn,
                [(state.story_id, state.latest_assignment_id) for state in settled],
                stage="triage",
            )

        eligible: list[StoryClusterState] = []
        for state in settled:
            retry_state = retry_states.get((state.story_id, state.latest_assignment_id))
            if retry_state is not None and retry_state.exhausted_at is not None:
                stats["retry_exhausted_skipped"] += 1
                continue
            if (
                retry_state is not None
                and retry_state.next_retry_at is not None
                and retry_state.next_retry_at > now
            ):
                stats["retry_backoff_skipped"] += 1
                continue
            eligible.append(state)

        if not eligible:
            async with runtime.uow.transaction() as release_conn:
                await claim_repo.release_cycle(release_conn, cycle_claim)
            continue

        # Prepare batches and run concurrently with Semaphore(4)
        batches = [
            eligible[start : start + cfg.triage_batch_size]
            for start in range(0, len(eligible), cfg.triage_batch_size)
        ]
        batch_results = await asyncio.gather(
            *[
                _process_gate_batch(
                    b,
                    current_edition_id,
                    scope_config,
                    scope_hash,
                    cycle_claim,
                )
                for b in batches
            ]
        )

        for b_stat in batch_results:
            for k in (
                "gated",
                "triaged",
                "deferred",
                "retry_backoff_skipped",
                "retry_exhausted_skipped",
                "triage_failures",
                "analysis_failures",
                "analysis_backoff_skipped",
                "analysis_exhausted_skipped",
                "analysis_budget_skipped",
                "cycle_lease_lost",
                "stage_claim_skipped",
                "scope_local",
                "scope_direct_impact",
                "scope_out_of_scope",
                "scope_uncertain",
                "analyzed",
            ):
                stats[k] += b_stat[k]

        async with runtime.uow.transaction() as release_conn:
            durable_cycle = await claim_repo.get_cycle(release_conn, cycle_claim)
            await claim_repo.release_cycle(release_conn, cycle_claim)
        if durable_cycle is not None:
            logger.info(
                "event_first_cycle_complete",
                extra={
                    "edition_id": durable_cycle.edition_id,
                    "cycle_claim_status": "acquired",
                    "stage_claim_status": (
                        "skipped" if stats["stage_claim_skipped"] else "acquired"
                    ),
                    "rich_calls_started": durable_cycle.rich_calls_started,
                    "triage_split_calls_started": durable_cycle.triage_split_calls_started,
                    "retry_error_kind": None,
                },
            )

    logger.info(
        "event_first_coalesce_complete",
        extra={
            "edition_id": edition_id,
            "requested_story_count": len(story_ids or ()),
            "force_settled": force_settled,
            **stats,
        },
    )
    return stats


@procrastinate_app.task(queue="processing", name="coalesce_dirty_stories")
async def coalesce_dirty_stories_task(
    edition_id: int | None = None,
    force_settled: bool = False,
    story_ids: list[int] | None = None,
) -> dict[str, int]:
    """Compatibility wrapper for durable rows created by the retired task.

    New Event-First production work is dispatched through bounded revision and
    authority jobs. Existing durable ``coalesce_dirty_stories`` rows must not
    revive the old edition-wide all-in-one Gate/Analysis cycle, so they are
    converted into one bounded background authority batch. Explicit scripts
    that need a synchronous candidate drain call
    ``run_legacy_coalesce_dirty_stories`` directly.
    """
    del force_settled, story_ids
    from src.jobs.event_authority import process_background_authority_batch

    if edition_id is None:
        runtime = get_runtime()
        async with runtime.uow.transaction() as conn:
            cursor = await conn.execute("SELECT id FROM editions ORDER BY id")
            edition_ids = [int(row[0]) for row in await cursor.fetchall()]
    else:
        edition_ids = [edition_id]

    for current_edition_id in edition_ids:
        await process_background_authority_batch.func(current_edition_id)
    return {"delegated": len(edition_ids)}
