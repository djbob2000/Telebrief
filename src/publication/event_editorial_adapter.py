"""Event-First editorial adapter mapping rich story clusters and frozen fragments to editorial packages."""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Sequence
from typing import Any

import psycopg

from src.collector import Message
from src.db.uow import DatabaseUnitOfWork
from src.domain.event_payload import OperationalObservationPayload
from src.editorial_models import (
    EditorialAnalysis,
    PreparedBundle,
    SourceRecord,
    StoryCard,
    StoryElement,
    Uncertainty,
)
from src.processing.event_analysis import EventAnalysisPayload
from src.processing.operational_semantics import derive_operational_observations
from src.publication.article_speaker import speaker_key_for
from src.publication.editorial_adapter import FrozenEditorialInput
from src.publication.models import PublicationInput
from src.publication.period_review import (
    build_review_coverage_plan,
    render_review_outline,
    review_window_hours,
    review_writer_note,
    review_writer_reminder,
    review_zone,
    run_review_plan,
)
from src.publication.policies import ARTICLE_PUBLICATION_TYPES, DIGEST_PUBLICATION_TYPES
from src.publication.publication_window import (
    PREVIOUSLY_PUBLISHED_EXCLUSION_TYPES,
    is_window_chain_type,
)
from src.publication.repository import PublicationRepository
from src.timezones import normalize_timezone_name

logger = logging.getLogger(__name__)


def _evidence_story_element(
    *,
    text: str,
    kind: str,
    source_refs: list[str],
    attribution: str,
) -> tuple[str, StoryElement]:
    status = "established" if kind == "established_fact" else "attributed"
    element = StoryElement(
        text=text,
        source_refs=source_refs,
        status=status,
        attribution=attribution if status == "attributed" else "",
    )

    if kind == "community_report":
        return "community_observations", element
    if kind == "service_access":
        return "useful_details", element
    return "hard_facts", element


def _attribution_for_refs(source_refs: list[str], records: dict[str, SourceRecord]) -> str:
    names: list[str] = []
    for ref in source_refs:
        record = records.get(ref)
        if record is None:
            continue
        name = record.message.channel_name or record.message.sender or record.source_type
        if name and name not in names:
            names.append(name)
    return ", ".join(names)


class EventEditorialAdapter:
    """Adapts event-first publication inputs into frozen editorial bundles."""

    def __init__(
        self,
        *,
        uow: DatabaseUnitOfWork,
        repo: PublicationRepository | None = None,
    ) -> None:
        self.uow = uow
        self.repo = repo or PublicationRepository()

    async def adapt_inputs(
        self,
        run_id: int,
        *,
        inputs: list[PublicationInput] | None = None,
        include_anchor_publications: bool = True,
    ) -> FrozenEditorialInput:
        """Load frozen publication inputs and map rich event payloads into StoryCards and source bundles."""
        async with self.uow.transaction() as conn:
            return await self.adapt_inputs_on(
                conn,
                run_id,
                inputs=inputs,
                include_anchor_publications=include_anchor_publications,
            )

    async def adapt_inputs_on(
        self,
        conn: psycopg.AsyncConnection,
        run_id: int,
        *,
        inputs: list[PublicationInput] | None = None,
        include_anchor_publications: bool = True,
    ) -> FrozenEditorialInput:
        if inputs is None:
            inputs = await self.repo.load_sealed_inputs(conn, run_id)

        story_cards: list[StoryCard] = []
        records: dict[str, SourceRecord] = {}
        all_evidence: dict[str, Any] = {}
        pure_op_story_ids: set[int] = set()
        all_observations_with_time: list[
            tuple[OperationalObservationPayload, dt.datetime, Sequence[str]]
        ] = []
        run = await self.repo.get_run_by_id(conn, run_id)
        # Chained window (daily article, digest): the frozen start persisted at sealing.
        window_spec = None
        if run is not None and is_window_chain_type(run.publication_type):
            window_spec = await self.repo.resolve_run_publication_window(conn, run)

        for _rank, inp in enumerate(inputs, start=1):
            # 1. Fetch story revision event_payload
            cursor = await conn.execute(
                """
                SELECT sr.id, sr.title, sr.summary, sr.semantic_text, sr.event_payload,
                       s.created_at, sr.created_at
                FROM story_revisions sr
                JOIN stories s ON s.id = sr.story_id
                WHERE sr.id = %s
                """,
                (inp.story_revision_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                continue

            raw_payload = row[4]
            if isinstance(raw_payload, str):
                try:
                    payload_dict = json.loads(raw_payload)
                except Exception:
                    payload_dict = {}
            elif isinstance(raw_payload, dict):
                payload_dict = raw_payload
            else:
                payload_dict = {}

            payload = EventAnalysisPayload.from_dict(payload_dict) if payload_dict else None

            # 2. Fetch frozen fragments with source metadata
            f_cur = await conn.execute(
                """
                SELECT f.id, f.text_content, s.id, s.platform, s.name, s.role, s.url,
                       s.external_id, si.id, sir.id, si.canonical_url, si.author_name,
                       COALESCE(si.published_at, si.first_collected_at, f.created_at),
                       si.parent_item_id, sir.text_content, si.published_at,
                       si.author_external_id
                FROM source_fragments f
                JOIN source_item_revisions sir ON sir.id = f.source_item_revision_id
                JOIN source_items si ON si.id = sir.source_item_id
                JOIN sources s ON s.id = si.source_id
                WHERE f.id = ANY(%s)
                ORDER BY f.id ASC
                """,
                (inp.fragment_ids or [0],),
            )
            frag_rows = await f_cur.fetchall()

            # Reply-parent text is separate context, read only from the latest
            # immutable parent revision visible at this frozen publication
            # snapshot. Never resolve against a mutable latest/head revision.
            parent_item_ids = list(
                dict.fromkeys(
                    int(f_row[13])
                    for f_row in frag_rows
                    if len(f_row) > 13 and f_row[13] is not None
                )
            )
            parent_text_by_item_id: dict[int, str] = {}
            if run is not None and parent_item_ids:
                parent_cur = await conn.execute(
                    """
                    SELECT DISTINCT ON (sir.source_item_id)
                           sir.source_item_id, sir.text_content
                    FROM source_item_revisions sir
                    WHERE sir.source_item_id = ANY(%s)
                      AND sir.collected_at <= %s
                    ORDER BY sir.source_item_id, sir.collected_at DESC, sir.id DESC
                    """,
                    (parent_item_ids, run.snapshot_at),
                )
                for parent_row in await parent_cur.fetchall():
                    parent_text = " ".join(str(parent_row[1] or "").split()).strip()
                    if parent_text:
                        parent_text_by_item_id[int(parent_row[0])] = parent_text[:200]

            # Speaker identity is internal: the platform author of each message and
            # of its reply parent. Only the per-article alias reaches the writer.
            parent_speaker_key_by_item_id: dict[int, str] = {}
            if parent_item_ids:
                parent_author_cur = await conn.execute(
                    """
                    SELECT si.id, si.source_id, si.author_name, si.author_external_id
                    FROM source_items si
                    WHERE si.id = ANY(%s)
                    """,
                    (parent_item_ids,),
                )
                for parent_author_row in await parent_author_cur.fetchall():
                    parent_speaker_key_by_item_id[int(parent_author_row[0])] = speaker_key_for(
                        parent_author_row[1], parent_author_row[3], parent_author_row[2]
                    )

            card_source_refs: list[str] = []
            frag_id_to_ref: dict[int, str] = {}
            frag_ts_map: dict[int, dt.datetime] = {}
            frag_meta_map: dict[int, dict[str, Any]] = {}
            for f_row in frag_rows:
                (
                    fid,
                    ftext,
                    src_id,
                    platform,
                    src_name,
                    src_role,
                    src_url,
                    src_ext_id,
                    item_id,
                    rev_id,
                    canon_url,
                    author_name,
                    collected_at,
                ) = f_row[:13]
                parent_item_id = f_row[13] if len(f_row) > 13 else None
                own_item_text = str(f_row[14] or "") if len(f_row) > 14 else ""
                # Send time of the source message; collection time is not a send time.
                sent_at = (
                    f_row[15] if len(f_row) > 15 and isinstance(f_row[15], dt.datetime) else None
                )
                author_external_id = f_row[16] if len(f_row) > 16 else None
                speaker_key = speaker_key_for(src_id, author_external_id, author_name)
                reply_parent_speaker_key = (
                    parent_speaker_key_by_item_id.get(int(parent_item_id), "")
                    if parent_item_id is not None
                    else ""
                )
                reply_parent_text = (
                    parent_text_by_item_id.get(int(parent_item_id), "")
                    if parent_item_id is not None
                    else ""
                )

                ref_key = f"{platform}:source:{src_id}:item:{item_id}:rev:{rev_id}:frag:{fid}"
                card_source_refs.append(ref_key)
                frag_id_to_ref[fid] = ref_key
                obs_time = (
                    collected_at
                    if isinstance(collected_at, dt.datetime)
                    else (row[6] or row[5] or dt.datetime.now(dt.timezone.utc))
                )
                frag_ts_map[fid] = obs_time
                frag_meta_map[fid] = {
                    "source_id": src_id,
                    "source_item_id": item_id,
                    "source_item_revision_id": rev_id,
                    "source_item_context_text": own_item_text,
                    "source_role": src_role or "unknown",
                    "observed_at": obs_time,
                    "sent_at": sent_at,
                    "source_ref": ref_key,
                    "source_text": ftext,
                    "reply_parent_context_text": reply_parent_text,
                    "reply_parent_item_id": (
                        int(parent_item_id)
                        if parent_item_id is not None and reply_parent_text
                        else None
                    ),
                    "speaker_key": speaker_key,
                    "reply_parent_speaker_key": reply_parent_speaker_key,
                }

                if ref_key not in records:
                    link = canon_url or src_url or f"https://t.me/{str(src_ext_id).lstrip('@')}"
                    msg = Message(
                        text=ftext,
                        sender=author_name or src_name or "unknown",
                        timestamp=obs_time,
                        link=link,
                        channel_id=str(src_ext_id or src_id),
                        channel_name=src_name or platform,
                    )
                    records[ref_key] = SourceRecord(
                        ref=ref_key,
                        message=msg,
                        source_type=src_role or "unknown",
                    )

            # Build PublicationEvidence items
            from src.processing.operational_semantics import normalize_berdyansk_toponyms
            from src.publication.evidence import (
                SERVICE_SUBJECT_FAMILY_BY_KEY,
                PublicationEvidence,
                ServiceSubjectHint,
            )

            if payload and payload.evidence_items:
                for item_idx, evi in enumerate(payload.evidence_items):
                    service_subject_hint = None
                    if evi.kind == "service_access" and evi.service_state is not None:
                        service_state = evi.service_state
                        service_subject_hint = ServiceSubjectHint(
                            subject_key=service_state.subject_key,
                            subject_label=service_state.subject_label,
                            family=SERVICE_SUBJECT_FAMILY_BY_KEY.get(service_state.subject_key),
                            state=service_state.state.upper(),
                            location=service_state.location,
                        )
                    for fid in evi.source_fragment_ids:
                        if fid in frag_meta_map:
                            meta = frag_meta_map[fid]
                            evi_id = f"story:{inp.story_id}:evidence:{item_idx}:frag:{fid}"
                            all_evidence[evi_id] = PublicationEvidence(
                                evidence_id=evi_id,
                                story_id=inp.story_id,
                                text=normalize_berdyansk_toponyms(evi.text),
                                source_text=str(meta["source_text"]),
                                kind=evi.kind,
                                publication_use=evi.publication_use,
                                fragment_id=fid,
                                source_ref=meta["source_ref"],
                                source_id=meta["source_id"],
                                source_item_id=meta["source_item_id"],
                                source_item_revision_id=meta["source_item_revision_id"],
                                source_item_context_text=meta["source_item_context_text"],
                                source_role=meta["source_role"],
                                observed_at=meta["observed_at"],
                                sent_at=meta.get("sent_at"),
                                reply_parent_context_text=meta["reply_parent_context_text"],
                                reply_parent_item_id=meta["reply_parent_item_id"],
                                speaker_key=str(meta["speaker_key"]),
                                reply_parent_speaker_key=str(meta["reply_parent_speaker_key"]),
                                service_subject_hint=service_subject_hint,
                            )
            elif frag_rows:
                facts = payload.key_facts if (payload and payload.key_facts) else []
                if facts:
                    for f_idx, fact in enumerate(facts):
                        for fid, meta in frag_meta_map.items():
                            evi_id = f"story:{inp.story_id}:evidence:{f_idx}:frag:{fid}"
                            all_evidence[evi_id] = PublicationEvidence(
                                evidence_id=evi_id,
                                story_id=inp.story_id,
                                text=normalize_berdyansk_toponyms(fact),
                                source_text=str(meta["source_text"]),
                                kind="established_fact",
                                publication_use="PUBLISH",
                                fragment_id=fid,
                                source_ref=meta["source_ref"],
                                source_id=meta["source_id"],
                                source_item_id=meta["source_item_id"],
                                source_item_revision_id=meta["source_item_revision_id"],
                                source_item_context_text=meta["source_item_context_text"],
                                source_role=meta["source_role"],
                                observed_at=meta["observed_at"],
                                sent_at=meta.get("sent_at"),
                                reply_parent_context_text=meta["reply_parent_context_text"],
                                reply_parent_item_id=meta["reply_parent_item_id"],
                                speaker_key=str(meta["speaker_key"]),
                                reply_parent_speaker_key=str(meta["reply_parent_speaker_key"]),
                            )
                else:
                    for fid, meta in frag_meta_map.items():
                        evi_id = f"story:{inp.story_id}:evidence:0:frag:{fid}"
                        all_evidence[evi_id] = PublicationEvidence(
                            evidence_id=evi_id,
                            story_id=inp.story_id,
                            text=normalize_berdyansk_toponyms(str(meta["source_text"])),
                            source_text=str(meta["source_text"]),
                            kind="established_fact",
                            publication_use="PUBLISH",
                            fragment_id=fid,
                            source_ref=meta["source_ref"],
                            source_id=meta["source_id"],
                            source_item_id=meta["source_item_id"],
                            source_item_revision_id=meta["source_item_revision_id"],
                            source_item_context_text=meta["source_item_context_text"],
                            source_role=meta["source_role"],
                            observed_at=meta["observed_at"],
                            sent_at=meta.get("sent_at"),
                            reply_parent_context_text=meta["reply_parent_context_text"],
                            reply_parent_item_id=meta["reply_parent_item_id"],
                            speaker_key=str(meta["speaker_key"]),
                            reply_parent_speaker_key=str(meta["reply_parent_speaker_key"]),
                        )

            # 3. Build StoryCard
            headline = (
                payload.headline
                if payload and payload.headline
                else (row[1] or row[3] or f"Событие #{inp.story_id}")
            )
            digest_summary = (
                payload.digest_summary
                if payload and payload.digest_summary
                else (row[2] or row[3] or "")
            )
            headline = normalize_berdyansk_toponyms(headline)
            digest_summary = normalize_berdyansk_toponyms(digest_summary)

            fallback_refs = card_source_refs or [f"story:{inp.story_id}"]

            hard_facts: list[StoryElement] = []
            community_evidence: list[StoryElement] = []
            useful_details: list[StoryElement] = []
            uncertainties: list[Uncertainty] = []

            if payload and payload.evidence_items:
                for evi in payload.evidence_items:
                    if evi.publication_use == "EXCLUDE":
                        continue
                    source_refs = [
                        frag_id_to_ref[fid]
                        for fid in evi.source_fragment_ids
                        if fid in frag_id_to_ref
                    ] or fallback_refs
                    if evi.kind == "resident_question":
                        uncertainties.append(
                            Uncertainty(
                                text=evi.text,
                                basis="resident_question",
                                related_source_refs=source_refs,
                            )
                        )
                        continue
                    if evi.publication_use == "CONTEXT":
                        # CONTEXT stays in the internal evidence record; it is never a
                        # publishable StoryCard element or citable support.
                        continue
                    attribution = _attribution_for_refs(source_refs, records)
                    bucket, element = _evidence_story_element(
                        text=evi.text,
                        kind=evi.kind,
                        source_refs=source_refs,
                        attribution=attribution,
                    )
                    if bucket == "community_observations":
                        community_evidence.append(element)
                    elif bucket == "useful_details":
                        useful_details.append(element)
                    else:
                        hard_facts.append(element)
            else:
                hard_facts = [
                    StoryElement(
                        text=fact,
                        source_refs=fallback_refs,
                        status="established",
                    )
                    for fact in (payload.key_facts if payload else [])
                ]

            effective_observations: tuple[OperationalObservationPayload, ...] = ()
            story_observations_with_time: list[
                tuple[OperationalObservationPayload, dt.datetime, Sequence[str]]
            ] = []
            if payload:
                derived = derive_operational_observations(payload)
                if derived:
                    effective_observations = derived
                elif payload.operational_observations:
                    effective_observations = payload.operational_observations

            op_obs_elements: list[StoryElement] = []
            if effective_observations:
                for obs in effective_observations:
                    obs_refs = [
                        frag_id_to_ref[fid]
                        for fid in obs.source_fragment_ids
                        if fid in frag_id_to_ref
                    ]
                    if not obs_refs:
                        obs_refs = fallback_refs

                    obs_parts = []
                    if obs.subject_label:
                        obs_parts.append(f"[{obs.subject_label}]")
                    loc_ent = ": ".join([p for p in (obs.location, obs.entity) if p])
                    if loc_ent:
                        obs_parts.append(loc_ent)
                    state_det = " — ".join([p for p in (obs.state, obs.detail) if p])
                    if state_det:
                        obs_parts.append(state_det)
                    obs_text = " ".join(obs_parts) if obs_parts else obs.detail
                    if obs_text and obs_text.strip():
                        op_obs_elements.append(
                            StoryElement(
                                text=obs_text.strip(),
                                source_refs=obs_refs,
                                status="attributed",
                                areas=[obs.location] if obs.location else [],
                            )
                        )

                    # Expand multi-fragment observation into separately timestamped entries
                    for fid in obs.source_fragment_ids:
                        if fid in frag_ts_map:
                            f_ref = [frag_id_to_ref[fid]] if fid in frag_id_to_ref else obs_refs
                            story_observations_with_time.append((obs, frag_ts_map[fid], f_ref))
                    if not obs.source_fragment_ids:
                        obs_ts = (
                            row[6]
                            if isinstance(row[6], dt.datetime)
                            else dt.datetime.now(dt.timezone.utc)
                        )
                        story_observations_with_time.append((obs, obs_ts, obs_refs))

            legacy_community_observations = [
                StoryElement(
                    text=obs,
                    source_refs=fallback_refs,
                    status="attributed",
                )
                # LLM-written prose is used only when no evidence records exist; with
                # evidence, it could re-publish a CONTEXT item as citable text.
                for obs in (
                    payload.community_observations if payload and not payload.evidence_items else ()
                )
            ]

            importance = "high" if payload and payload.urgency in ("critical", "high") else "medium"
            # Check if this story is a pure operational update
            if effective_observations:
                has_non_op_evidence = any(
                    evi.kind not in ("service_access", "utility_status")
                    and evi.publication_use == "PUBLISH"
                    for evi in (payload.evidence_items if payload else [])
                )
                cat = (payload.category or "").lower() if payload else ""
                tags = {t.lower() for t in payload.tags} if payload else set()
                is_utility_domain = (
                    cat
                    in (
                        "utilities",
                        "municipal_service",
                        "municipal_infrastructure",
                        "transport",
                        "banking",
                        "telecom",
                    )
                    or bool(
                        tags.intersection(
                            {
                                "utilities",
                                "жкх",
                                "коммуналка",
                                "водоснабжение",
                                "электроснабжение",
                                "газоснабжение",
                                "транспорт",
                                "связь",
                            }
                        )
                    )
                    or cat == ""
                )
                if is_utility_domain and not has_non_op_evidence:
                    pure_op_story_ids.add(inp.story_id)

            from src.publication.story_quality import validate_story_publication_eligibility

            fallback_text = row[1] or row[2] or row[3] or ""
            is_eligible, reject_reason = validate_story_publication_eligibility(
                payload, fallback_text=fallback_text
            )
            should_emit_card = is_eligible
            if not should_emit_card:
                logger.info(
                    "Story %s excluded from publication cards: %s",
                    inp.story_id,
                    reject_reason,
                )

            if should_emit_card:
                # Keep the operational rollup aligned with the cards that can
                # actually be published. Otherwise a rejected story's derived
                # observation can become an unmapped required digest fact.
                all_observations_with_time.extend(story_observations_with_time)
                story_kind = "operational_status" if inp.story_id in pure_op_story_ids else ""
                card = StoryCard(
                    id=f"story:{inp.story_id}",
                    topic=headline,
                    importance=importance,
                    summary=digest_summary or headline,
                    tags=list(payload.tags) if payload else [],
                    rubric_id="",
                    category=payload.category if payload else "",
                    story_kind=story_kind,
                    representative_source_refs=card_source_refs,
                    hard_facts=hard_facts,
                    community_observations=community_evidence
                    + legacy_community_observations
                    + op_obs_elements,
                    useful_details=useful_details,
                    uncertainties=uncertainties,
                )
                story_cards.append(card)

        # Build CitySituationRollup for digest publication runs
        city_rollup = None
        if run is not None and run.publication_type in (
            "digest_grouped",
            "digest_channel",
            "digest",
        ):
            if all_observations_with_time:
                from src.domain.operational_state import resolve_operational_states
                from src.publication.city_situation import build_city_situation_rollup

                resolved_states = resolve_operational_states(all_observations_with_time)
                city_rollup = (
                    build_city_situation_rollup(resolved_states) if resolved_states else None
                )

        # Build ArticleEditorialContext for article runs
        article_ctx = None
        edition_slug = ""
        if run is not None and run.publication_type in ARTICLE_PUBLICATION_TYPES:
            eligibility = await self.repo.get_eligibility_policy_by_id(
                conn, run.eligibility_policy_id
            )
            if eligibility is None:
                raise ValueError(f"eligibility policy {run.eligibility_policy_id} not found")

            lookback_raw = eligibility.config.get("lookback_hours")
            if isinstance(lookback_raw, bool) or not isinstance(lookback_raw, (int, float)):
                raise ValueError("frozen eligibility policy missing numeric lookback_hours")
            lookback_hours = int(lookback_raw)
            if lookback_hours <= 0:
                raise ValueError("frozen lookback_hours must be positive")

            from src.domain.operational_state import ResolvedObservation, _parse_iso_ts
            from src.publication.article_context import (
                ArticleSelectionSignal,
                PublicationWindow,
                build_article_editorial_context,
            )

            sel_signals: dict[str, ArticleSelectionSignal] = {}
            for inp in inputs:
                sig = ArticleSelectionSignal(
                    story_id=f"story:{inp.story_id}",
                    intent=inp.presentation_intent or "brief",
                    rank=inp.rank,
                )
                sel_signals[f"story:{inp.story_id}"] = sig
                sel_signals[str(inp.story_id)] = sig

            resolved_obs_list: list[ResolvedObservation] = []
            for obs, obs_ts, o_refs in all_observations_with_time:
                eff_from = _parse_iso_ts(obs.effective_from)
                eff_until = _parse_iso_ts(obs.effective_until)
                resolved_obs_list.append(
                    ResolvedObservation(
                        observation=obs,
                        observed_at=obs_ts,
                        source_refs=tuple(o_refs),
                        effective_from=eff_from,
                        effective_until=eff_until,
                    )
                )
            edition_name = ""
            cur = await conn.execute(
                """
                SELECT e.name, e.timezone, e.slug
                FROM publication_runs pr
                JOIN editions e ON e.id = pr.edition_id
                WHERE pr.id = %s
                """,
                (run.id,),
            )
            ed_row = await cur.fetchone()
            edition_timezone = "UTC"
            if ed_row and ed_row[0]:
                edition_name = str(ed_row[0])
            if ed_row and ed_row[1]:
                edition_timezone = normalize_timezone_name(str(ed_row[1]))
            if ed_row and len(ed_row) > 2 and ed_row[2]:
                edition_slug = str(ed_row[2])

            review_plan = run_review_plan(run)
            if review_plan is not None:
                # The review window starts at the period's local start, even
                # when the chronicle completed after the scheduled slot.
                lookback_hours = review_window_hours(
                    review_plan, run.snapshot_at, review_zone(edition_timezone)
                )

            # The chained window starts where the previous issue ended; the same start
            # bounds candidate selection (AGENTS.md §0.7). Previously published
            # fragments are the previous daily article's claim trace.
            chained_window = None
            previously_published: frozenset[int] = frozenset()
            if window_spec is not None and run.publication_type in ARTICLE_PUBLICATION_TYPES:
                chained_window = PublicationWindow(
                    snapshot_at=run.snapshot_at,
                    lookback_start=window_spec.window_start,
                )
                if run.publication_type in PREVIOUSLY_PUBLISHED_EXCLUSION_TYPES:
                    previously_published = await self.repo.previously_published_fragment_ids(
                        conn, window_spec.previous_run_id
                    )

            article_ctx = build_article_editorial_context(
                cards=story_cards,
                evidence_items=list(all_evidence.values()),
                operational_observations=resolved_obs_list,
                source_records=records,
                snapshot_at=run.snapshot_at,
                lookback_hours=lookback_hours,
                publication_window=chained_window,
                edition_name=edition_name,
                edition_slug=edition_slug,
                edition_timezone=edition_timezone,
                selection_by_story=sel_signals,
                previously_published_fragment_ids=previously_published,
            )

            if review_plan is not None:
                from dataclasses import replace

                review_coverage = build_review_coverage_plan(review_plan, article_ctx)
                article_ctx = replace(
                    article_ctx,
                    coverage_plan=review_coverage,
                    period_review_kind=str(review_plan.get("kind") or ""),
                    period_review_note=review_writer_note(review_plan),
                    period_review_reminder=review_writer_reminder(review_plan),
                    period_outline=render_review_outline(review_plan, review_coverage),
                )
            elif run.publication_type == "weekly_article" and story_cards:
                from dataclasses import replace

                from src.publication.story_threads import (
                    build_longitudinal_coverage_plan,
                    cluster_stories_into_threads,
                    extract_story_thread_maps,
                )

                story_dates_map, story_sups_map = extract_story_thread_maps(
                    article_ctx.support_index
                )
                threads = cluster_stories_into_threads(
                    cards=story_cards,
                    story_dates=story_dates_map,
                    story_support_ids=story_sups_map,
                )
                since = run.snapshot_at - dt.timedelta(hours=lookback_hours)
                anchor_pubs = []
                if include_anchor_publications:
                    try:
                        anchor_pubs = await self.repo.query_anchor_publications(
                            conn,
                            edition_id=run.edition_id,
                            since=since,
                            until=run.snapshot_at,
                        )
                    except Exception:
                        anchor_pubs = []

                longitudinal_plan = build_longitudinal_coverage_plan(
                    threads, anchor_pubs=anchor_pubs
                )
                article_ctx = replace(article_ctx, coverage_plan=longitudinal_plan)

        analysis = EditorialAnalysis(
            cards=story_cards,
            city_situation=city_rollup,
            evidence=all_evidence,
            article_context=article_ctx,
        )
        if run is not None and run.publication_type in DIGEST_PUBLICATION_TYPES:
            from dataclasses import replace

            from src.publication.digest_reporting_context import annotate_digest_reporting_window
            from src.publication.digest_source_material import project_digest_source_material

            policy_id = getattr(run, "eligibility_policy_id", None)
            eligibility = (
                await self.repo.get_eligibility_policy_by_id(conn, policy_id)
                if policy_id is not None
                else None
            )
            raw_hours = eligibility.config.get("lookback_hours") if eligibility else None
            hours = raw_hours if isinstance(raw_hours, (int, float)) else None
            if window_spec is not None and run is not None:
                # Reporting-window role must agree with the chained candidate window.
                hours = (run.snapshot_at - window_spec.window_start).total_seconds() / 3600
            analysis = replace(
                analysis,
                evidence=annotate_digest_reporting_window(
                    analysis.evidence,
                    snapshot_at=run.snapshot_at,
                    lookback_hours=hours,
                ),
            )
            analysis = project_digest_source_material(analysis)
        bundle = PreparedBundle(
            records=records,
            prompt_text="",
            total_messages=len(records),
            candidate_count=len(analysis.cards),
        )

        return FrozenEditorialInput(
            analysis=analysis,
            writer_bundle=bundle,
            run_id=run_id,
            edition_slug=edition_slug,
        )


def format_event_digest_grouped(editorial_input: FrozenEditorialInput) -> str:
    """Render structured telegram HTML digest from Event-First StoryCards."""
    cards = editorial_input.analysis.cards
    if not cards:
        return "<b>Главные события дня</b>\n\nСобытий не зафиксировано."

    lines = ["<b>Главные события дня</b>\n"]
    for i, card in enumerate(cards, start=1):
        lines.append(f"<b>{i}. {card.topic}</b>")
        if card.summary:
            lines.append(f"{card.summary}")
        if card.hard_facts:
            for fact_elem in card.hard_facts[:3]:
                lines.append(f" • {fact_elem.text}")
        lines.append("")

    return "\n".join(lines).strip()
