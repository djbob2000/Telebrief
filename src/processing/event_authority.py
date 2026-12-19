"""Bounded, assignment-scoped Gate authority processing.

This service deliberately stops at Gate/scope and the minimal exact-assignment
brief. Rich Analysis is optional enrichment and is dispatched by a separate
job after this service returns.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

from src.admin_alerts import notify_admins
from src.config_loader import load_config
from src.domain.event_authority import AuthorityTarget
from src.domain.event_clusters import StoryClusterState
from src.processing.authority_batching import (
    AuthorityBatchItem,
    estimate_story_input_chars,
    select_bounded_authority_items,
)
from src.processing.conversation import timeline_settings_from_config
from src.processing.edition_scope import resolve_edition_scope
from src.processing.event_brief import EventBriefService
from src.processing.event_triage import StoryGateBatchResult, StoryTriageService
from src.processing.providers import resolve_processing_provider
from src.processing.retry_policy import decide_retry
from src.repositories.event_authority import EventAuthorityRepository
from src.repositories.event_clusters import EventClusterRepository
from src.repositories.event_processing_claims import (
    EventProcessingClaimRepository,
    EventProcessingStageClaim,
)
from src.repositories.event_retries import EventProcessingRetryRepository

logger = logging.getLogger(__name__)


def singleton_recovery_fields(
    *,
    story_id: int,
    batch_result: StoryGateBatchResult,
    singleton_result: StoryGateBatchResult,
) -> dict[str, object]:
    """Diagnostic fields for one story re-sent alone after a batch (no behaviour)."""
    if story_id in batch_result.missing_story_ids:
        original_reason = "missing"
    else:
        original_reason = batch_result.invalid_reasons.get(story_id, "unknown")
    return {
        "story_id": story_id,
        "original_reason": original_reason,
        "batch_error_kind": batch_result.batch_error_kind,
        "singleton_recovered": bool(singleton_result.results),
        "singleton_error_kind": singleton_result.batch_error_kind,
    }


# A singleton recovery only needs one compact Gate decision. Keeping its output
# budget bounded prevents a malformed model response from consuming the whole
# provider timeout and exhausting the assignment on a runaway generation.
SINGLETON_RECOVERY_MAX_OUTPUT_TOKENS = 8_192


def singleton_recoverable_story_ids(
    result: StoryGateBatchResult, *, invalid_recovery_enabled: bool = True
) -> set[int]:
    """Stories worth re-sending alone: missing and invalid ones.

    A re-sent invalid story carries a note about the check that refused it
    (GATE_CORRECTION_NOTES), so it does not repeat the same request.

    With invalid recovery disabled only missing stories are re-sent alone; invalid
    stories wait for the ordinary batch retry instead.
    """
    if not invalid_recovery_enabled:
        return set(result.missing_story_ids)
    return set(result.missing_story_ids) | set(result.invalid_story_ids)


@dataclass(frozen=True)
class ClaimedAuthorityTarget:
    target: AuthorityTarget
    state: StoryClusterState
    claim: EventProcessingStageClaim


@dataclass
class AuthorityBatchStats:
    requested: int = 0
    already_satisfied: int = 0
    claimed: int = 0
    provider_batch_size: int = 0
    busy: int = 0
    triaged: int = 0
    retry_wait: int = 0
    terminal: int = 0
    provider_failures: int = 0
    # Stories left unresolved by a semantically invalid Gate answer (not a provider error).
    invalid_unresolved: int = 0
    # Degenerate Gate answers (empty, cut off, unreadable JSON) after the batch's
    # re-asks were spent. They defer the Stories without counting as provider failures.
    degenerate_envelopes: int = 0
    # Re-asks spent on degenerate answers, across the main and singleton calls.
    envelope_retries: int = 0
    # Gate call accounting: stories sent again after an earlier failure, singleton
    # re-sends, and how those ended. Diagnostics only; no behaviour depends on them.
    retry_calls: int = 0
    singleton_calls: int = 0
    # Every Gate request sent in this batch, including retries and singleton re-sends.
    gate_calls: int = 0
    recovered_after_retry: int = 0
    unresolved: int = 0
    newly_exhausted: int = 0
    # Batch shape and recovery outcome: a normal batch of one story, singleton
    # re-sends that returned a Gate result, and KEEP among stories recovered
    # after an earlier failure. Diagnostics only.
    single_story_batches: int = 0
    singleton_recovered: int = 0
    recovered_keep: int = 0
    # Earliest moment a deferred story becomes sendable again; drives re-enqueueing.
    next_retry_at: dt.datetime | None = None
    invalid_reasons: dict[str, int] = field(default_factory=dict)


def _earliest(current: dt.datetime | None, candidate: dt.datetime | None) -> dt.datetime | None:
    if candidate is None:
        return current
    if current is None or candidate < current:
        return candidate
    return current


@dataclass(frozen=True)
class AuthorityBatchResult:
    stats: AuthorityBatchStats
    enrichment_targets: tuple[AuthorityTarget, ...] = ()


class EventAuthorityService:
    """Process at most one Gate batch without holding edition coordination."""

    def __init__(
        self,
        runtime: Any,
        config: Any,
        *,
        cluster_repo: EventClusterRepository,
        authority_repo: EventAuthorityRepository,
        retry_repo: EventProcessingRetryRepository,
        claim_repo: EventProcessingClaimRepository,
        triage_service: StoryTriageService,
        brief_service: EventBriefService,
    ) -> None:
        self.runtime = runtime
        self.config = config
        self.cluster_repo = cluster_repo
        self.authority_repo = authority_repo
        self.retry_repo = retry_repo
        self.claim_repo = claim_repo
        self.triage_service = triage_service
        self.brief_service = brief_service

    @classmethod
    def from_runtime(cls, runtime: Any, config: Any | None = None) -> "EventAuthorityService":
        config = config or getattr(runtime, "config", None) or load_config()
        cfg = config.settings.event_pipeline
        provider = resolve_processing_provider(runtime, config, logger)
        cluster_repo = EventClusterRepository()
        return cls(
            runtime,
            config,
            cluster_repo=cluster_repo,
            authority_repo=EventAuthorityRepository(),
            retry_repo=EventProcessingRetryRepository(),
            claim_repo=EventProcessingClaimRepository(),
            triage_service=StoryTriageService(
                provider,
                cluster_repo=cluster_repo,
                model=config.settings.ai_model,
                uow=runtime.uow,
                max_output_tokens=cfg.triage_max_output_tokens,
                reasoning_effort=cfg.triage_reasoning_effort,
                conversation_timeline=timeline_settings_from_config(cfg),
                envelope_retries=cfg.envelope_retries,
                envelope_retry_min_seconds=float(cfg.envelope_retry_min_seconds),
            ),
            brief_service=EventBriefService(cluster_repo=cluster_repo),
        )

    async def process_batch(
        self,
        targets: Sequence[AuthorityTarget],
        *,
        mode: Literal["background", "publication"],
        coordination_scope: str = "default",
    ) -> AuthorityBatchResult:
        """Run one Gate batch."""
        publication_mode = mode == "publication"
        cfg = self.config.settings.event_pipeline
        batch = list(targets[: cfg.triage_batch_size])
        stats = AuthorityBatchStats(requested=len(batch))
        if not batch:
            return AuthorityBatchResult(stats)
        editions = {target.edition_id for target in batch}
        if len(editions) != 1:
            raise ValueError("one authority batch must contain exactly one edition")
        edition_id = next(iter(editions))
        now = dt.datetime.now(dt.timezone.utc)
        owner_id = f"authority-{os.getpid()}-{uuid.uuid4().hex}"

        async with self.runtime.uow.transaction() as conn:
            retry_states = await self.retry_repo.get_for_assignments(
                conn,
                [(target.story_id, target.assignment_id) for target in batch],
                stage="triage",
            )
        processable: list[AuthorityTarget] = []
        for target in batch:
            retry = retry_states.get((target.story_id, target.assignment_id))
            if retry is not None and retry.exhausted_at is not None:
                stats.terminal += 1
                continue
            if retry is not None and retry.next_retry_at is not None and retry.next_retry_at > now:
                stats.retry_wait += 1
                stats.next_retry_at = _earliest(stats.next_retry_at, retry.next_retry_at)
                continue
            processable.append(target)
        if not processable:
            return AuthorityBatchResult(stats)

        claimed: list[ClaimedAuthorityTarget] = []
        async with self.runtime.uow.transaction() as conn:
            cycle = await self.claim_repo.acquire_cycle(
                conn,
                edition_id=edition_id,
                owner_id=owner_id,
                ttl_seconds=cfg.authority_coordination_lease_seconds,
                scope_key=coordination_scope,
            )
            if cycle is None:
                stats.busy += len(processable)
                return AuthorityBatchResult(stats)
            try:
                for target in processable:
                    state = await self.cluster_repo.get_cluster_state(conn, target.story_id)
                    if state is None:
                        continue
                    claim = await self.claim_repo.try_claim_stage(
                        conn,
                        story_id=target.story_id,
                        latest_assignment_id=target.assignment_id,
                        stage="triage",
                        owner_id=owner_id,
                        ttl_seconds=cfg.event_processing_stage_lease_seconds,
                    )
                    if claim is None:
                        stats.busy += 1
                        continue
                    claimed.append(ClaimedAuthorityTarget(target, state, claim))
                    stats.claimed += 1
            finally:
                await self.claim_repo.release_cycle(conn, cycle)

        if not claimed:
            return AuthorityBatchResult(stats)

        try:
            async with self.runtime.uow.transaction() as conn:
                snapshot_at = next(
                    (target.snapshot_at for target in batch if target.snapshot_at is not None),
                    dt.datetime.now(dt.timezone.utc),
                )
                unsatisfied = await self.authority_repo.filter_unsatisfied_targets(
                    conn,
                    targets=[item.target for item in claimed],
                    snapshot_at=snapshot_at,
                )
            unsatisfied_keys = {(target.story_id, target.assignment_id) for target in unsatisfied}
            already_satisfied = [
                item
                for item in claimed
                if (item.target.story_id, item.target.assignment_id) not in unsatisfied_keys
            ]
            stats.already_satisfied += len(already_satisfied)
            if already_satisfied:
                async with self.runtime.uow.transaction() as conn:
                    for item in already_satisfied:
                        await self.claim_repo.release_stage(conn, item.claim)
            claimed = [item for item in claimed if item not in already_satisfied]
            if not claimed:
                return AuthorityBatchResult(stats)

            authority_items = [
                AuthorityBatchItem(
                    story_id=item.target.story_id,
                    estimated_input_chars=estimate_story_input_chars(
                        getattr(item.state, "fragment_count", 1),
                        excerpt_chars=cfg.triage_excerpt_chars,
                    ),
                )
                for item in claimed
            ]
            max_input_chars = getattr(cfg, "triage_max_input_chars", 48_000)
            _admitted_items, overflow_items = select_bounded_authority_items(
                authority_items,
                max_items=cfg.triage_batch_size,
                max_input_chars=max_input_chars,
            )
            if overflow_items:
                overflow_story_ids = {i.story_id for i in overflow_items}
                overflow_claimed = [
                    item for item in claimed if item.target.story_id in overflow_story_ids
                ]
                if overflow_claimed:
                    async with self.runtime.uow.transaction() as conn:
                        for item in overflow_claimed:
                            await self.claim_repo.release_stage(conn, item.claim)
                claimed = [
                    item for item in claimed if item.target.story_id not in overflow_story_ids
                ]

            stats.provider_batch_size = len(claimed)
            if len(claimed) == 1:
                stats.single_story_batches += 1
            if not claimed:
                return AuthorityBatchResult(stats)
            stats.retry_calls = sum(
                1
                for item in claimed
                if retry_states.get((item.target.story_id, item.target.assignment_id)) is not None
            )

            async with self.runtime.uow.transaction() as conn:
                _slug, scope_config = await resolve_edition_scope(conn, self.config, edition_id)
            assignment_map = {item.target.story_id: item.target.assignment_id for item in claimed}
            claim_map = {
                (item.target.story_id, item.target.assignment_id): item.claim for item in claimed
            }

            async def decision_fence(write_conn: Any, story_id: int, assignment_id: int) -> bool:
                claim = claim_map.get((story_id, assignment_id))
                return claim is not None and await self.claim_repo.lock_stage_claim_if_live(
                    write_conn, claim
                )

            async def before_decision_persist(
                write_conn: Any, result: Any, assignment_id: int
            ) -> None:
                if result.retention == "KEEP":
                    await self.brief_service.persist_brief(
                        write_conn,
                        story_id=result.story_id,
                        assignment_id=assignment_id,
                        payload=result.brief_payload,
                        exact_assignment=True,
                        merge_existing_analysis=not publication_mode,
                    )

            heartbeat_stop = asyncio.Event()

            async def renew_claims() -> None:
                interval = max(1.0, cfg.event_processing_stage_lease_seconds / 3)
                while True:
                    try:
                        await asyncio.wait_for(heartbeat_stop.wait(), timeout=interval)
                        return
                    except asyncio.TimeoutError:
                        async with self.runtime.uow.transaction() as heartbeat_conn:
                            for item in claimed:
                                await self.claim_repo.renew_stage(
                                    heartbeat_conn,
                                    item.claim,
                                    ttl_seconds=cfg.event_processing_stage_lease_seconds,
                                )

            heartbeat_task = asyncio.create_task(renew_claims())
            try:
                loop = asyncio.get_running_loop()
                provider_deadline = loop.time() + cfg.authority_provider_timeout_seconds

                def remaining_provider_time() -> float:
                    return float(provider_deadline - loop.time())

                stats.gate_calls += 1
                try:
                    result = await asyncio.wait_for(
                        self.triage_service.triage_stories_batch(
                            None,
                            [item.state for item in claimed],
                            edition_id=edition_id,
                            scope_config=scope_config,
                            scope_hash=batch[0].scope_config_hash,
                            excerpt_chars=cfg.triage_excerpt_chars,
                            min_ignore_confidence=cfg.triage_min_ignore_confidence,
                            assignment_id_by_story=assignment_map,
                            source_cutoff_at=next(
                                (
                                    target.source_cutoff_at
                                    for target in (item.target for item in claimed)
                                    if target.source_cutoff_at is not None
                                ),
                                None,
                            ),
                            decision_fence=decision_fence,
                            before_decision_persist=before_decision_persist,
                            max_input_chars=max_input_chars,
                            remaining_seconds=remaining_provider_time,
                        ),
                        timeout=max(0.0, remaining_provider_time()),
                    )
                except asyncio.TimeoutError:
                    result = StoryGateBatchResult(
                        results=(),
                        deferred_story_ids=tuple(item.target.story_id for item in claimed),
                        batch_error_kind="timeout",
                    )

                stats.triaged += len(result.results)
                stats.envelope_retries += result.envelope_retries
                for reason in result.invalid_reasons.values():
                    stats.invalid_reasons[reason] = stats.invalid_reasons.get(reason, 0) + 1
                result_by_id = {gate.story_id: gate for gate in result.results}
                fence_lost = set(result.fence_lost_story_ids)
                deferred = set(result.deferred_story_ids) - fence_lost
                recoverable = (
                    singleton_recoverable_story_ids(
                        result,
                        invalid_recovery_enabled=cfg.triage_singleton_recovery_enabled,
                    )
                    - fence_lost
                )

                singleton_failures: dict[int, StoryGateBatchResult] = {}
                recoverable_targets = [
                    item for item in claimed if item.target.story_id in recoverable
                ]
                extra_calls_budget = cfg.triage_split_max_extra_calls_per_cycle
                for item in recoverable_targets:
                    if extra_calls_budget <= 0:
                        break
                    remaining = remaining_provider_time()
                    if remaining <= 0:
                        break
                    extra_calls_budget -= 1
                    stats.singleton_calls += 1
                    stats.gate_calls += 1
                    try:
                        singleton_result = await asyncio.wait_for(
                            self.triage_service.triage_stories_batch(
                                None,
                                [item.state],
                                edition_id=edition_id,
                                scope_config=scope_config,
                                scope_hash=batch[0].scope_config_hash,
                                excerpt_chars=cfg.triage_excerpt_chars,
                                min_ignore_confidence=cfg.triage_min_ignore_confidence,
                                assignment_id_by_story={
                                    item.target.story_id: item.target.assignment_id
                                },
                                source_cutoff_at=item.target.source_cutoff_at,
                                decision_fence=decision_fence,
                                before_decision_persist=before_decision_persist,
                                max_output_tokens=min(
                                    cfg.triage_max_output_tokens,
                                    SINGLETON_RECOVERY_MAX_OUTPUT_TOKENS,
                                ),
                                max_input_chars=max_input_chars,
                                remaining_seconds=remaining_provider_time,
                                refused_reason=result.invalid_reasons.get(item.target.story_id),
                            ),
                            timeout=max(0.0, remaining),
                        )
                    except asyncio.TimeoutError:
                        singleton_result = StoryGateBatchResult(
                            results=(),
                            deferred_story_ids=(item.target.story_id,),
                            batch_error_kind="timeout",
                        )

                    stats.envelope_retries += singleton_result.envelope_retries
                    logger.info(
                        "authority_singleton_recovery",
                        extra=singleton_recovery_fields(
                            story_id=item.target.story_id,
                            batch_result=result,
                            singleton_result=singleton_result,
                        ),
                    )
                    if singleton_result.results:
                        recovered_gate = singleton_result.results[0]
                        result_by_id[recovered_gate.story_id] = recovered_gate
                        deferred.discard(recovered_gate.story_id)
                        recoverable.discard(recovered_gate.story_id)
                        stats.triaged += 1
                        stats.singleton_recovered += 1
                    elif singleton_result.fence_lost_story_ids:
                        for fid in singleton_result.fence_lost_story_ids:
                            fence_lost.add(fid)
                            deferred.discard(fid)
                            recoverable.discard(fid)
                    else:
                        recoverable.discard(item.target.story_id)
                        singleton_failures[item.target.story_id] = singleton_result
            finally:
                heartbeat_stop.set()
                await heartbeat_task

            envelope_exhausted = 0
            durable_failure_ids = deferred - recoverable
            stats.unresolved = len(durable_failure_ids)
            if durable_failure_ids:
                async with self.runtime.uow.transaction() as conn:
                    for item in claimed:
                        if item.target.story_id not in durable_failure_ids:
                            continue
                        previous = retry_states.get(
                            (item.target.story_id, item.target.assignment_id)
                        )
                        failure_res = singleton_failures.get(item.target.story_id)
                        error_kind = (
                            (failure_res.batch_error_kind if failure_res else None)
                            or result.batch_error_kind
                            or "other"
                        )
                        if result.batch_error_kind is not None or singleton_failures:
                            # A semantic Gate refusal (invalid_response) is not a provider
                            # failure: it must not stop the background chain. Real provider
                            # errors (timeout, quota, server, ...) keep stopping it.
                            if error_kind == "invalid_response":
                                stats.invalid_unresolved += 1
                            elif error_kind == "degenerate_envelope":
                                stats.degenerate_envelopes += 1
                            else:
                                stats.provider_failures += 1
                        prompt_hash = (
                            failure_res.prompt_hash if failure_res else None
                        ) or result.prompt_hash
                        retry_decision = decide_retry(
                            error_kind,
                            attempt_count=(previous.attempt_count if previous else 0) + 1,
                            max_attempts=cfg.triage_max_attempts_per_assignment,
                            base_backoff_seconds=cfg.provider_retry_backoff_seconds,
                            max_backoff_seconds=cfg.provider_retry_backoff_max_seconds,
                            degenerate_max_attempts=cfg.degenerate_max_attempts,
                            now=now,
                        )
                        if retry_decision.exhausted:
                            stats.newly_exhausted += 1
                            envelope_exhausted += error_kind == "degenerate_envelope"
                        else:
                            stats.next_retry_at = _earliest(
                                stats.next_retry_at, retry_decision.next_retry_at
                            )
                        await self.retry_repo.record_failure(
                            conn,
                            story_id=item.target.story_id,
                            latest_assignment_id=item.target.assignment_id,
                            stage="triage",
                            error_kind=error_kind,
                            next_retry_at=retry_decision.next_retry_at,
                            exhausted=retry_decision.exhausted,
                            prompt_hash=prompt_hash,
                        )

            if envelope_exhausted:
                notify_admins(
                    f"Gate: {envelope_exhausted} сюжетов остались без оценки: модели "
                    f"{cfg.degenerate_max_attempts} циклов подряд не дали пригодного ответа.",
                    dedupe_key="gate-envelope-exhausted",
                )

            enrichment: list[AuthorityTarget] = []
            async with self.runtime.uow.transaction() as conn:
                for item in claimed:
                    if item.target.story_id in deferred or item.target.story_id in fence_lost:
                        continue
                    gate = result_by_id.get(item.target.story_id)
                    if gate is None:
                        continue
                    if (item.target.story_id, item.target.assignment_id) in retry_states:
                        stats.recovered_after_retry += 1
                        if gate.retention == "KEEP":
                            stats.recovered_keep += 1
                    await self.retry_repo.clear(
                        conn,
                        story_id=item.target.story_id,
                        latest_assignment_id=item.target.assignment_id,
                        stage="triage",
                    )
                    if gate.scope in {"OUT_OF_SCOPE", "UNCERTAIN"} or gate.retention == "DROP":
                        await self.cluster_repo.mark_cluster_processed_without_analysis(
                            conn,
                            story_id=item.target.story_id,
                            assignment_id=item.target.assignment_id,
                        )
                    elif gate.enrichment == "ANALYZE":
                        enrichment.append(item.target)
                    else:
                        await self.cluster_repo.mark_cluster_processed_without_analysis(
                            conn,
                            story_id=item.target.story_id,
                            assignment_id=item.target.assignment_id,
                        )
            return AuthorityBatchResult(stats, tuple(enrichment))
        finally:
            async with self.runtime.uow.transaction() as conn:
                for item in claimed:
                    await self.claim_repo.release_stage(conn, item.claim)
