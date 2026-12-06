"""Persistence repository for publication runs, frozen snapshots, publications, and deliveries."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

import psycopg
from psycopg.types.json import Jsonb

from src.domain.event_authority import AuthorityTarget
from src.publication.errors import IdempotencyConflictError
from src.publication.models import (
    DeliveryDestination,
    EditorialSelectionPolicyVersion,
    EligibilityPolicyVersion,
    Publication,
    PublicationCandidate,
    PublicationDelivery,
    PublicationDeliveryAttempt,
    PublicationDeliveryPayload,
    PublicationGenerationAttempt,
    PublicationInput,
    PublicationPolicySet,
    PublicationRun,
    PublicationSelectionDecision,
    WriterPolicyVersion,
)
from src.publication.publication_window import (
    DEFAULT_LOOKBACK_HOURS,
    PublicationWindowSpec,
    build_window_spec,
    window_spec_from_metadata,
    window_spec_to_metadata,
)

logger = logging.getLogger(__name__)

_PolicyT = TypeVar("_PolicyT")


class PublicationPolicyRepository:
    """Repository for eligibility, selection, and writer policy versions."""

    async def get_or_create_eligibility_policy(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        config_hash: str,
        prompt_version: str,
        config: dict[str, Any] | None = None,
    ) -> EligibilityPolicyVersion:
        return await self._get_or_create_policy(
            conn,
            table="eligibility_policy_versions",
            edition_id=edition_id,
            config_hash=config_hash,
            prompt_version=prompt_version,
            config=config,
            from_row=EligibilityPolicyVersion.from_row,
        )

    async def get_eligibility_policy_by_id(
        self,
        conn: psycopg.AsyncConnection,
        policy_id: int,
    ) -> EligibilityPolicyVersion | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, version, config_hash, prompt_version, config, created_at
            FROM eligibility_policy_versions
            WHERE id = %s
            """,
            (policy_id,),
        )
        row = await cursor.fetchone()
        return EligibilityPolicyVersion.from_row(row) if row is not None else None

    async def get_or_create_selection_policy(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        config_hash: str,
        prompt_version: str,
        config: dict[str, Any] | None = None,
    ) -> EditorialSelectionPolicyVersion:
        return await self._get_or_create_policy(
            conn,
            table="editorial_selection_policy_versions",
            edition_id=edition_id,
            config_hash=config_hash,
            prompt_version=prompt_version,
            config=config,
            from_row=EditorialSelectionPolicyVersion.from_row,
        )

    async def get_or_create_writer_policy(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        config_hash: str,
        prompt_version: str,
        config: dict[str, Any] | None = None,
    ) -> WriterPolicyVersion:
        return await self._get_or_create_policy(
            conn,
            table="writer_policy_versions",
            edition_id=edition_id,
            config_hash=config_hash,
            prompt_version=prompt_version,
            config=config,
            from_row=WriterPolicyVersion.from_row,
        )

    async def get_selection_policy_by_id(
        self,
        conn: psycopg.AsyncConnection,
        policy_id: int,
    ) -> EditorialSelectionPolicyVersion | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, version, config_hash, prompt_version, config, created_at
            FROM editorial_selection_policy_versions
            WHERE id = %s
            """,
            (policy_id,),
        )
        row = await cursor.fetchone()
        return EditorialSelectionPolicyVersion.from_row(row) if row is not None else None

    async def get_writer_policy_by_id(
        self,
        conn: psycopg.AsyncConnection,
        policy_id: int,
    ) -> WriterPolicyVersion | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, version, config_hash, prompt_version, config, created_at
            FROM writer_policy_versions
            WHERE id = %s
            """,
            (policy_id,),
        )
        row = await cursor.fetchone()
        return WriterPolicyVersion.from_row(row) if row is not None else None

    async def _get_or_create_policy(
        self,
        conn: psycopg.AsyncConnection,
        *,
        table: str,
        edition_id: int,
        config_hash: str,
        prompt_version: str,
        config: dict[str, Any] | None = None,
        from_row: Callable[[Any], _PolicyT],
    ) -> _PolicyT:
        """Shared get-or-create for the per-edition policy tables.

        A concurrent creator can win the INSERT race; the UniqueViolation is
        answered by re-reading and converging on its row (duplicate policies
        are harmless), bounded by a small retry budget.
        """
        if table not in (
            "eligibility_policy_versions",
            "editorial_selection_policy_versions",
            "writer_policy_versions",
        ):
            raise ValueError(f"unsupported policy table {table!r}")
        select_sql = f"""
            SELECT id, edition_id, version, config_hash, prompt_version, config, created_at
            FROM {table}
            WHERE edition_id = %s AND config_hash = %s AND prompt_version = %s
            ORDER BY version DESC LIMIT 1
        """  # noqa: S608 — table is allowlisted above; values are bound params
        for _ in range(3):
            cursor = await conn.execute(select_sql, (edition_id, config_hash, prompt_version))
            row = await cursor.fetchone()
            if row is not None:
                return from_row(row)

            cursor = await conn.execute(
                f"SELECT COALESCE(MAX(version), 0) + 1 FROM {table} WHERE edition_id = %s",  # noqa: S608
                (edition_id,),
            )
            ver_row = await cursor.fetchone()
            next_ver = ver_row[0] if ver_row is not None else 1

            try:
                insert_sql = f"""
                    INSERT INTO {table} (edition_id, version, config_hash, prompt_version, config)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id, edition_id, version, config_hash, prompt_version, config, created_at
                    """  # noqa: S608 — table is allowlisted above; values are bound params
                cursor = await conn.execute(
                    insert_sql,
                    (
                        edition_id,
                        next_ver,
                        config_hash,
                        prompt_version,
                        Jsonb(config or {}),
                    ),
                )
                res_row = await cursor.fetchone()
                if res_row is None:
                    raise RuntimeError(f"Failed to insert {table} row")
                return from_row(res_row)
            except psycopg.errors.UniqueViolation:
                continue
        raise RuntimeError(f"could not resolve current policy in {table} after race retries")


def _event_authority_candidate_sql() -> str:
    return """
    WITH event_story_activity_in_window AS (
        SELECT DISTINCT sf.story_id
        FROM story_fragments sf
        JOIN source_fragments f
          ON f.id = sf.fragment_id
        JOIN source_item_revisions sir
          ON sir.id = f.source_item_revision_id
        JOIN source_items si
          ON si.id = sir.source_item_id
        JOIN sources src
          ON src.id = si.source_id
        JOIN stories s
          ON s.id = sf.story_id
        WHERE s.edition_id = %(edition_id)s
          AND s.knowledge_source = 'event_first'
          AND sf.assigned_at <= %(snapshot_at)s
          AND COALESCE(si.published_at, si.first_collected_at, f.created_at)
              BETWEEN %(window_start)s AND %(source_cutoff_at)s
          AND (
              cardinality(%(excluded_platforms)s::text[]) = 0
              OR src.platform <> ALL(%(excluded_platforms)s::text[])
          )
    ),
    event_assignments_at_cutoff AS (
        SELECT DISTINCT ON (sf.story_id)
            sf.story_id,
            sf.id AS cutoff_assignment_id
        FROM story_fragments sf
        JOIN source_fragments f
          ON f.id = sf.fragment_id
        JOIN source_item_revisions sir
          ON sir.id = f.source_item_revision_id
        JOIN source_items si
          ON si.id = sir.source_item_id
        JOIN event_story_activity_in_window active
          ON active.story_id = sf.story_id
        WHERE sf.assigned_at <= %(snapshot_at)s
          AND COALESCE(si.published_at, si.first_collected_at, f.created_at)
              <= %(source_cutoff_at)s
        ORDER BY sf.story_id, sf.assigned_at DESC, sf.id DESC
    )
    """


def _candidate_universe_sql() -> str:
    return """
    WITH event_assignments_at_cutoff AS (
        SELECT DISTINCT ON (sf.story_id)
            sf.story_id,
            sf.id AS cutoff_assignment_id
        FROM story_fragments sf
        JOIN source_fragments f ON f.id = sf.fragment_id
        JOIN source_item_revisions sir ON sir.id = f.source_item_revision_id
        JOIN source_items si ON si.id = sir.source_item_id
        WHERE sf.assigned_at <= %(snapshot_at)s
          AND COALESCE(si.published_at, si.first_collected_at, f.created_at)
              <= %(source_cutoff_at)s
        ORDER BY sf.story_id, sf.assigned_at DESC, sf.id DESC
    ),
    -- Pre-aggregate fragment timestamps up to the snapshot cutoff once for all stories.
    -- Used for last_activity_at on event_first stories (which carry no story_claims).
    -- Without this, those stories have last_activity_at = NULL, causing ordering by
    -- story_id ASC and always elevating the oldest story to lead.
    story_fragment_cutoff_times AS (
        SELECT
            sf.story_id,
            MAX(COALESCE(si.published_at, si.first_collected_at, f.created_at)) AS max_fragment_time
        FROM story_fragments sf
        JOIN source_fragments f ON f.id = sf.fragment_id
        JOIN source_item_revisions sir ON sir.id = f.source_item_revision_id
        JOIN source_items si ON si.id = sir.source_item_id
        JOIN sources src ON src.id = si.source_id
        WHERE sf.assigned_at <= %(snapshot_at)s
          AND COALESCE(si.published_at, si.first_collected_at, f.created_at)
              <= %(source_cutoff_at)s
          AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src.platform <> ALL(%(excluded_platforms)s::text[]))
        GROUP BY sf.story_id
    ),
    -- Pre-aggregate in-window fragment counts once for all stories.
    -- Replaces a correlated COUNT subquery per row for new_fragment_count,
    -- and a correlated EXISTS per row for has_recent_fragment.
    story_window_fragment_counts AS (
        SELECT
            sf.story_id,
            count(DISTINCT sf.fragment_id) AS window_fragment_count
        FROM story_fragments sf
        JOIN source_fragments f ON f.id = sf.fragment_id
        JOIN source_item_revisions sir ON sir.id = f.source_item_revision_id
        JOIN source_items si ON si.id = sir.source_item_id
        JOIN sources src ON src.id = si.source_id
        WHERE sf.assigned_at >= %(window_start)s
          AND sf.assigned_at <= %(snapshot_at)s
          AND COALESCE(si.published_at, si.first_collected_at, f.created_at)
              BETWEEN %(window_start)s AND %(source_cutoff_at)s
          AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src.platform <> ALL(%(excluded_platforms)s::text[]))
        GROUP BY sf.story_id
    ),
    latest_revs AS (
        SELECT DISTINCT ON (sr.story_id)
            sr.story_id,
            sr.id AS story_revision_id,
            sr.revision_no,
            sr.current_state,
            sr.semantic_text,
            sr.reason,
            sr.created_at AS revision_created_at,
            sr.event_payload
        FROM story_revisions sr
        JOIN stories s ON s.id = sr.story_id
        LEFT JOIN event_assignments_at_cutoff ea ON ea.story_id = sr.story_id
        WHERE s.edition_id = %(edition_id)s
          AND sr.created_at <= %(snapshot_at)s
          AND (
              s.knowledge_source <> 'event_first'
              OR NOT EXISTS (
                  SELECT 1
                  FROM story_revisions tagged
                  WHERE tagged.story_id = sr.story_id
                    AND tagged.event_assignment_id IS NOT NULL
                    AND tagged.created_at <= %(snapshot_at)s
              )
              OR sr.event_assignment_id = ea.cutoff_assignment_id
          )
        ORDER BY sr.story_id, sr.revision_no DESC, sr.created_at DESC
    ),
    story_activity AS (
        SELECT
            lr.story_id,
            lr.story_revision_id,
            lr.revision_no,
            lr.current_state,
            lr.semantic_text,
            lr.reason,
            lr.revision_created_at,
            lr.event_payload,
            s.created_at AS story_created_at,
            s.knowledge_source,
            COALESCE(
                (
                    SELECT count(DISTINCT sc.claim_id)
                    FROM story_claims sc
                    JOIN claims c ON c.id = sc.claim_id
                    JOIN source_item_revisions sir ON sir.id = c.source_item_revision_id
                    JOIN source_items si ON si.id = sir.source_item_id
                    JOIN sources src ON src.id = si.source_id
                    WHERE sc.story_id = lr.story_id
                      AND sc.attached_at <= %(snapshot_at)s
                      AND c.created_at <= %(snapshot_at)s
                      AND COALESCE(si.published_at, si.first_collected_at, c.created_at)
                          <= %(source_cutoff_at)s
                      AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src.platform <> ALL(%(excluded_platforms)s::text[]))
                ),
                0
            ) AS claim_count,
            COALESCE(
                (
                    SELECT count(DISTINCT sc.claim_id)
                    FROM story_claims sc
                    JOIN claims c ON c.id = sc.claim_id
                    JOIN source_item_revisions sir ON sir.id = c.source_item_revision_id
                    JOIN source_items si ON si.id = sir.source_item_id
                    JOIN sources src ON src.id = si.source_id
                    WHERE sc.story_id = lr.story_id
                      AND sc.attached_at >= %(window_start)s
                      AND sc.attached_at <= %(snapshot_at)s
                      AND c.created_at <= %(snapshot_at)s
                      AND COALESCE(si.published_at, si.first_collected_at, c.created_at)
                          BETWEEN %(window_start)s AND %(source_cutoff_at)s
                      AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src.platform <> ALL(%(excluded_platforms)s::text[]))
                ),
                0
            ) AS new_claims_count,
            COALESCE(
                (
                    SELECT count(DISTINCT sir.source_item_id)
                    FROM story_claims sc
                    JOIN claims c ON c.id = sc.claim_id
                    JOIN source_item_revisions sir ON sir.id = c.source_item_revision_id
                    JOIN source_items si ON si.id = sir.source_item_id
                    JOIN sources src ON src.id = si.source_id
                    WHERE sc.story_id = lr.story_id
                      AND sc.attached_at <= %(snapshot_at)s
                      AND c.created_at <= %(snapshot_at)s
                      AND COALESCE(si.published_at, si.first_collected_at, c.created_at)
                          <= %(source_cutoff_at)s
                      AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src.platform <> ALL(%(excluded_platforms)s::text[]))
                ),
                0
            ) AS source_count,
            COALESCE(
                (
                    SELECT MAX(COALESCE(si.published_at, si.first_collected_at))
                    FROM story_claims sc
                    JOIN claims c ON c.id = sc.claim_id
                    JOIN source_item_revisions sir ON sir.id = c.source_item_revision_id
                    JOIN source_items si ON si.id = sir.source_item_id
                    JOIN sources src ON src.id = si.source_id
                    WHERE sc.story_id = lr.story_id
                      AND sc.attached_at <= %(snapshot_at)s
                      AND c.created_at <= %(snapshot_at)s
                      AND COALESCE(si.published_at, si.first_collected_at, c.created_at)
                          <= %(source_cutoff_at)s
                      AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src.platform <> ALL(%(excluded_platforms)s::text[]))
                ),
                NULL
            ) AS newest_source_published_at,
            (
                SELECT si.metadata->>'temporal_fidelity'
                FROM story_claims sc
                JOIN claims c ON c.id = sc.claim_id
                JOIN source_item_revisions sir ON sir.id = c.source_item_revision_id
                JOIN source_items si ON si.id = sir.source_item_id
                JOIN sources src ON src.id = si.source_id
                WHERE sc.story_id = lr.story_id
                  AND sc.attached_at <= %(snapshot_at)s
                  AND c.created_at <= %(snapshot_at)s
                  AND COALESCE(si.published_at, si.first_collected_at, c.created_at)
                      <= %(source_cutoff_at)s
                  AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src.platform <> ALL(%(excluded_platforms)s::text[]))
                ORDER BY COALESCE(si.published_at, si.first_collected_at) DESC NULLS LAST
                LIMIT 1
            ) AS newest_source_temporal_fidelity,
            -- last_activity_at: GREATEST of all activity signals.
            -- sfct.max_fragment_time is essential for event_first stories (no story_claims).
            -- Using GREATEST() instead of nested SELECT MAX(UNION ALL) lets PostgreSQL
            -- optimize each branch independently.
            GREATEST(
                CASE
                    WHEN cardinality(%(excluded_platforms)s::text[]) = 0
                     AND lr.reason NOT IN (
                         'event_gate_v2_brief',
                         'event_analysis_v6',
                         'event_gate_v2_brief_merge',
                         'reanalysis',
                         'backfill'
                     )
                     AND lr.reason NOT LIKE 'event_%%'
                    THEN lr.revision_created_at
                END,
                (
                    SELECT MAX(sc.attached_at)
                    FROM story_claims sc
                    JOIN claims c ON c.id = sc.claim_id
                    JOIN source_item_revisions sir ON sir.id = c.source_item_revision_id
                    JOIN source_items si ON si.id = sir.source_item_id
                    JOIN sources src ON src.id = si.source_id
                    WHERE sc.story_id = lr.story_id
                      AND sc.attached_at <= %(snapshot_at)s
                      AND c.created_at <= %(snapshot_at)s
                      AND COALESCE(si.published_at, si.first_collected_at, c.created_at)
                          <= %(source_cutoff_at)s
                      AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src.platform <> ALL(%(excluded_platforms)s::text[]))
                ),
                (
                    SELECT MAX(sse.observed_at)
                    FROM story_state_events sse
                    WHERE sse.story_id = lr.story_id
                      AND sse.observed_at <= %(snapshot_at)s
                      AND sse.observed_at <= %(source_cutoff_at)s
                ),
                sfct.max_fragment_time
            ) AS last_activity_at,
            (
                cardinality(%(excluded_platforms)s::text[]) = 0
                AND EXISTS (
                    SELECT 1
                    FROM story_revisions sr2
                    WHERE sr2.story_id = lr.story_id
                      AND sr2.created_at >= %(window_start)s
                      AND sr2.created_at <= %(snapshot_at)s
                      AND sr2.reason NOT IN (
                          'event_gate_v2_brief',
                          'event_analysis_v6',
                          'event_gate_v2_brief_merge',
                          'reanalysis',
                          'backfill'
                      )
                      AND sr2.reason NOT LIKE 'event_%%'
                )
            ) AS has_recent_revision,
            -- has_recent_fragment: derived from pre-aggregated CTE, no per-row EXISTS scan
            (COALESCE(swfc.window_fragment_count, 0) > 0) AS has_recent_fragment,
            EXISTS (
                SELECT 1
                FROM story_claims sc2
                JOIN claims c2 ON c2.id = sc2.claim_id
                JOIN source_item_revisions sir2 ON sir2.id = c2.source_item_revision_id
                JOIN source_items si2 ON si2.id = sir2.source_item_id
                JOIN sources src2 ON src2.id = si2.source_id
                WHERE sc2.story_id = lr.story_id
                  AND sc2.attached_at >= %(window_start)s
                  AND sc2.attached_at <= %(snapshot_at)s
                  AND c2.created_at <= %(snapshot_at)s
                  AND COALESCE(si2.published_at, si2.first_collected_at, c2.created_at)
                      BETWEEN %(window_start)s AND %(source_cutoff_at)s
                  AND (cardinality(%(excluded_platforms)s::text[]) = 0 OR src2.platform <> ALL(%(excluded_platforms)s::text[]))
            ) AS has_recent_claim,
            EXISTS (
                SELECT 1
                FROM story_state_events sse2
                WHERE sse2.story_id = lr.story_id
                  AND sse2.observed_at >= %(window_start)s
                  AND sse2.observed_at <= %(snapshot_at)s
                  AND sse2.observed_at <= %(source_cutoff_at)s
            ) AS has_recent_event,
            -- new_fragment_count: from pre-aggregated CTE, replaces correlated COUNT subquery
            COALESCE(swfc.window_fragment_count, 0) AS new_fragment_count
        FROM latest_revs lr
        JOIN stories s ON s.id = lr.story_id
        LEFT JOIN story_fragment_cutoff_times sfct ON sfct.story_id = lr.story_id
        LEFT JOIN story_window_fragment_counts swfc ON swfc.story_id = lr.story_id
        WHERE lr.current_state NOT IN ('invalid', 'archived', 'rejected')
          AND COALESCE(
              (
                  SELECT sse.type
                  FROM story_state_events sse
                  WHERE sse.story_id = lr.story_id
                    AND sse.observed_at <= %(snapshot_at)s
                  ORDER BY sse.observed_at DESC, sse.id DESC
                  LIMIT 1
              ), 'active'
          ) <> 'archived'
    ),
    candidate_universe AS (
        SELECT *
        FROM story_activity
        WHERE (claim_count > 0 OR knowledge_source = 'event_first')
          AND (
              has_recent_fragment
              OR has_recent_revision
              OR has_recent_claim
              OR has_recent_event
              OR (story_created_at >= %(window_start)s AND story_created_at <= %(snapshot_at)s)
          )
          AND (
              event_payload IS NULL
              OR event_payload->>'publishability' IS NULL
              OR event_payload->>'publishability' IN ('news', 'brief')
          )
    )
    """


class PublicationRepository:
    """Repository for publication runs, candidates, inputs, attempts, and publications."""

    @staticmethod
    def _verify_existing_run_contract(
        existing: PublicationRun,
        *,
        request_key: str,
        edition_id: int,
        publication_type: str,
        snapshot_at: dt.datetime,
        source_cutoff_at: dt.datetime,
        eligibility_id: int,
        selection_id: int,
        writer_id: int,
    ) -> None:
        expected = {
            "edition_id": edition_id,
            "publication_type": publication_type,
            "snapshot_at": snapshot_at,
            "source_cutoff_at": source_cutoff_at,
            "eligibility_policy_id": eligibility_id,
            "selection_policy_id": selection_id,
            "writer_policy_id": writer_id,
        }
        actual = {
            "edition_id": existing.edition_id,
            "publication_type": existing.publication_type,
            "snapshot_at": existing.snapshot_at,
            "source_cutoff_at": existing.source_cutoff_at,
            "eligibility_policy_id": existing.eligibility_policy_id,
            "selection_policy_id": existing.selection_policy_id,
            "writer_policy_id": existing.writer_policy_id,
        }
        mismatches = [
            f"{field}: existing={actual[field]!r}, requested={value!r}"
            for field, value in expected.items()
            if actual[field] != value
        ]
        if mismatches:
            raise IdempotencyConflictError(
                f"request_key {request_key!r} already belongs to a different "
                f"publication run contract ({'; '.join(mismatches)})"
            )

    async def get_or_create_run(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        publication_type: str,
        request_key: str,
        snapshot_at: dt.datetime,
        policy_ids: PublicationPolicySet | tuple[int, int, int],
        source_cutoff_at: dt.datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> PublicationRun:
        if isinstance(policy_ids, PublicationPolicySet):
            eligibility_id = policy_ids.eligibility_policy_id
            selection_id = policy_ids.selection_policy_id
            writer_id = policy_ids.writer_policy_id
        else:
            eligibility_id, selection_id, writer_id = policy_ids

        cursor = await conn.execute(
            """
            SELECT id, edition_id, publication_type, request_key, snapshot_at,
                   source_cutoff_at, eligibility_policy_id, selection_policy_id,
                   writer_policy_id, status, error_kind, metadata, created_at,
                   completed_at
            FROM publication_runs
            WHERE request_key = %s
            """,
            (request_key,),
        )
        row = await cursor.fetchone()
        if row is not None:
            existing = PublicationRun.from_row(row)
            self._verify_existing_run_contract(
                existing,
                request_key=request_key,
                edition_id=edition_id,
                publication_type=publication_type,
                snapshot_at=snapshot_at,
                source_cutoff_at=source_cutoff_at or snapshot_at,
                eligibility_id=eligibility_id,
                selection_id=selection_id,
                writer_id=writer_id,
            )
            return existing

        cursor = await conn.execute(
            """
            INSERT INTO publication_runs (
                edition_id, publication_type, request_key, snapshot_at,
                source_cutoff_at,
                eligibility_policy_id, selection_policy_id, writer_policy_id,
                metadata
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id, edition_id, publication_type, request_key, snapshot_at,
                      source_cutoff_at, eligibility_policy_id, selection_policy_id,
                      writer_policy_id, status, error_kind, metadata, created_at,
                      completed_at
            """,
            (
                edition_id,
                publication_type,
                request_key,
                snapshot_at,
                source_cutoff_at or snapshot_at,
                eligibility_id,
                selection_id,
                writer_id,
                Jsonb(metadata or {}),
            ),
        )
        return PublicationRun.from_row(await cursor.fetchone())

    async def get_run_by_id(
        self, conn: psycopg.AsyncConnection, run_id: int
    ) -> PublicationRun | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, publication_type, request_key, snapshot_at,
                   source_cutoff_at, eligibility_policy_id, selection_policy_id,
                   writer_policy_id, status, error_kind, metadata, created_at,
                   completed_at
            FROM publication_runs
            WHERE id = %s
            """,
            (run_id,),
        )
        row = await cursor.fetchone()
        return PublicationRun.from_row(row) if row is not None else None

    async def get_eligibility_policy_by_id(
        self,
        conn: psycopg.AsyncConnection,
        policy_id: int,
    ) -> EligibilityPolicyVersion | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, version, config_hash, prompt_version, config, created_at
            FROM eligibility_policy_versions
            WHERE id = %s
            """,
            (policy_id,),
        )
        row = await cursor.fetchone()
        return EligibilityPolicyVersion.from_row(row) if row is not None else None

    async def get_selection_policy_by_id(
        self,
        conn: psycopg.AsyncConnection,
        policy_id: int,
    ) -> EditorialSelectionPolicyVersion | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, version, config_hash, prompt_version, config, created_at
            FROM editorial_selection_policy_versions
            WHERE id = %s
            """,
            (policy_id,),
        )
        row = await cursor.fetchone()
        return EditorialSelectionPolicyVersion.from_row(row) if row is not None else None

    async def get_writer_policy_by_id(
        self,
        conn: psycopg.AsyncConnection,
        policy_id: int,
    ) -> WriterPolicyVersion | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, version, config_hash, prompt_version, config, created_at
            FROM writer_policy_versions
            WHERE id = %s
            """,
            (policy_id,),
        )
        row = await cursor.fetchone()
        return WriterPolicyVersion.from_row(row) if row is not None else None

    async def lock_run(self, conn: psycopg.AsyncConnection, run_id: int) -> PublicationRun | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, publication_type, request_key, snapshot_at,
                   source_cutoff_at, eligibility_policy_id, selection_policy_id,
                   writer_policy_id, status, error_kind, metadata, created_at,
                   completed_at
            FROM publication_runs
            WHERE id = %s
            FOR UPDATE
            """,
            (run_id,),
        )
        row = await cursor.fetchone()
        return PublicationRun.from_row(row) if row is not None else None

    async def transition_run(
        self,
        conn: psycopg.AsyncConnection,
        run_id: int,
        new_status: str,
        *,
        error_kind: str | None = None,
        completed_at: dt.datetime | None = None,
    ) -> None:
        await conn.execute(
            """
            UPDATE publication_runs
            SET status = %s,
                error_kind = COALESCE(%s, error_kind),
                completed_at = COALESCE(%s, completed_at)
            WHERE id = %s
            """,
            (new_status, error_kind, completed_at, run_id),
        )

    async def latest_succeeded_run_before(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        publication_type: str,
        source_cutoff_at: dt.datetime,
    ) -> tuple[int, dt.datetime] | None:
        """The previous succeeded issue of the same edition and type, by source cutoff.

        Preview runs (dry-runs) are excluded: they succeed without delivering an issue,
        so counting them would move the window start past material nobody has read.
        The rule mirrors ``src.jobs.publication._is_preview_run``.
        """
        cursor = await conn.execute(
            """
            SELECT id, source_cutoff_at
            FROM publication_runs
            WHERE edition_id = %s
              AND publication_type = %s
              AND status = 'succeeded'
              AND source_cutoff_at < %s
              AND COALESCE(metadata->>'preview', 'false') <> 'true'
              AND (
                    request_key IS NULL
                 OR (request_key NOT LIKE 'preview:%%'
                     AND request_key NOT LIKE 'publication-intent:preview:%%')
              )
            ORDER BY source_cutoff_at DESC, id DESC
            LIMIT 1
            """,
            (edition_id, publication_type, source_cutoff_at),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return int(row[0]), row[1]

    async def run_lookback_hours(
        self,
        conn: psycopg.AsyncConnection,
        eligibility_policy_id: int | None,
    ) -> int:
        """Lookback of the frozen eligibility policy, with the same default as eligibility."""
        if eligibility_policy_id is None:
            return DEFAULT_LOOKBACK_HOURS
        cursor = await conn.execute(
            "SELECT config->>'lookback_hours' FROM eligibility_policy_versions WHERE id = %s",
            (eligibility_policy_id,),
        )
        row = await cursor.fetchone()
        if row is None or row[0] is None:
            return DEFAULT_LOOKBACK_HOURS
        try:
            return int(row[0])
        except (ValueError, TypeError):
            return DEFAULT_LOOKBACK_HOURS

    async def resolve_run_publication_window(
        self,
        conn: psycopg.AsyncConnection,
        run: PublicationRun,
    ) -> PublicationWindowSpec:
        """The run's frozen window: the stored one when present, otherwise computed now.

        Read-only. Sealing persists the computed window (see ``ensure_run_publication_window``),
        so a replay of a sealed run reuses the same window and previous issue.
        """
        stored = window_spec_from_metadata(run.metadata)
        if stored is not None:
            return stored
        source_cutoff_at = run.source_cutoff_at or run.snapshot_at
        lookback_hours = await self.run_lookback_hours(conn, run.eligibility_policy_id)
        previous = await self.latest_succeeded_run_before(
            conn,
            edition_id=run.edition_id,
            publication_type=run.publication_type,
            source_cutoff_at=source_cutoff_at,
        )
        return build_window_spec(
            source_cutoff_at=source_cutoff_at,
            lookback_hours=lookback_hours,
            previous_run_id=previous[0] if previous is not None else None,
            previous_source_cutoff_at=previous[1] if previous is not None else None,
        )

    async def ensure_run_publication_window(
        self,
        conn: psycopg.AsyncConnection,
        run: PublicationRun,
    ) -> PublicationWindowSpec:
        """Resolve the run's window and persist it in run metadata once (at sealing)."""
        if window_spec_from_metadata(run.metadata) is not None:
            return await self.resolve_run_publication_window(conn, run)
        spec = await self.resolve_run_publication_window(conn, run)
        await conn.execute(
            "UPDATE publication_runs SET metadata = metadata || %s WHERE id = %s",
            (Jsonb(window_spec_to_metadata(spec)), run.id),
        )
        run.metadata.update(window_spec_to_metadata(spec))
        return spec

    async def previously_published_fragment_ids(
        self,
        conn: psycopg.AsyncConnection,
        previous_run_id: int | None,
    ) -> frozenset[int]:
        """Fragments cited by the previous issue's article claim trace (§0.7, previously published)."""
        if previous_run_id is None:
            return frozenset()
        cursor = await conn.execute(
            "SELECT metadata FROM publications WHERE publication_run_id = %s",
            (previous_run_id,),
        )
        row = await cursor.fetchone()
        if row is None or not isinstance(row[0], dict):
            return frozenset()
        trace = row[0].get("claim_trace")
        if not isinstance(trace, list):
            return frozenset()
        fragment_ids: set[int] = set()
        for unit in trace:
            if not isinstance(unit, dict):
                continue
            for value in unit.get("fragment_ids") or ():
                if isinstance(value, int) and not isinstance(value, bool):
                    fragment_ids.add(value)
        return frozenset(fragment_ids)

    async def eligible_story_revisions(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        snapshot_at: dt.datetime,
        eligibility_policy_id: int | None = None,
        scope_config_hash: str | None = None,
        source_cutoff_at: dt.datetime | None = None,
        window_start_override: dt.datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Query stories and their latest revision visible at snapshot_at with recent activity.

        ``window_start_override`` is the frozen start of a chained window (see
        ``publication_window``); without it the lookback is measured from the cutoff.
        """
        lookback_hours = 24
        excluded_platforms: list[str] = []
        triage_version: str | None = None
        scope_version: str | None = None
        policy_scope_hash: str | None = None
        if eligibility_policy_id is not None:
            cur = await conn.execute(
                """
                SELECT config->>'lookback_hours',
                       config->'excluded_platforms',
                       config->>'triage_version',
                       config->>'scope_version',
                       config->>'scope_config_hash'
                FROM eligibility_policy_versions WHERE id = %s
                """,
                (eligibility_policy_id,),
            )
            pol_row = await cur.fetchone()
            if pol_row is not None:
                if pol_row[0] is not None:
                    try:
                        lookback_hours = int(pol_row[0])
                    except (ValueError, TypeError):
                        lookback_hours = 24
                if pol_row[1] is not None and isinstance(pol_row[1], list):
                    excluded_platforms = [
                        str(p).strip().lower() for p in pol_row[1] if str(p).strip()
                    ]
                if pol_row[2] is not None:
                    triage_version = str(pol_row[2]).strip()
                if pol_row[3] is not None:
                    scope_version = str(pol_row[3]).strip()
                if pol_row[4] is not None:
                    policy_scope_hash = str(pol_row[4]).strip()

            effective_scope_hash = scope_config_hash or policy_scope_hash
            if not triage_version or not scope_version or not effective_scope_hash:
                raise ValueError(
                    f"Eligibility policy {eligibility_policy_id} must have non-null "
                    f"triage_version ({triage_version}), scope_version ({scope_version}), "
                    f"and scope_config_hash ({effective_scope_hash})"
                )
        else:
            effective_scope_hash = scope_config_hash or policy_scope_hash
            if not triage_version:
                from src.processing.event_triage import TRIAGE_VERSION

                triage_version = TRIAGE_VERSION
            scope_version = scope_version or "v1"

        effective_source_cutoff_at = source_cutoff_at or snapshot_at
        if window_start_override is not None:
            window_start = window_start_override
        else:
            window_start = effective_source_cutoff_at - dt.timedelta(hours=lookback_hours)

        query = f"""{_candidate_universe_sql()}
        SELECT
            story_id,
            story_revision_id,
            revision_no,
            current_state,
            semantic_text,
            revision_created_at,
            claim_count,
            source_count,
            new_claims_count,
            last_activity_at,
            story_created_at,
            has_recent_revision,
            has_recent_fragment,
            has_recent_claim,
            has_recent_event,
            newest_source_published_at,
            newest_source_temporal_fidelity,
            knowledge_source,
            event_payload,
            new_fragment_count,
            (
                SELECT jsonb_build_object(
                    'assignment_id', ea.cutoff_assignment_id,
                    'triage_decision_id', setd.id,
                    'triage_version', setd.triage_version,
                    'scope_config_hash', setd.scope_config_hash,
                    'scope_decision_id', sesd.id,
                    'scope_version', sesd.scope_version,
                    'retention', setd.retention,
                    'confidence', setd.confidence,
                    'reason', setd.reason
                )
                FROM event_assignments_at_cutoff ea
                JOIN story_edition_scope_decisions sesd
                  ON sesd.story_id = ea.story_id
                 AND sesd.latest_assignment_id = ea.cutoff_assignment_id
                 AND sesd.created_at <= %(snapshot_at)s
                JOIN story_event_triage_decisions setd
                  ON setd.story_id = ea.story_id
                 AND setd.latest_assignment_id = ea.cutoff_assignment_id
                 AND setd.created_at <= %(snapshot_at)s
                WHERE ea.story_id = cu.story_id
                  AND sesd.edition_id = %(edition_id)s
                  AND sesd.scope_version = %(scope_version)s
                  AND sesd.scope_config_hash = %(scope_config_hash)s
                  AND sesd.scope_class IN ('LOCAL', 'DIRECT_IMPACT')
                  AND setd.triage_version = %(triage_version)s
                  AND setd.scope_config_hash = %(scope_config_hash)s
                  AND setd.retention = 'KEEP'
                ORDER BY setd.created_at DESC, setd.id DESC
                LIMIT 1
            ) AS frozen_gate_eligibility
        FROM candidate_universe cu
        WHERE (
            knowledge_source <> 'event_first'
            OR EXISTS (
                SELECT 1
                FROM event_assignments_at_cutoff ea
                JOIN story_edition_scope_decisions sesd
                  ON sesd.story_id = ea.story_id
                 AND sesd.latest_assignment_id = ea.cutoff_assignment_id
                 AND sesd.created_at <= %(snapshot_at)s
                JOIN story_event_triage_decisions setd
                  ON setd.story_id = ea.story_id
                 AND setd.latest_assignment_id = ea.cutoff_assignment_id
                 AND setd.created_at <= %(snapshot_at)s
                WHERE ea.story_id = cu.story_id
                  AND sesd.edition_id = %(edition_id)s
                  AND (%(scope_version)s::text IS NULL OR sesd.scope_version = %(scope_version)s)
                  AND (%(scope_config_hash)s::text IS NULL OR sesd.scope_config_hash = %(scope_config_hash)s)
                  AND sesd.scope_class IN ('LOCAL', 'DIRECT_IMPACT')
                  AND (%(triage_version)s::text IS NULL OR setd.triage_version = %(triage_version)s)
                  AND (%(scope_config_hash)s::text IS NULL OR setd.scope_config_hash = %(scope_config_hash)s)
                  AND setd.scope_config_hash = sesd.scope_config_hash
                  AND setd.retention = 'KEEP'
                  AND EXISTS (
                      SELECT 1
                      FROM jsonb_array_elements(
                          CASE
                              WHEN jsonb_typeof(cu.event_payload->'evidence_items') = 'array'
                              THEN cu.event_payload->'evidence_items'
                              ELSE '[]'::jsonb
                          END
                      ) AS evidence_item(item)
                      WHERE evidence_item.item->>'publication_use' = 'PUBLISH'
                  )
            )
        )
        AND cu.story_revision_id IS NOT NULL
        ORDER BY last_activity_at DESC NULLS LAST, story_id ASC
        """  # noqa: S608 — static CTE template; values are bound params
        params = {
            "edition_id": edition_id,
            "snapshot_at": snapshot_at,
            "source_cutoff_at": effective_source_cutoff_at,
            "window_start": window_start,
            "excluded_platforms": excluded_platforms,
            "scope_version": scope_version,
            "scope_config_hash": effective_scope_hash,
            "triage_version": triage_version,
        }

        cursor = await conn.execute(query, params)
        rows = await cursor.fetchall()

        # Single knowledge source isolation: if event_first stories with rich analysis exist, prioritize them
        has_rich_event_first = any(
            r[17] == "event_first"
            and isinstance(r[18], dict)
            and r[18].get("publishability") in ("news", "brief")
            for r in rows
        )

        if has_rich_event_first:
            rows = [
                r
                for r in rows
                if r[17] == "event_first"
                and isinstance(r[18], dict)
                and r[18].get("publishability") in ("news", "brief")
            ]

        # If platforms are excluded, derive filtered editorial text for snapshot features
        filtered_story_texts: dict[int, str] = {}
        if excluded_platforms and rows:
            c_text_cur = await conn.execute(
                """
                SELECT sc.story_id, c.normalized_assertion
                FROM story_claims sc
                JOIN claims c ON c.id = sc.claim_id
                JOIN source_item_revisions sir ON sir.id = c.source_item_revision_id
                JOIN source_items si ON si.id = sir.source_item_id
                JOIN sources src ON src.id = si.source_id
                WHERE sc.story_id = ANY(%s)
                  AND sc.attached_at <= %s
                  AND c.created_at <= %s
                  AND COALESCE(si.published_at, si.first_collected_at, c.created_at) <= %s
                  AND (cardinality(%s::text[]) = 0 OR src.platform <> ALL(%s::text[]))
                ORDER BY sc.story_id, sc.claim_id ASC
                """,
                (
                    [r[0] for r in rows],
                    snapshot_at,
                    snapshot_at,
                    effective_source_cutoff_at,
                    excluded_platforms,
                    excluded_platforms,
                ),
            )
            c_text_rows = await c_text_cur.fetchall()
            from collections import defaultdict

            story_assertions = defaultdict(list)
            for sid, norm_assert in c_text_rows:
                if norm_assert:
                    story_assertions[sid].append(norm_assert.strip())
            for sid, asserts in story_assertions.items():
                filtered_story_texts[sid] = " ".join(asserts)

        candidates = []
        for r in rows:
            story_id = r[0]
            story_rev_id = r[1]
            rev_no = r[2]
            current_state = r[3]
            raw_semantic_text = r[4]
            semantic_text = filtered_story_texts.get(story_id) or raw_semantic_text
            rev_created_at = r[5]
            claim_count = r[6]
            source_count = r[7]
            new_claims_count = r[8]
            last_activity_at = r[9]
            story_created_at = r[10]
            has_recent_revision = r[11]
            has_recent_fragment = r[12]
            has_recent_claim = r[13]
            has_recent_event = r[14]
            newest_source_published_at = r[15]
            newest_source_temporal_fidelity = r[16]
            knowledge_source = r[17]
            event_payload = r[18]
            new_fragment_count = r[19]
            frozen_gate_eligibility = r[20]

            digest_eligibility: dict[str, Any] = {
                "version": "v1",
                "status": "unknown",
                "source": (
                    "frozen_event_first_revision"
                    if knowledge_source == "event_first"
                    else "legacy_or_unavailable"
                ),
                "reason": None,
                "confidence": None,
                "publishable_evidence_count": None,
                "excluded_evidence_count": None,
                "decision_refs": None,
                "support_ids": [],
            }
            if isinstance(frozen_gate_eligibility, dict):
                # Evidence-use counts and support refs come from the EventPayload
                # on the frozen candidate revision; Gate/scope IDs and versions
                # reference the exact decisions used by the candidate filter.
                evidence_items = (
                    event_payload.get("evidence_items") if isinstance(event_payload, dict) else None
                )
                publishable_evidence_count = (
                    sum(
                        1
                        for item in evidence_items
                        if isinstance(item, dict) and item.get("publication_use") == "PUBLISH"
                    )
                    if isinstance(evidence_items, list)
                    else None
                )
                excluded_evidence_count = (
                    sum(
                        1
                        for item in evidence_items
                        if isinstance(item, dict) and item.get("publication_use") == "EXCLUDE"
                    )
                    if isinstance(evidence_items, list)
                    else None
                )
                decision_refs = {
                    "assignment_id": frozen_gate_eligibility.get("assignment_id"),
                    "triage_decision_id": frozen_gate_eligibility.get("triage_decision_id"),
                    "triage_version": frozen_gate_eligibility.get("triage_version"),
                    "scope_decision_id": frozen_gate_eligibility.get("scope_decision_id"),
                    "scope_version": frozen_gate_eligibility.get("scope_version"),
                    "scope_config_hash": frozen_gate_eligibility.get("scope_config_hash"),
                }
                digest_eligibility.update(
                    {
                        "reason": frozen_gate_eligibility.get("reason"),
                        "confidence": frozen_gate_eligibility.get("confidence"),
                        "publishable_evidence_count": publishable_evidence_count,
                        "excluded_evidence_count": excluded_evidence_count,
                        "decision_refs": decision_refs,
                    }
                )
                publish_support_ids_set: set[int] = set()
                for evidence_item in evidence_items if isinstance(evidence_items, list) else []:
                    if (
                        not isinstance(evidence_item, dict)
                        or evidence_item.get("publication_use") != "PUBLISH"
                    ):
                        continue
                    source_fragment_ids = evidence_item.get("source_fragment_ids")
                    if not isinstance(source_fragment_ids, list):
                        continue
                    publish_support_ids_set.update(
                        int(fragment_id)
                        for fragment_id in source_fragment_ids
                        if isinstance(fragment_id, (int, str)) and str(fragment_id).isdigit()
                    )
                publish_support_ids = sorted(publish_support_ids_set)
                if (
                    knowledge_source == "event_first"
                    and frozen_gate_eligibility.get("retention") == "KEEP"
                    and publishable_evidence_count is not None
                    and publishable_evidence_count > 0
                ):
                    digest_eligibility = {
                        "version": "v1",
                        "status": "gate_keep",
                        "source": "frozen_event_first_revision",
                        "reason": frozen_gate_eligibility.get("reason") or "gate_keep",
                        "confidence": frozen_gate_eligibility.get("confidence"),
                        "publishable_evidence_count": publishable_evidence_count,
                        "excluded_evidence_count": excluded_evidence_count,
                        "decision_refs": decision_refs,
                        "support_ids": publish_support_ids,
                    }

            source_age_hours = (
                round((snapshot_at - newest_source_published_at).total_seconds() / 3600.0, 1)
                if (
                    newest_source_published_at
                    and isinstance(newest_source_published_at, dt.datetime)
                )
                else None
            )

            if story_created_at >= window_start:
                activity_type = "new_story"
            elif new_claims_count > 0 or has_recent_claim or has_recent_fragment:
                activity_type = "new_claims"
            elif has_recent_revision:
                activity_type = "revised"
            elif has_recent_event:
                activity_type = "state_change"
            else:
                activity_type = "activity"

            candidates.append(
                {
                    "story_id": story_id,
                    "story_revision_id": story_rev_id,
                    "revision_no": rev_no,
                    "current_state": current_state,
                    "semantic_text": semantic_text,
                    "created_at": rev_created_at,
                    "claim_count": claim_count,
                    "source_count": source_count,
                    "new_claims_count": new_claims_count,
                    "last_activity_at": last_activity_at,
                    "activity_type": activity_type,
                    "knowledge_source": knowledge_source,
                    "event_payload": event_payload,
                    "snapshot_features": {
                        # This comes from the frozen candidate EventPayload and
                        # cutoff-matched Gate/scope decisions. Legacy candidates
                        # or incomplete provenance stay unknown and are preserved.
                        "digest_eligibility": digest_eligibility,
                        "claim_count": claim_count,
                        "source_count": source_count,
                        "new_claims_count": new_claims_count,
                        "last_activity_at": (
                            last_activity_at.isoformat() if last_activity_at else None
                        ),
                        "activity_type": activity_type,
                        "semantic_text": semantic_text,
                        "knowledge_source": knowledge_source,
                        "source_published_at": (
                            newest_source_published_at.isoformat()
                            if newest_source_published_at
                            else None
                        ),
                        "newest_source_published_at": (
                            newest_source_published_at.isoformat()
                            if newest_source_published_at
                            else None
                        ),
                        "source_age_hours": source_age_hours,
                        "temporal_fidelity": newest_source_temporal_fidelity or "unknown",
                        # Expose event_payload publishability/urgency so downstream
                        # selectors (e.g. HeuristicSelectionModel) can rank event_first
                        # stories without needing the full payload.
                        "publishability": (
                            (event_payload or {}).get("publishability") if event_payload else None
                        ),
                        "urgency": (
                            (event_payload or {}).get("urgency") if event_payload else None
                        ),
                        # Number of in-window source fragments — key signal for
                        # heuristic ranking of event_first stories.
                        "new_fragment_count": new_fragment_count,
                    },
                }
            )
        return candidates

    async def find_authority_gap_story_ids(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        snapshot_at: dt.datetime,
        eligibility_policy_id: int,
        source_cutoff_at: dt.datetime | None = None,
    ) -> list[int]:
        """Compatibility projection over exact authority-gap targets."""
        targets = await self.find_authority_gap_targets(
            conn,
            edition_id=edition_id,
            snapshot_at=snapshot_at,
            source_cutoff_at=source_cutoff_at,
            eligibility_policy_id=eligibility_policy_id,
        )
        return [target.story_id for target in targets]

    async def _load_authority_policy(
        self,
        conn: psycopg.AsyncConnection,
        policy_id: int,
    ) -> tuple[int, list[str], str, str, str]:
        cur = await conn.execute(
            """
            SELECT config->>'lookback_hours',
                   config->'excluded_platforms',
                   config->>'triage_version',
                   config->>'scope_version',
                   config->>'scope_config_hash'
            FROM eligibility_policy_versions WHERE id = %s
            """,
            (policy_id,),
        )
        row = await cur.fetchone()
        if row is None:
            raise ValueError(f"Eligibility policy {policy_id} not found")

        try:
            lookback_hours = int(row[0]) if row[0] is not None else 24
        except (TypeError, ValueError):
            lookback_hours = 24
        excluded_platforms = (
            [str(value).strip().lower() for value in row[1] if str(value).strip()]
            if isinstance(row[1], list)
            else []
        )
        versions = tuple(str(value).strip() if value is not None else "" for value in row[2:5])
        triage_version, scope_version, scope_config_hash = versions
        if not triage_version or not scope_version or not scope_config_hash:
            raise ValueError(
                f"Eligibility policy {policy_id} must have non-null "
                f"triage_version ({triage_version}), scope_version ({scope_version}), "
                f"and scope_config_hash ({scope_config_hash})"
            )
        return lookback_hours, excluded_platforms, triage_version, scope_version, scope_config_hash

    async def list_required_authority_targets(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        snapshot_at: dt.datetime,
        eligibility_policy_id: int,
        source_cutoff_at: dt.datetime | None = None,
    ) -> list[AuthorityTarget]:
        """Return every Event-First candidate at its exact cutoff assignment."""
        (
            lookback_hours,
            excluded_platforms,
            triage_version,
            scope_version,
            scope_config_hash,
        ) = await self._load_authority_policy(conn, eligibility_policy_id)
        effective_source_cutoff_at = source_cutoff_at or snapshot_at
        params = {
            "edition_id": edition_id,
            "snapshot_at": snapshot_at,
            "source_cutoff_at": effective_source_cutoff_at,
            "window_start": effective_source_cutoff_at - dt.timedelta(hours=lookback_hours),
            "excluded_platforms": excluded_platforms,
        }
        query = f"""{_event_authority_candidate_sql()}
            SELECT ea.story_id, ea.cutoff_assignment_id
            FROM event_assignments_at_cutoff ea
            ORDER BY ea.story_id ASC
        """  # noqa: S608 — static CTE template; values are bound params
        cursor = await conn.execute(query, params)
        return [
            AuthorityTarget(
                story_id=int(row[0]),
                assignment_id=int(row[1]),
                edition_id=edition_id,
                triage_version=triage_version,
                scope_version=scope_version,
                scope_config_hash=scope_config_hash,
                source_cutoff_at=effective_source_cutoff_at,
                snapshot_at=snapshot_at,
            )
            for row in await cursor.fetchall()
        ]

    async def find_authority_gap_targets(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        snapshot_at: dt.datetime,
        eligibility_policy_id: int,
        source_cutoff_at: dt.datetime | None = None,
        shard_index: int | None = None,
        shard_count: int | None = None,
        only_actionable: bool = False,
        now: dt.datetime | None = None,
    ) -> list[AuthorityTarget]:
        """Return exact assignments missing Gate/scope/KEEP brief authority."""
        if shard_count is not None and shard_count > 1:
            if shard_index is None or not (0 <= shard_index < shard_count):
                raise ValueError(f"shard_index must be between 0 and {shard_count - 1}")
        (
            lookback_hours,
            excluded_platforms,
            triage_version,
            scope_version,
            scope_config_hash,
        ) = await self._load_authority_policy(conn, eligibility_policy_id)
        effective_source_cutoff_at = source_cutoff_at or snapshot_at
        window_start = effective_source_cutoff_at - dt.timedelta(hours=lookback_hours)
        shard_clause = ""
        if shard_count is not None and shard_count > 1:
            shard_clause = "AND MOD(ea.story_id, %(shard_count)s) = %(shard_index)s"
        actionable_clause = ""
        if only_actionable:
            actionable_clause = """
              AND NOT EXISTS (
                  SELECT 1 FROM story_event_processing_retries retry
                  WHERE retry.story_id = ea.story_id
                    AND retry.latest_assignment_id = ea.cutoff_assignment_id
                    AND retry.stage = 'triage'
                    AND (
                        retry.exhausted_at IS NOT NULL
                        OR (retry.next_retry_at IS NOT NULL AND retry.next_retry_at > %(now)s)
                    )
              )
            """
        query = f"""{_event_authority_candidate_sql()}
        SELECT ea.story_id, ea.cutoff_assignment_id
        FROM event_assignments_at_cutoff ea
        WHERE 1 = 1
          {shard_clause}
          {actionable_clause}
          AND NOT EXISTS (
            SELECT 1 FROM story_edition_scope_decisions sesd
            JOIN story_event_triage_decisions setd
              ON setd.story_id = sesd.story_id
             AND setd.latest_assignment_id = sesd.latest_assignment_id
             AND setd.scope_config_hash = sesd.scope_config_hash
            WHERE sesd.story_id = ea.story_id
              AND sesd.latest_assignment_id = ea.cutoff_assignment_id
              AND sesd.edition_id = %(edition_id)s
              AND sesd.scope_version = %(scope_version)s
              AND sesd.scope_config_hash = %(scope_config_hash)s
              AND setd.triage_version = %(triage_version)s
              AND setd.scope_config_hash = %(scope_config_hash)s
              AND sesd.created_at <= %(snapshot_at)s
              AND setd.created_at <= %(snapshot_at)s
              AND (
                  setd.retention <> 'KEEP'
                  OR EXISTS (
                      SELECT 1 FROM story_revisions sr
                      WHERE sr.story_id = ea.story_id
                        AND sr.event_assignment_id = ea.cutoff_assignment_id
                        AND sr.created_at <= %(snapshot_at)s
                        AND sr.event_payload IS NOT NULL
                        AND sr.event_payload->>'publishability' IN ('news', 'brief')
                  )
              )
        )
        ORDER BY ea.story_id ASC
        """  # noqa: S608 — static CTE template; values are bound params
        params: dict[str, object] = {
            "edition_id": edition_id,
            "snapshot_at": snapshot_at,
            "source_cutoff_at": effective_source_cutoff_at,
            "window_start": window_start,
            "excluded_platforms": excluded_platforms,
            "triage_version": triage_version,
            "scope_version": scope_version,
            "scope_config_hash": scope_config_hash,
        }
        if only_actionable:
            params["now"] = now or dt.datetime.now(dt.timezone.utc)
        if shard_count is not None and shard_count > 1:
            params["shard_count"] = shard_count
            params["shard_index"] = shard_index
        cursor = await conn.execute(query, params)
        return [
            AuthorityTarget(
                story_id=int(row[0]),
                assignment_id=int(row[1]),
                edition_id=edition_id,
                triage_version=triage_version,
                scope_version=scope_version,
                scope_config_hash=scope_config_hash,
                source_cutoff_at=effective_source_cutoff_at,
                snapshot_at=snapshot_at,
            )
            for row in await cursor.fetchall()
        ]

    async def count_authority_gap(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        snapshot_at: dt.datetime,
        eligibility_policy_id: int,
        source_cutoff_at: dt.datetime | None = None,
    ) -> int:
        gap_ids = await self.find_authority_gap_story_ids(
            conn,
            edition_id=edition_id,
            snapshot_at=snapshot_at,
            source_cutoff_at=source_cutoff_at,
            eligibility_policy_id=eligibility_policy_id,
        )
        return len(gap_ids)

    async def get_authority_barrier_completed_at(
        self,
        conn: psycopg.AsyncConnection,
        *,
        targets: Sequence[AuthorityTarget],
        snapshot_at: dt.datetime,
    ) -> dt.datetime | None:
        """Return the last durable exact-assignment authority completion time."""
        if not targets:
            return None
        editions = {target.edition_id for target in targets}
        versions = {
            (target.triage_version, target.scope_version, target.scope_config_hash)
            for target in targets
        }
        if len(editions) != 1 or len(versions) != 1:
            raise ValueError("authority targets must share one policy contract")
        edition_id = next(iter(editions))
        triage_version, scope_version, scope_hash = next(iter(versions))
        cursor = await conn.execute(
            """
            WITH required(story_id, assignment_id) AS (
                SELECT * FROM unnest(%s::bigint[], %s::bigint[])
            ), satisfied AS (
                SELECT GREATEST(
                    setd.created_at,
                    sesd.created_at,
                    CASE WHEN setd.retention = 'KEEP' THEN brief.created_at
                         ELSE setd.created_at END
                ) AS completed_at
                FROM required r
                JOIN story_event_triage_decisions setd
                  ON setd.story_id = r.story_id
                 AND setd.latest_assignment_id = r.assignment_id
                 AND setd.triage_version = %s
                 AND setd.scope_config_hash = %s
                JOIN story_edition_scope_decisions sesd
                  ON sesd.story_id = r.story_id
                 AND sesd.latest_assignment_id = r.assignment_id
                 AND sesd.edition_id = %s
                 AND sesd.scope_version = %s
                 AND sesd.scope_config_hash = %s
                LEFT JOIN LATERAL (
                    SELECT sr.created_at
                    FROM story_revisions sr
                    WHERE sr.story_id = r.story_id
                      AND sr.event_assignment_id = r.assignment_id
                      AND sr.created_at <= %s
                      AND sr.event_payload IS NOT NULL
                      AND sr.event_payload->>'publishability' IN ('news', 'brief')
                    ORDER BY sr.created_at DESC
                    LIMIT 1
                ) brief ON TRUE
                WHERE setd.created_at <= %s
                  AND sesd.created_at <= %s
                  AND (setd.retention <> 'KEEP' OR brief.created_at IS NOT NULL)
            )
            SELECT COUNT(*), MAX(completed_at)
            FROM satisfied
            """,
            (
                [target.story_id for target in targets],
                [target.assignment_id for target in targets],
                triage_version,
                scope_hash,
                edition_id,
                scope_version,
                scope_hash,
                snapshot_at,
                snapshot_at,
                snapshot_at,
            ),
        )
        row = await cursor.fetchone()
        if row is None or int(row[0]) != len(targets):
            return None
        return row[1] if isinstance(row[1], dt.datetime) else None

    async def insert_candidate(
        self,
        conn: psycopg.AsyncConnection,
        run_id: int,
        *,
        story_id: int,
        story_revision_id: int,
        deterministic_rank: int,
        snapshot_features: dict[str, Any] | None = None,
    ) -> PublicationCandidate:
        cursor = await conn.execute(
            """
            INSERT INTO publication_candidates (
                publication_run_id, story_id, story_revision_id,
                deterministic_rank, snapshot_features
            ) VALUES (%s, %s, %s, %s, %s)
            RETURNING id, publication_run_id, story_id, story_revision_id,
                      deterministic_rank, snapshot_features, created_at
            """,
            (
                run_id,
                story_id,
                story_revision_id,
                deterministic_rank,
                Jsonb(snapshot_features or {}),
            ),
        )
        return PublicationCandidate.from_row(await cursor.fetchone())

    async def load_sealed_candidates(
        self, conn: psycopg.AsyncConnection, run_id: int
    ) -> list[PublicationCandidate]:
        cursor = await conn.execute(
            """
            SELECT id, publication_run_id, story_id, story_revision_id,
                   deterministic_rank, snapshot_features, created_at
            FROM publication_candidates
            WHERE publication_run_id = %s
            ORDER BY deterministic_rank ASC
            """,
            (run_id,),
        )
        rows = await cursor.fetchall()
        return [PublicationCandidate.from_row(row) for row in rows]

    async def insert_selection_decision(
        self,
        conn: psycopg.AsyncConnection,
        run_id: int,
        decision: PublicationSelectionDecision,
    ) -> PublicationSelectionDecision:
        cursor = await conn.execute(
            """
            INSERT INTO publication_selection_decisions (
                publication_run_id, candidate_id, decision,
                presentation_intent, confidence, reason, rank, metadata
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id, publication_run_id, candidate_id, decision,
                      presentation_intent, confidence, reason, rank, metadata, created_at
            """,
            (
                run_id,
                decision.candidate_id,
                decision.decision,
                decision.presentation_intent,
                decision.confidence,
                decision.reason,
                decision.rank,
                Jsonb(decision.metadata or {}),
            ),
        )
        return PublicationSelectionDecision.from_row(await cursor.fetchone())

    async def freeze_selected_input(
        self,
        conn: psycopg.AsyncConnection,
        run_id: int,
        *,
        story_id: int,
        story_revision_id: int,
        selection_decision_id: int,
        presentation_intent: str | None = None,
        rank: int = 1,
        claim_ids: list[int] | None = None,
        claim_roles: dict[int, str] | None = None,
        evidence_cluster_ids: list[int] | None = None,
        fragment_ids: list[int] | None = None,
    ) -> PublicationInput:
        cursor = await conn.execute(
            """
            INSERT INTO publication_inputs (
                publication_run_id, story_id, story_revision_id,
                selection_decision_id, presentation_intent, rank
            ) VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id, publication_run_id, story_id, story_revision_id,
                      selection_decision_id, presentation_intent, rank, created_at
            """,
            (
                run_id,
                story_id,
                story_revision_id,
                selection_decision_id,
                presentation_intent,
                rank,
            ),
        )
        input_row = PublicationInput.from_row(await cursor.fetchone())

        if claim_ids:
            # Query current source attribution and temporal provenance metadata to permanently freeze in the snapshot
            src_cur = await conn.execute(
                """
                SELECT c.id, s.id, s.platform, s.name, s.role, s.url, s.external_id,
                       si.published_at, si.canonical_url, si.author_name,
                       si.metadata->>'temporal_fidelity' AS temporal_fidelity,
                       si.metadata->>'raw_timestamp' AS raw_timestamp
                FROM claims c
                JOIN source_item_revisions sir ON sir.id = c.source_item_revision_id
                JOIN source_items si ON si.id = sir.source_item_id
                JOIN sources s ON s.id = si.source_id
                WHERE c.id = ANY(%s)
                """,
                (claim_ids,),
            )
            src_rows = await src_cur.fetchall()
            meta_by_cid = {
                r[0]: {
                    "source_id": r[1],
                    "platform": r[2],
                    "name": r[3],
                    "role": r[4],
                    "url": r[5],
                    "external_id": r[6],
                    "published_at": (
                        r[7].isoformat()
                        if isinstance(r[7], (dt.datetime, dt.date))
                        else (str(r[7]) if r[7] is not None else None)
                    ),
                    "canonical_url": r[8],
                    "author_name": r[9],
                    "temporal_fidelity": r[10],
                    "raw_timestamp": r[11],
                }
                for r in src_rows
            }
            roles = claim_roles or {}
            insert_rows = []
            for cid in claim_ids:
                smeta = meta_by_cid.get(cid, {})
                srole = roles.get(cid) or smeta.get("role")
                sname = smeta.get("name")
                insert_rows.append(
                    (input_row.id, cid, srole, sname, Jsonb(smeta) if smeta else None)
                )

            cur = conn.cursor()
            await cur.executemany(
                """
                INSERT INTO publication_input_claims (
                    publication_input_id, claim_id, source_role, source_name, source_snapshot
                )
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (publication_input_id, claim_id) DO UPDATE
                SET source_role = EXCLUDED.source_role,
                    source_name = EXCLUDED.source_name,
                    source_snapshot = EXCLUDED.source_snapshot
                """,
                insert_rows,
            )

            cur = conn.cursor()
            await cur.executemany(
                """
                INSERT INTO publication_input_evidence_clusters (publication_input_id, evidence_cluster_id)
                VALUES (%s, %s) ON CONFLICT DO NOTHING
                """,
                [(input_row.id, ecid) for ecid in (evidence_cluster_ids or [])],
            )

        if fragment_ids:
            cur = conn.cursor()
            await cur.executemany(
                """
                INSERT INTO publication_input_fragments (publication_input_id, fragment_id, source_snapshot)
                VALUES (%s, %s, %s)
                ON CONFLICT (publication_input_id, fragment_id) DO NOTHING
                """,
                [(input_row.id, fid, Jsonb({})) for fid in fragment_ids],
            )

        return PublicationInput(
            id=input_row.id,
            publication_run_id=input_row.publication_run_id,
            story_id=input_row.story_id,
            story_revision_id=input_row.story_revision_id,
            selection_decision_id=input_row.selection_decision_id,
            presentation_intent=input_row.presentation_intent,
            rank=input_row.rank,
            created_at=input_row.created_at,
            claim_ids=claim_ids or [],
            evidence_cluster_ids=evidence_cluster_ids or [],
            fragment_ids=fragment_ids or [],
        )

    async def load_sealed_inputs(
        self, conn: psycopg.AsyncConnection, run_id: int
    ) -> list[PublicationInput]:
        cursor = await conn.execute(
            """
            SELECT id, publication_run_id, story_id, story_revision_id,
                   selection_decision_id, presentation_intent, rank, created_at
            FROM publication_inputs
            WHERE publication_run_id = %s
            ORDER BY rank ASC
            """,
            (run_id,),
        )
        inputs: list[PublicationInput] = []
        for row in await cursor.fetchall():
            inp = PublicationInput.from_row(row)
            # load claims
            c_cur = await conn.execute(
                "SELECT claim_id FROM publication_input_claims WHERE publication_input_id = %s ORDER BY claim_id ASC",
                (inp.id,),
            )
            c_ids = [r[0] for r in await c_cur.fetchall()]
            # load clusters
            ec_cur = await conn.execute(
                "SELECT evidence_cluster_id FROM publication_input_evidence_clusters WHERE publication_input_id = %s ORDER BY evidence_cluster_id ASC",
                (inp.id,),
            )
            ec_ids = [r[0] for r in await ec_cur.fetchall()]
            # load fragments
            f_cur = await conn.execute(
                "SELECT fragment_id FROM publication_input_fragments WHERE publication_input_id = %s ORDER BY fragment_id ASC",
                (inp.id,),
            )
            f_ids = [r[0] for r in await f_cur.fetchall()]
            inputs.append(
                PublicationInput(
                    id=inp.id,
                    publication_run_id=inp.publication_run_id,
                    story_id=inp.story_id,
                    story_revision_id=inp.story_revision_id,
                    selection_decision_id=inp.selection_decision_id,
                    presentation_intent=inp.presentation_intent,
                    rank=inp.rank,
                    created_at=inp.created_at,
                    claim_ids=c_ids,
                    evidence_cluster_ids=ec_ids,
                    fragment_ids=f_ids,
                )
            )
        return inputs

    async def insert_generation_attempt(
        self,
        conn: psycopg.AsyncConnection,
        *,
        run_id: int,
        attempt_no: int,
        kind: str,
        provider: str | None = None,
        model: str | None = None,
        prompt_hash: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> PublicationGenerationAttempt:
        cursor = await conn.execute(
            """
            INSERT INTO publication_generation_attempts (
                publication_run_id, attempt_no, kind, provider, model, prompt_hash, metadata
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, publication_run_id, attempt_no, kind, status, error_kind,
                      provider, model, prompt_hash, metadata, started_at, completed_at
            """,
            (
                run_id,
                attempt_no,
                kind,
                provider,
                model,
                prompt_hash,
                Jsonb(metadata or {}),
            ),
        )
        return PublicationGenerationAttempt.from_row(await cursor.fetchone())

    async def update_generation_attempt(
        self,
        conn: psycopg.AsyncConnection,
        attempt_id: int,
        *,
        status: str,
        error_kind: str | None = None,
        metadata: dict[str, Any] | None = None,
        completed_at: dt.datetime | None = None,
    ) -> None:
        await conn.execute(
            """
            UPDATE publication_generation_attempts
            SET status = %s,
                error_kind = %s,
                metadata = CASE WHEN %s::jsonb IS NOT NULL THEN metadata || %s::jsonb ELSE metadata END,
                completed_at = COALESCE(%s, now())
            WHERE id = %s
            """,
            (
                status,
                error_kind,
                Jsonb(metadata) if metadata is not None else None,
                Jsonb(metadata) if metadata is not None else None,
                completed_at,
                attempt_id,
            ),
        )

    async def fail_orphaned_generation_attempts(
        self,
        conn: psycopg.AsyncConnection,
        run_id: int,
        *,
        error_kind: str = "worker_interrupted",
    ) -> int:
        """Close attempts left `running` by a worker that stopped mid-generation."""
        cursor = await conn.execute(
            """
            UPDATE publication_generation_attempts
            SET status = 'failed',
                error_kind = %s,
                completed_at = now()
            WHERE publication_run_id = %s AND status = 'running'
            """,
            (error_kind, run_id),
        )
        return cursor.rowcount

    async def create_publication(
        self,
        conn: psycopg.AsyncConnection,
        *,
        run_id: int,
        winning_attempt_id: int,
        publication_type: str,
        title: str,
        lead: str | None,
        body: str,
        metadata: dict[str, Any] | None = None,
    ) -> Publication:
        cursor = await conn.execute(
            """
            INSERT INTO publications (
                publication_run_id, winning_generation_attempt_id,
                publication_type, title, lead, body, metadata
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, publication_run_id, winning_generation_attempt_id,
                      publication_type, title, lead, body, metadata, created_at
            """,
            (
                run_id,
                winning_attempt_id,
                publication_type,
                title,
                lead,
                body,
                Jsonb(metadata or {}),
            ),
        )
        return Publication.from_row(await cursor.fetchone())

    async def get_publication_by_run_id(
        self, conn: psycopg.AsyncConnection, run_id: int
    ) -> Publication | None:
        cursor = await conn.execute(
            """
            SELECT id, publication_run_id, winning_generation_attempt_id,
                   publication_type, title, lead, body, metadata, created_at
            FROM publications
            WHERE publication_run_id = %s
            """,
            (run_id,),
        )
        row = await cursor.fetchone()
        return Publication.from_row(row) if row is not None else None

    async def get_publication_by_id(
        self, conn: psycopg.AsyncConnection, pub_id: int
    ) -> Publication | None:
        cursor = await conn.execute(
            """
            SELECT id, publication_run_id, winning_generation_attempt_id,
                   publication_type, title, lead, body, metadata, created_at
            FROM publications
            WHERE id = %s
            """,
            (pub_id,),
        )
        row = await cursor.fetchone()
        return Publication.from_row(row) if row is not None else None

    async def get_latest_publication(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        publication_type: str,
    ) -> Publication | None:
        cursor = await conn.execute(
            """
            SELECT p.id, p.publication_run_id, p.winning_generation_attempt_id,
                   p.publication_type, p.title, p.lead, p.body, p.metadata, p.created_at
            FROM publications p
            JOIN publication_runs pr ON p.publication_run_id = pr.id
            WHERE pr.edition_id = %s AND p.publication_type = %s
            ORDER BY p.created_at DESC
            LIMIT 1
            """,
            (edition_id, publication_type),
        )
        row = await cursor.fetchone()
        return Publication.from_row(row) if row is not None else None

    async def query_anchor_publications(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        since: dt.datetime,
        until: dt.datetime,
        publication_types: Sequence[str] = (
            "daily_article",
            "article",
            "digest_grouped",
            "digest",
            "digest_channel",
        ),
    ) -> list[Publication]:
        """Query publications of anchor types created within the reporting window."""
        cursor = await conn.execute(
            """
            SELECT p.id, p.publication_run_id, p.winning_generation_attempt_id,
                   p.publication_type, p.title, p.lead, p.body, p.metadata, p.created_at
            FROM publications p
            JOIN publication_runs pr ON p.publication_run_id = pr.id
            WHERE pr.edition_id = %s
              AND p.created_at >= %s
              AND p.created_at <= %s
              AND p.publication_type = ANY(%s)
            ORDER BY p.created_at ASC
            """,
            (edition_id, since, until, list(publication_types)),
        )
        rows = await cursor.fetchall()
        return [Publication.from_row(r) for r in rows]

    async def get_latest_delivered_digest_text(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
    ) -> str | None:
        """Text of the newest successfully delivered telegram_channel payload
        belonging to a digest publication of the edition, or None."""
        cursor = await conn.execute(
            """
            SELECT pay.rendered_content ->> 'text'
            FROM publications p
            JOIN publication_runs pr ON p.publication_run_id = pr.id
            JOIN publication_delivery_payloads pay ON pay.publication_id = p.id
            JOIN delivery_destinations d ON pay.destination_id = d.id
            JOIN publication_deliveries del ON del.payload_id = pay.id
            WHERE pr.edition_id = %s
              AND p.publication_type = 'digest_grouped'
              AND d.platform = 'telegram_channel'
              AND del.status = 'succeeded'
            ORDER BY p.created_at DESC, pay.id ASC
            LIMIT 1
            """,
            (edition_id,),
        )
        row = await cursor.fetchone()
        if row is None or row[0] is None:
            return None
        return str(row[0])


class DeliveryRepository:
    """Repository for destinations, payloads, deliveries, and delivery attempts."""

    async def get_or_create_destination(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        platform: str,
        destination_key: str,
        config: dict[str, Any] | None = None,
    ) -> DeliveryDestination:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, platform, destination_key, config, is_active, created_at
            FROM delivery_destinations
            WHERE edition_id = %s AND platform = %s AND destination_key = %s
            """,
            (edition_id, platform, destination_key),
        )
        row = await cursor.fetchone()
        if row is not None:
            return DeliveryDestination.from_row(row)

        cursor = await conn.execute(
            """
            INSERT INTO delivery_destinations (edition_id, platform, destination_key, config)
            VALUES (%s, %s, %s, %s)
            RETURNING id, edition_id, platform, destination_key, config, is_active, created_at
            """,
            (edition_id, platform, destination_key, Jsonb(config or {})),
        )
        return DeliveryDestination.from_row(await cursor.fetchone())

    async def get_destination_by_id(
        self, conn: psycopg.AsyncConnection, destination_id: int
    ) -> DeliveryDestination | None:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, platform, destination_key, config, is_active, created_at
            FROM delivery_destinations
            WHERE id = %s
            """,
            (destination_id,),
        )
        row = await cursor.fetchone()
        return DeliveryDestination.from_row(row) if row is not None else None

    async def list_active_destinations(
        self, conn: psycopg.AsyncConnection, edition_id: int
    ) -> list[DeliveryDestination]:
        cursor = await conn.execute(
            """
            SELECT id, edition_id, platform, destination_key, config, is_active, created_at
            FROM delivery_destinations
            WHERE edition_id = %s AND is_active = true
            ORDER BY id ASC
            """,
            (edition_id,),
        )
        return [DeliveryDestination.from_row(row) for row in await cursor.fetchall()]

    async def create_payload(
        self,
        conn: psycopg.AsyncConnection,
        *,
        publication_id: int,
        destination_id: int,
        payload_format: str,
        rendered_content: dict[str, Any],
        content_hash: str,
    ) -> PublicationDeliveryPayload:
        cursor = await conn.execute(
            """
            INSERT INTO publication_delivery_payloads (
                publication_id, destination_id, payload_format, rendered_content, content_hash
            ) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (publication_id, destination_id) DO UPDATE SET
                payload_format = EXCLUDED.payload_format,
                rendered_content = EXCLUDED.rendered_content,
                content_hash = EXCLUDED.content_hash
            RETURNING id, publication_id, destination_id, payload_format,
                      rendered_content, content_hash, created_at
            """,
            (
                publication_id,
                destination_id,
                payload_format,
                Jsonb(rendered_content),
                content_hash,
            ),
        )
        return PublicationDeliveryPayload.from_row(await cursor.fetchone())

    async def get_payload(
        self, conn: psycopg.AsyncConnection, payload_id: int
    ) -> PublicationDeliveryPayload | None:
        cursor = await conn.execute(
            """
            SELECT id, publication_id, destination_id, payload_format,
                   rendered_content, content_hash, created_at
            FROM publication_delivery_payloads
            WHERE id = %s
            """,
            (payload_id,),
        )
        row = await cursor.fetchone()
        return PublicationDeliveryPayload.from_row(row) if row is not None else None

    async def create_delivery(
        self,
        conn: psycopg.AsyncConnection,
        *,
        publication_id: int,
        destination_id: int,
        payload_id: int,
        idempotency_key: str,
    ) -> PublicationDelivery:
        cursor = await conn.execute(
            """
            INSERT INTO publication_deliveries (
                publication_id, destination_id, payload_id, idempotency_key
            ) VALUES (%s, %s, %s, %s)
            ON CONFLICT (publication_id, destination_id) DO UPDATE SET
                payload_id = EXCLUDED.payload_id
            RETURNING id, publication_id, destination_id, payload_id,
                      idempotency_key, status, external_delivery_id, metadata,
                      created_at, completed_at
            """,
            (publication_id, destination_id, payload_id, idempotency_key),
        )
        return PublicationDelivery.from_row(await cursor.fetchone())

    async def get_delivery_by_id(
        self, conn: psycopg.AsyncConnection, delivery_id: int
    ) -> PublicationDelivery | None:
        cursor = await conn.execute(
            """
            SELECT id, publication_id, destination_id, payload_id,
                   idempotency_key, status, external_delivery_id, metadata,
                   created_at, completed_at
            FROM publication_deliveries
            WHERE id = %s
            """,
            (delivery_id,),
        )
        row = await cursor.fetchone()
        return PublicationDelivery.from_row(row) if row is not None else None

    async def record_delivery_attempt(
        self,
        conn: psycopg.AsyncConnection,
        *,
        delivery_id: int,
        attempt_no: int,
        status: str,
        error_kind: str | None = None,
        error_message: str | None = None,
        response: dict[str, Any] | None = None,
    ) -> PublicationDeliveryAttempt:
        cursor = await conn.execute(
            """
            INSERT INTO publication_delivery_attempts (
                publication_delivery_id, attempt_no, status,
                error_kind, error_message, response, completed_at
            ) VALUES (%s, %s, %s, %s, %s, %s, now())
            RETURNING id, publication_delivery_id, attempt_no, status,
                      error_kind, error_message, response, started_at, completed_at
            """,
            (
                delivery_id,
                attempt_no,
                status,
                error_kind,
                error_message,
                Jsonb(response or {}),
            ),
        )
        return PublicationDeliveryAttempt.from_row(await cursor.fetchone())

    async def update_delivery_status(
        self,
        conn: psycopg.AsyncConnection,
        delivery_id: int,
        *,
        status: str,
        external_delivery_id: str | None = None,
    ) -> None:
        await conn.execute(
            """
            UPDATE publication_deliveries
            SET status = %s,
                external_delivery_id = COALESCE(%s, external_delivery_id),
                completed_at = CASE WHEN %s IN ('succeeded', 'failed') THEN now() ELSE completed_at END
            WHERE id = %s
            """,
            (status, external_delivery_id, status, delivery_id),
        )
