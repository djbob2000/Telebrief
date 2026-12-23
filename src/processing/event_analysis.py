"""Rich Event-level LLM analysis and verification service."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import psycopg

from src.ai_providers import classify_provider_failure
from src.domain.event_payload import (
    EventPayload,
    ensure_keep_publishability,
    normalize_question_evidence,
)
from src.domain.event_pipeline import SourceFragment
from src.domain.resident_clock import to_resident_time
from src.domain.stories import NewStoryRevision, StoryRevision
from src.llm_telemetry import llm_call_context
from src.processing.conversation import FIGURATIVE_REMARK_RULE
from src.processing.evidence_sampling import (
    FragmentWithContext,
    RepresentativeEvidenceSampler,
    SampledFragment,
)
from src.processing.fire_reading import (
    LIT_WINDOWS_VS_FIRE_RULES,
    unsupported_fire_reading,
)
from src.processing.operational_semantics import (
    ServiceStateAudit,
    has_unstructured_publish_service_access,
    normalize_service_state_evidence,
)
from src.processing.reply_parent_values import publish_items_with_parent_values
from src.processing.response_envelope import complete_json_envelope
from src.processing.street_reading import payload_reads_surname_as_street
from src.repositories.embeddings import _vec_to_list
from src.repositories.event_clusters import EventClusterRepository
from src.repositories.fragments import FragmentRepository
from src.repositories.stories import StoryRepository

logger = logging.getLogger(__name__)

ANALYSIS_VERSION = "v10"

_EVENT_ANALYSIS_SYSTEM_PROMPT = (
    """You are an expert investigative regional news editor.
Analyze the following chronological source fragments from multiple channels regarding a single local event.
Extract objective facts, distinguish official statements from community observations, highlight contradictions or uncertainties, and summarize the event.

SOURCE FRAGMENT OWNERSHIP:
- Each evidence_items.source_fragment_ids list must cite the exact input fragments whose own text directly supports every material part of that evidence item.
- Do not assign a fact from one fragment to a different fragment because they discuss the same event. When an item combines separate supported claims, cite the fragments that support those respective claims.
- A reply or remark that only generalizes or opines (for example "мало у кого остались рабочие печи", "многие давно забыли", "всем всё равно") without its own place, time, event, number or service state is conversational CONTEXT, not a PUBLISH community_report or a new Story. Short reports with a place and a state ("На Димитрова с водой печально") stay PUBLISH.
"""
    + FIGURATIVE_REMARK_RULE
    + """- Keep a reply's own statement separate from a parent or neighboring message. A line tagged REPLY-PARENT CONTEXT ONLY — NOT CITABLE may clarify the reply's subject or location only when it is the unique question the reply directly answers; it must never support the reply's status, duration, cause, number, or completion state.
- For a short yes/no reply, use it only when its linked parent is an unambiguous question that explicitly names the service; derive the answer's polarity from the reply itself and cite only the reply's own fragment ID. If the parent does not make the referent clear, do not infer what the reply means.
- Do not infer a fragment's service from its Story topic, headline, neighboring fragments, or message order. For every PUBLISH service_access or community_report item, each cited fragment must either name the service in its own text or be an elliptical reply directly linked to a parent that names the service; the reply itself must state the reported status or answer polarity and any claimed duration or concrete detail.
- A PUBLISH evidence item must make sense to a reader who sees only that item. Keep in it what happened or what the figure measures, the cause the source gives, and who says it. Never move the cause, the subject or the attribution into a CONTEXT item and leave a bare figure in PUBLISH.
- A direct, useful reply remains eligible for PUBLISH even when it is conversational, single-source, or elliptical. Use the unique parent question only to resolve its subject or location, cite only the reply, and preserve the reply's own status and details.
- Parent context is never evidence that any event or status occurred. A direct reply's own words remain citable under its own fragment ID; do not borrow a parent's event, status, duration, cause, number, or completion state to fill gaps in the reply. Never use a neighboring message or source metadata to interpret a reply.
- If the source does not support a detail, do not add that detail to evidence_items, key_facts, community_observations, digest_summary, or timeline_summary.
- A quoted price or price range establishes the stated cost only. Do not infer an increase, decrease, shortage, trend or comparison from that number. Directional claims require explicit source wording or a supported comparison with the same item, unit and conditions; preserve a speaker's claim as attributed. Apply this rule to every evidence item and summary field.

A Story reaches this rich-analysis stage only after Event-First retention has kept it. Rich analysis may express uncertainty through evidence kinds, community_observations, conflicts_or_uncertainties, and confidence_score, but must not reverse KEEP merely because the report is single-source, community-sourced, conversational, or unverified.

Tags are descriptive metadata, not digest sections. Use whatever concise terms best describe the event (3-8 short topic tags in Russian; open vocabulary; do not choose from a predefined taxonomy). Never force an event into a predefined city category.

"""
    + LIT_WINDOWS_VS_FIRE_RULES
    + """
SERVICE-STATE CONTRACT:
- Operational service truth exists only inside a PUBLISH evidence item with kind=service_access and a non-null service_state object.
- Do not create a separate operational observations array.
- service_state describes the external resident-facing service outcome, not the resident workaround mechanism.
- A generator, battery, private well, neighbor collection, charging action, VPN choice, fuel burden, or other coping action is not itself a resident-facing service state.
- If a workaround causes an explicitly stated service outcome, keep the coping action as separate evidence and attach service_state only to the evidence sentence that states the water/internet/banking/transport/etc. outcome.
- For UNAVAILABLE, DEGRADED, or RESTRICTED, expected_now MUST be true and the excerpts must establish that the service is expected to operate now or explicitly describe a current failure/restriction.
- Do not infer expected_now from the calendar or general season knowledge.
- For SCHEDULED, basis must be scheduled_change and effective_from is required.
- Valid basis values: normal_operation, direct_failure, degraded_access, explicit_restriction, scheduled_change.
- Broad regional totals or incidents that do not state a concrete consequence inside the edition focus area must not be promoted into local key_facts, service_access, or digest_summary merely because they share the edition's region.
- Chat-room jargon and source leaks are strictly forbidden: never use words like "перекличка", "в перекличках", "в чатах", "в каналах" in topic, tags, headline, digest_summary, or key_facts. Translate informal community check-ins into objective neutral language ("по сообщениям жителей", "по наблюдениям горожан", "сведения с мест").

Respond ONLY with a valid JSON object with the exact keys:
{
  "topic": "Concise topic label (e.g. Авария на водоводе в микрорайоне АКЗ)",
  "tags": ["3-8 short topic tags in Russian; open vocabulary; do not choose from a predefined taxonomy"],
  "urgency": "critical | high | normal | low",
  "publishability": "news | brief",
  "headline": "Professional informative headline in Russian",
  "digest_summary": "1-3 concise sentences summarizing what happened, who is affected, and current status",
  "key_facts": ["List of confirmed facts"],
  "evidence_items": [
    {
      "text": "Fact or service access detail",
      "kind": "established_fact | community_report | service_access | official_statement | commercial_offer | resident_question",
      "publication_use": "PUBLISH | CONTEXT | EXCLUDE",
      "source_fragment_ids": [101],
      "service_state": {
        "subject_key": "water_supply",
        "subject_label": "Водоснабжение",
        "dimension": "availability",
        "state": "UNAVAILABLE | AVAILABLE | DEGRADED | RESTRICTED | UNKNOWN | SCHEDULED",
        "location": "АКЗ",
        "entity": "водовод",
        "expected_now": true,
        "basis": "direct_failure | normal_operation | degraded_access | explicit_restriction | scheduled_change",
        "effective_from": "2026-08-30T08:00:00+00:00",
        "effective_until": "2026-08-30T17:00:00+00:00"
      }
    }
  ],
  "official_positions": [{"source": "Source name", "statement": "Summary of official position"}],
  "community_observations": ["Key citizen reports/observations"],
  "conflicts_or_uncertainties": ["Unclear, disputed, or contradictory details"],
  "affected_areas": ["List of streets, microdistricts, or city areas mentioned"],
  "timeline_summary": "Short timeline of developments",
  "confidence_score": 0.95
}
"""
)

EventAnalysisPayload = EventPayload


def format_analysis_fragment_excerpt(
    *,
    fragment_id: int,
    timestamp: str,
    role_tag: str,
    source_name: str,
    text: str,
    reply_parent_context_text: str | None = None,
) -> str:
    """Render one primary source fragment with an unambiguous evidence owner."""
    excerpt = (
        f"- [source_fragment_id={fragment_id} time={timestamp}] {role_tag} {source_name} "
        f"PRIMARY SOURCE TEXT: {text}"
    )
    parent_text = " ".join(str(reply_parent_context_text or "").split())[:200]
    if parent_text:
        excerpt += f"\n  [REPLY-PARENT CONTEXT ONLY — NOT CITABLE]: {parent_text}"
    return excerpt


def _normalize_analysis_payload(
    payload: EventPayload,
    sampled: Sequence[SampledFragment],
    *,
    edition_name: str | None = None,
) -> tuple[EventPayload, ServiceStateAudit]:
    """Normalize analysis against citable primary text and separate reply context."""
    primary_texts = {fragment.fragment_id: fragment.text_content for fragment in sampled}
    parent_contexts = {
        fragment.fragment_id: fragment.reply_parent_context_text
        for fragment in sampled
        if fragment.reply_parent_context_text.strip()
    }
    ready_payload = ensure_keep_publishability(
        normalize_question_evidence(payload), default="brief"
    )
    return normalize_service_state_evidence(
        ready_payload,
        primary_texts,
        reply_parent_context_by_fragment_id=parent_contexts,
        edition_name=edition_name,
    )


@dataclass(frozen=True)
class EventAnalysisOutcome:
    """Structured outcome separating semantic no-op from provider failure."""

    succeeded: bool
    revision: StoryRevision | None
    error_kind: str | None
    prompt_hash: str


class _DegenerateAnalysisAnswer(RuntimeError):
    """Every answer of one analysis call had no readable JSON; the story stays waiting."""


class EventAnalysisService:
    """Coordinates rich event analysis for dirty stories using ProviderCascade."""

    def __init__(
        self,
        ai_cascade: Any,
        sampler: RepresentativeEvidenceSampler | None = None,
        cluster_repo: EventClusterRepository | None = None,
        story_repo: StoryRepository | None = None,
        fragment_repo: FragmentRepository | None = None,
        model: str | None = None,
        logger_instance: logging.Logger | None = None,
        uow: Any | None = None,
        max_output_tokens: int = 8_192,
        reasoning_effort: str | None = "low",
        envelope_retries: int = 0,
        envelope_retry_min_seconds: float = 45.0,
    ) -> None:
        self.ai = ai_cascade
        self.envelope_retries = envelope_retries
        self.envelope_retry_min_seconds = envelope_retry_min_seconds
        self.sampler = sampler or RepresentativeEvidenceSampler()
        self.cluster_repo = cluster_repo or EventClusterRepository()
        self.story_repo = story_repo or StoryRepository()
        self.fragment_repo = fragment_repo or FragmentRepository()
        self.model = model or "default"
        self.logger = logger_instance or logger
        self.uow = uow
        self.max_output_tokens = max_output_tokens
        self.reasoning_effort = reasoning_effort

    async def analyze_story_outcome(
        self,
        conn: psycopg.AsyncConnection | None = None,
        story_id: int = 0,
        *,
        max_representative_fragments: int = 16,
        max_input_chars: int = 24000,
    ) -> EventAnalysisOutcome:
        """Run rich LLM event analysis for a story cluster and persist the new revision."""

        prompt_hash = ""

        @asynccontextmanager
        async def _get_conn():
            if conn is not None:
                yield conn
            elif self.uow is not None:
                async with self.uow.transaction() as c:
                    yield c
            else:
                raise ValueError("Either conn or uow must be provided for analyze_story")

        async with _get_conn() as read_conn:
            cluster_state = await self.cluster_repo.get_cluster_state(read_conn, story_id)
            if cluster_state is None:
                return EventAnalysisOutcome(
                    succeeded=False,
                    revision=None,
                    error_kind="story_not_found",
                    prompt_hash=prompt_hash,
                )

            # 1. Fetch all fragments for this story with metadata and embeddings
            cursor = await read_conn.execute(
                """
                SELECT f.id, f.source_item_revision_id, f.ordinal, f.text_content,
                       f.normalized_hash, f.fragmenter_version, f.is_candidate, f.drop_reason, f.created_at,
                       fev.embedding, s.id, s.name, COALESCE(s.role, s.kind, 'unknown'),
                       COALESCE(si.first_collected_at, f.created_at), reply_parent.text_content
                FROM story_fragments sf
                JOIN source_fragments f ON f.id = sf.fragment_id
                JOIN source_fragment_embeddings sfe ON sfe.fragment_id = f.id
                JOIN fragment_embedding_vectors fev ON fev.id = sfe.vector_id
                JOIN source_item_revisions sir ON sir.id = f.source_item_revision_id
                JOIN source_items si ON si.id = sir.source_item_id
                JOIN sources s ON s.id = si.source_id
                LEFT JOIN LATERAL (
                    SELECT parent_revision.text_content
                    FROM source_item_revisions parent_revision
                    WHERE parent_revision.source_item_id = si.parent_item_id
                      AND parent_revision.collected_at <= sir.collected_at
                    ORDER BY parent_revision.collected_at DESC, parent_revision.revision_no DESC
                    LIMIT 1
                ) reply_parent ON si.parent_item_id IS NOT NULL
                WHERE sf.story_id = %s
                ORDER BY sf.id ASC
                """,
                (story_id,),
            )

            contexts: list[FragmentWithContext] = []
            async for row in cursor:
                frag = SourceFragment(
                    id=int(row[0]),
                    source_item_revision_id=int(row[1]),
                    ordinal=int(row[2]),
                    text_content=str(row[3]),
                    normalized_hash=str(row[4]),
                    fragmenter_version=str(row[5]),
                    is_candidate=bool(row[6]),
                    drop_reason=row[7],
                    created_at=row[8],
                )
                vec = _vec_to_list(row[9])
                ctx = FragmentWithContext(
                    fragment=frag,
                    vector=vec,
                    source_id=int(row[10]),
                    source_name=str(row[11]),
                    source_type=str(row[12]),
                    timestamp=row[13],
                    reply_parent_context_text=" ".join(str(row[14] or "").split())[:200],
                )
                contexts.append(ctx)

            if not contexts:
                return EventAnalysisOutcome(
                    succeeded=False,
                    revision=None,
                    error_kind="no_evidence",
                    prompt_hash=prompt_hash,
                )

            # 3. Format prompt with geographic context
            cur_ed = await read_conn.execute(
                """
                SELECT e.slug, e.name
                FROM stories st
                JOIN editions e ON e.id = st.edition_id
                WHERE st.id = %s
                """,
                (story_id,),
            )
            row_ed = await cur_ed.fetchone()
            ed_slug = str(row_ed[0]) if row_ed else "unknown"
            ed_name = str(row_ed[1]) if row_ed and row_ed[1] else ed_slug.capitalize()

        evicted = sum(1 for ctx in contexts if not ctx.vector)
        if evicted or not cluster_state.centroid:
            # Retention evicts vectors only for Stories that are quiet and
            # clean; seeing them here means an old Story was marked dirty again.
            self.logger.warning(
                "Analysis of story %d runs with %d evicted fragment vectors "
                "(centroid present: %s); sampling falls back to source diversity",
                story_id,
                evicted,
                bool(cluster_state.centroid),
            )

        # 2. Sample representative fragments (CPU)
        sampled = self.sampler.sample_fragments(
            contexts,
            centroid=cluster_state.centroid,
            limit=max_representative_fragments,
        )
        if not sampled:
            return EventAnalysisOutcome(
                succeeded=False,
                revision=None,
                error_kind="no_evidence",
                prompt_hash=prompt_hash,
            )

        from src.domain.edition_geography import resolve_edition_geography

        geo_context = resolve_edition_geography(ed_slug, ed_name)

        prompt_lines = [
            geo_context.to_prompt_section(),
            "",
            "Source fragments for analysis:",
        ]
        for s in sampled:
            role_tag = "[OFFICIAL]" if s.is_official else f"[{s.source_type.upper()}]"
            time_str = to_resident_time(s.timestamp, ed_slug).strftime("%Y-%m-%d %H:%M (UTC%z)")
            prompt_lines.append(
                format_analysis_fragment_excerpt(
                    fragment_id=s.fragment_id,
                    timestamp=time_str,
                    role_tag=role_tag,
                    source_name=s.source_name,
                    text=s.text_content,
                    reply_parent_context_text=s.reply_parent_context_text,
                )
            )

        user_prompt = "\n".join(prompt_lines)
        if len(user_prompt) > max_input_chars:
            user_prompt = user_prompt[:max_input_chars]

        prompt_hash = hashlib.sha256(
            f"{_EVENT_ANALYSIS_SYSTEM_PROMPT}\n{user_prompt}".encode("utf-8")
        ).hexdigest()

        # 4. Prepare audit run info (written to DB after LLM call to avoid holding locks)
        provider_name = getattr(self.ai, "primary_provider_name", None) or getattr(
            self.ai, "provider_name", "ai_cascade"
        )
        model_name = getattr(self.ai, "model_name", None) or self.model or "default"

        # 5. Call LLM
        now = dt.datetime.now(dt.timezone.utc)
        try:

            async def request_analysis_answer() -> str:
                if hasattr(self.ai, "generate_text"):
                    return await self.ai.generate_text(
                        prompt=user_prompt,
                        system_prompt=_EVENT_ANALYSIS_SYSTEM_PROMPT,
                        temperature=0.2,
                        json_mode=True,
                        max_tokens=self.max_output_tokens,
                        reasoning_effort=self.reasoning_effort,
                    )
                if hasattr(self.ai, "chat_completion"):
                    return await self.ai.chat_completion(
                        messages=[
                            {"role": "system", "content": _EVENT_ANALYSIS_SYSTEM_PROMPT},
                            {"role": "user", "content": user_prompt},
                        ],
                        model=self.model,
                        temperature=0.2,
                        max_tokens=self.max_output_tokens,
                        reasoning_effort=self.reasoning_effort,
                        response_format={"type": "json_object"},
                    )
                raise TypeError(f"Unsupported AI provider type: {type(self.ai)}")

            with llm_call_context(stage="event_analysis", prompt_hash=prompt_hash, story_count=1):
                envelope = await complete_json_envelope(
                    request_analysis_answer,
                    ai=self.ai,
                    stage="event_analysis",
                    max_envelope_retries=self.envelope_retries,
                    retry_min_seconds=self.envelope_retry_min_seconds,
                    log_fields={"story_id": story_id, "prompt_hash": prompt_hash},
                )
            if envelope.degenerate:
                raise _DegenerateAnalysisAnswer("no readable JSON after the re-asks")
            raw_response = envelope.raw or ""

            # Parse JSON
            from src.utils import robust_extract_json

            parsed = robust_extract_json(raw_response)
            if not isinstance(parsed, dict):
                raise ValueError("event analysis response must be a JSON object")
            parsed["analysis_version"] = ANALYSIS_VERSION
            parsed["representative_fragment_ids"] = [s.fragment_id for s in sampled]
            parsed_payload = EventAnalysisPayload.from_dict(parsed)
            payload, service_audit = _normalize_analysis_payload(
                parsed_payload, sampled, edition_name=ed_name
            )
            if unsupported_fire_reading(
                payload,
                source_texts=[fragment.text_content for fragment in sampled],
                context_texts=[fragment.reply_parent_context_text for fragment in sampled],
            ):
                # Keep the Gate brief rather than publish lit windows as a fire.
                raise ValueError("event analysis read lit-up buildings as a fire")
            if publish_items_with_parent_values(
                payload,
                own_texts=[
                    *(fragment.text_content for fragment in sampled),
                    *(str(fragment.timestamp.day) for fragment in sampled),
                    *(str(to_resident_time(s.timestamp, ed_slug).day) for s in sampled),
                ],
                parent_texts=[fragment.reply_parent_context_text for fragment in sampled],
                place_names=(*geo_context.target_locations, *geo_context.district_locations),
            ):
                # Keep the Gate brief rather than publish another message's date.
                raise ValueError("event analysis took a value from a reply parent")
            if await payload_reads_surname_as_street(
                _get_conn,
                payload,
                own_texts=[fragment.text_content for fragment in sampled],
                source_ids={fragment.source_id for fragment in sampled},
                edition_slug=ed_slug,
            ):
                # Keep the Gate brief rather than publish a chat member as a street.
                raise ValueError("event analysis read a surname as a street")
            if service_audit.rejected_count > 0:
                self.logger.debug(
                    "Analysis normalized %s unsupported service claims/states for story %s: %s",
                    service_audit.rejected_count,
                    story_id,
                    service_audit.rejection_reasons,
                )
            if has_unstructured_publish_service_access(payload):
                self.logger.debug(
                    "Analysis story %s has unstructured publish service_access evidence",
                    story_id,
                )

            async with _get_conn() as write_conn:
                if not await self.cluster_repo.is_current_assignment(
                    write_conn,
                    story_id=story_id,
                    assignment_id=cluster_state.latest_assignment_id,
                ):
                    return EventAnalysisOutcome(
                        succeeded=False,
                        revision=None,
                        error_kind="superseded",
                        prompt_hash=prompt_hash,
                    )

                await write_conn.execute(
                    """
                    INSERT INTO story_event_analysis_runs (
                        story_id, latest_assignment_id, analysis_version, provider, model, prompt_hash,
                        input_fragment_count, input_chars, output_chars, status, completed_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'succeeded', now())
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        story_id,
                        cluster_state.latest_assignment_id,
                        ANALYSIS_VERSION,
                        str(provider_name),
                        str(model_name),
                        prompt_hash,
                        len(sampled),
                        len(user_prompt),
                        len(raw_response),
                    ),
                )

                # 6. Create new story revision with event_payload
                content_hash = hashlib.sha256(
                    json.dumps(payload.to_dict(), sort_keys=True).encode("utf-8")
                ).hexdigest()

                new_rev = NewStoryRevision(
                    current_state="active",
                    semantic_text=payload.digest_summary,
                    content_hash=content_hash,
                    created_at=now,
                    title=payload.headline,
                    summary=payload.digest_summary,
                    reason=f"event_analysis_{ANALYSIS_VERSION}",
                    event_payload=payload.to_dict(),
                )

                rev = await self.story_repo.create_revision_if_semantic_change(
                    write_conn,
                    story_id=story_id,
                    semantic_changed=True,
                    revision=new_rev,
                    event_assignment_id=cluster_state.latest_assignment_id,
                )

                if rev is None:
                    return EventAnalysisOutcome(
                        succeeded=False,
                        revision=None,
                        error_kind="superseded",
                        prompt_hash=prompt_hash,
                    )

                # 7. Update cluster state as analyzed
                await self.cluster_repo.update_cluster_analysis_analyzed(
                    write_conn,
                    story_id=story_id,
                    assignment_id=cluster_state.latest_assignment_id,
                    analyzed_at=now,
                )

                return EventAnalysisOutcome(
                    succeeded=True,
                    revision=rev,
                    error_kind=None,
                    prompt_hash=prompt_hash,
                )
        except Exception as exc:
            try:
                async with _get_conn() as err_conn:
                    await err_conn.execute(
                        """
                        INSERT INTO story_event_analysis_runs (
                            story_id, latest_assignment_id, analysis_version, provider, model, prompt_hash,
                            input_fragment_count, input_chars, status, error_kind, completed_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'failed', %s, now())
                        """,
                        (
                            story_id,
                            cluster_state.latest_assignment_id,
                            ANALYSIS_VERSION,
                            str(provider_name),
                            str(model_name),
                            prompt_hash,
                            len(sampled),
                            len(user_prompt),
                            type(exc).__name__,
                        ),
                    )
            except Exception as log_exc:
                self.logger.warning("Failed to record failed analysis run: %s", log_exc)
            self.logger.warning("Event analysis failed for story %s: %s", story_id, exc)
            return EventAnalysisOutcome(
                succeeded=False,
                revision=None,
                error_kind=(
                    "degenerate_envelope"
                    if isinstance(exc, _DegenerateAnalysisAnswer)
                    else classify_provider_failure(exc)
                ),
                prompt_hash=prompt_hash,
            )

    async def analyze_story(
        self,
        conn: psycopg.AsyncConnection | None = None,
        story_id: int = 0,
        *,
        max_representative_fragments: int = 16,
        max_input_chars: int = 24000,
    ) -> StoryRevision | None:
        """Compatibility wrapper returning only the persisted revision."""
        outcome = await self.analyze_story_outcome(
            conn,
            story_id,
            max_representative_fragments=max_representative_fragments,
            max_input_chars=max_input_chars,
        )
        return outcome.revision
