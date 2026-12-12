"""Editorial and publication configuration schemas."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

_DIGEST_RUBRIC_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
EVENT_PIPELINE_MODES = ("event_first",)
ALLOWED_REASONING_EFFORTS = {"none", "low", "medium", "high"}


@dataclass
class DigestGroupConfig:
    """Configuration for a single digest topic group."""

    name: str
    description: str
    prompt_extra: str = ""  # appended to system prompt for channels in this group


@dataclass(frozen=True)
class DigestRubricConfig:
    """Configuration for a single digest presentation rubric."""

    id: str
    name: str
    description: str
    emoji: str = ""
    fallback: bool = False


DEFAULT_DIGEST_RUBRIC = DigestRubricConfig(
    id="other",
    name="Другое",
    description="Важные локальные события",
    emoji="📌",
    fallback=True,
)


@dataclass(frozen=True)
class DigestRubricsConfig:
    """Edition-level configuration for digest display rubrics."""

    min_similarity: float = 0.38
    items: tuple[DigestRubricConfig, ...] = (DEFAULT_DIGEST_RUBRIC,)

    @property
    def fallback(self) -> DigestRubricConfig:
        matches = [item for item in self.items if item.fallback]
        if len(matches) != 1:
            raise ValueError("digest_rubrics must contain exactly one fallback rubric")
        return matches[0]


@dataclass(frozen=True)
class EditionScopeConfig:
    name: str
    focus_places: tuple[str, ...]
    direct_impact_only: bool = True
    notes: tuple[str, ...] = ()


@dataclass
class ArticleConfig:
    """Configuration for daily editorial article generation."""

    enabled: bool = True
    schedule_time: str = "20:00"
    lookback_hours: int = 24
    author_name: str = "Бердянск Новости"
    fallback_save_dir: str = "data/articles"
    prompt_template: str = "src/prompts/news_style.md"
    generation_retries: int = 2  # Deprecated: retained for schema backwards compatibility
    generation_retry_delay: float = 1.0  # Deprecated: retained for schema backwards compatibility
    editorial_max_output_tokens: int = 65_536
    editorial_planner_max_output_tokens: int = 65_536
    editorial_analysis_max_output_tokens: int = 65_536
    editorial_analysis_compact_max_output_tokens: int = 16_384
    editorial_writer_max_output_tokens: int = 65_536
    editorial_audit_max_output_tokens: int = 32_768
    editorial_repair_max_output_tokens: int = 8_192
    editorial_api_timeout: int = 300
    article_generation_timeout_seconds: int = 1200
    # Period reviews (AGENTS.md §0.12) read many more Stories than a daily article.
    period_review_generation_timeout_seconds: int = 10800
    telegraph_access_token: str | None = None
    save_debug_artifacts: bool = False
    debug_artifact_dir: str = "data/debug/editorial"
    temperature: float | None = None


@dataclass
class ArticleScheduleConfig:
    """Configuration for periodic longitudinal articles (weekly through yearly)."""

    enabled: bool = True
    schedule_day: str | int = "sunday"  # "sunday" or 1
    schedule_time: str = "19:00"
    target_word_count: int = 2000
    lookback_hours: int = 168
    # Months (1-12) a period review publishes in; empty means every month.
    schedule_months: tuple[int, ...] = ()


@dataclass(frozen=True)
class EventPipelineConfig:
    """Cost-bounded event-first processing pipeline configuration."""

    mode: Literal["event_first"] = "event_first"
    background_authority_enabled: bool = False

    fragment_max_chars: int = 1200
    active_window_hours: int = 72
    join_similarity: float = 0.84
    max_cluster_candidates: int = 20
    # A chat remark this short joins a Story through its reply link or its
    # conversation; its vector alone would match any text sharing one word.
    thin_fragment_routing_enabled: bool = True
    thin_fragment_max_content_words: int = 2
    thin_fragment_near_identical_similarity: float = 0.95
    thin_fragment_conversation_minutes: int = 30
    conversation_timeline_enabled: bool = True
    conversation_timeline_messages_before: int = 10
    conversation_timeline_messages_after: int = 3
    conversation_timeline_max_gap_minutes: int = 45
    conversation_timeline_max_lines: int = 60
    conversation_timeline_line_chars: int = 140
    embedding_batch_size: int = 128
    direct_analysis_min_fragments: int = 3
    direct_analysis_min_unique_sources: int = 2
    triage_batch_size: int = 10
    triage_max_output_tokens: int = 12_288
    triage_reasoning_effort: str | None = "low"
    analysis_max_output_tokens: int = 8_192
    analysis_reasoning_effort: str | None = "low"
    triage_max_attempts_per_assignment: int = 2
    analysis_max_attempts_per_assignment: int = 2
    triage_excerpt_chars: int = 320
    triage_min_ignore_confidence: float = 0.95
    analysis_quiet_seconds: int = 120
    analysis_min_interval_seconds: int = 600
    analysis_min_new_fragments: int = 3
    analysis_max_calls_per_story_per_hour: int = 4
    provider_retry_backoff_seconds: int = 300
    provider_retry_backoff_max_seconds: int = 3_600
    analysis_max_input_chars: int = 24000
    representative_fragment_limit: int = 16
    rich_analysis_max_calls_per_cycle: int = 40
    event_processing_cycle_lease_seconds: int = 600
    revision_claim_lease_seconds: int = 1_800
    authority_coordination_lease_seconds: int = 10
    event_processing_stage_lease_seconds: int = 600
    authority_provider_timeout_seconds: int = 540
    # A JSON answer that never arrives is a transport failure, not a Story verdict.
    # 0 disables the re-ask. Re-asks start only with this much stage time left.
    envelope_retries: int = 2
    envelope_retry_min_seconds: int = 45
    # A Story whose answers degenerate this many cycles in a row is exhausted.
    degenerate_max_attempts: int = 6
    authority_shard_count: int = 1
    triage_max_input_chars: int = 48_000
    triage_split_max_extra_calls_per_cycle: int = 8
    # Pace the background Gate: a background batch starts this long after it is
    # queued, both for the backlog chain and for new material. 0 keeps it unpaced.
    # The publication batch is never paced.
    triage_interval_seconds: int = 0
    # Re-send each invalid story alone within the same cycle. Off: invalid stories
    # go straight to the ordinary batch retry (no extra single-story call).
    triage_singleton_recovery_enabled: bool = True
    live_batch_size: int = 100
    backfill_batch_size: int = 500
    revision_processing_batch_size: int = 50

    def __post_init__(self) -> None:
        if not 1 <= self.triage_batch_size <= 10:
            raise ValueError("triage_batch_size must be between 1 and 10")
        if not 1 <= self.authority_shard_count <= 16:
            raise ValueError("authority_shard_count must be between 1 and 16")
        if not 1 <= self.revision_processing_batch_size <= 500:
            raise ValueError("revision_processing_batch_size must be between 1 and 500")
        for field_name in (
            "triage_max_output_tokens",
            "triage_max_input_chars",
            "analysis_max_output_tokens",
            "triage_max_attempts_per_assignment",
            "analysis_max_attempts_per_assignment",
            "provider_retry_backoff_max_seconds",
            "event_processing_cycle_lease_seconds",
            "authority_coordination_lease_seconds",
            "event_processing_stage_lease_seconds",
            "authority_provider_timeout_seconds",
            "triage_split_max_extra_calls_per_cycle",
            "envelope_retry_min_seconds",
            "degenerate_max_attempts",
        ):
            if getattr(self, field_name) <= 0:
                raise ValueError(f"{field_name} must be positive")
        if self.envelope_retries < 0:
            raise ValueError("envelope_retries must not be negative")
        for field_name in ("triage_reasoning_effort", "analysis_reasoning_effort"):
            effort = getattr(self, field_name)
            if effort is not None and effort not in ALLOWED_REASONING_EFFORTS:
                raise ValueError(
                    f"{field_name} must be one of {sorted(ALLOWED_REASONING_EFFORTS)} or null"
                )
        if self.authority_provider_timeout_seconds >= self.event_processing_stage_lease_seconds:
            raise ValueError(
                "authority_provider_timeout_seconds must be strictly below "
                "event_processing_stage_lease_seconds"
            )


@dataclass(frozen=True)
class PublicationEditorialConfig:
    """Editorial parameters for publication digests and articles."""

    conflict_window_minutes: int = 90
    article_min_words: int = 800
    article_max_words: int = 2200
    article_min_sections: int = 3
    article_max_sections: int = 8
    article_max_direct_quotes: int = 4

    article_claim_min_content_coverage: float = 0.50
    digest_narrative_mode: str = "deterministic"
    digest_writer_material_format: str = "legacy"
    digest_editor_scope: str = "targeted_items"
    digest_narrative_max_cards_per_block: int = 6

    digest_narrative_max_output_tokens: int = 2800
    digest_narrative_timeout_seconds: int = 120
    selection_max_output_tokens: int = 4096
    selection_reasoning_effort: str | None = "low"
    digest_city_situation_max_items: int = 7
    digest_city_situation_max_details_per_item: int = 2
    digest_city_situation_max_positive_items: int = 2
    article_allow_deterministic_fallback: bool = False
    digest_allow_deterministic_fallback: bool = False
    article_editor_enabled: bool = False
    article_editor_max_attempts: int = 3
    article_editor_reasoning_effort: str | None = "none"
    # Digest writer/editor and running-story memory. Reasoning tokens count
    # against max_tokens, so an enabled level adds this headroom to the call.
    digest_writer_reasoning_effort: str | None = "none"
    digest_editor_reasoning_effort: str | None = "none"
    situation_memory_reasoning_effort: str | None = "none"
    # Storyline chronicle behind period reviews (AGENTS.md §0.12).
    chronicle_enabled: bool = False
    chronicle_reasoning_effort: str | None = "none"
    # None keeps the global settings.reasoning_effort for the article writer.
    article_writer_reasoning_effort: str | None = None
    # Period reviews (AGENTS.md §0.12) read a whole month or more; None keeps the daily writer level.
    period_review_writer_reasoning_effort: str | None = None
    reasoning_headroom_tokens: int = 12000

    def __post_init__(self) -> None:
        if self.conflict_window_minutes <= 0:
            raise ValueError("conflict_window_minutes must be positive")
        if self.article_min_words <= 0 or self.article_max_words <= 0:
            raise ValueError("article word limits must be positive")
        if self.article_min_words > self.article_max_words:
            raise ValueError("article_min_words cannot be greater than article_max_words")
        if self.article_min_sections <= 0 or self.article_max_sections <= 0:
            raise ValueError("article section limits must be positive")
        if self.article_min_sections > self.article_max_sections:
            raise ValueError("article_min_sections cannot be greater than article_max_sections")
        if self.article_max_direct_quotes < 0:
            raise ValueError("article_max_direct_quotes cannot be negative")
        if not (0.5 <= self.article_claim_min_content_coverage <= 1.0):
            raise ValueError("article_claim_min_content_coverage must be between 0.5 and 1.0")
        if self.digest_narrative_mode not in ("deterministic", "single_call", "journalistic"):
            raise ValueError(
                f"digest_narrative_mode must be 'deterministic', 'single_call', or 'journalistic', got {self.digest_narrative_mode!r}"
            )
        if self.digest_writer_material_format not in ("legacy", "compact_v1", "source_grouped_v1"):
            raise ValueError(
                "digest_writer_material_format must be legacy, compact_v1, or source_grouped_v1"
            )
        if self.digest_editor_scope not in ("targeted_items", "thematic_blocks"):
            raise ValueError("digest_editor_scope must be targeted_items or thematic_blocks")
        if self.digest_narrative_max_cards_per_block <= 0:
            raise ValueError("digest_narrative_max_cards_per_block must be a positive integer")
        if self.digest_narrative_max_output_tokens <= 0:
            raise ValueError("digest_narrative_max_output_tokens must be a positive integer")
        if self.digest_narrative_max_output_tokens > 4096:
            raise ValueError("digest_narrative_max_output_tokens must be at most 4096")
        if self.digest_narrative_timeout_seconds <= 0:
            raise ValueError("digest_narrative_timeout_seconds must be a positive integer")
        if self.selection_max_output_tokens <= 0:
            raise ValueError("selection_max_output_tokens must be a positive integer")
        for field_name in (
            "selection_reasoning_effort",
            "article_editor_reasoning_effort",
            "digest_writer_reasoning_effort",
            "digest_editor_reasoning_effort",
            "situation_memory_reasoning_effort",
            "chronicle_reasoning_effort",
            "article_writer_reasoning_effort",
            "period_review_writer_reasoning_effort",
        ):
            effort = getattr(self, field_name)
            if effort is not None and effort not in ALLOWED_REASONING_EFFORTS:
                raise ValueError(
                    f"{field_name} must be one of {sorted(ALLOWED_REASONING_EFFORTS)} or null"
                )
        if not (1 <= self.digest_city_situation_max_items <= 12):
            raise ValueError("digest_city_situation_max_items must be between 1 and 12")
        if not (1 <= self.digest_city_situation_max_details_per_item <= 4):
            raise ValueError("digest_city_situation_max_details_per_item must be between 1 and 4")
        if not (0 <= self.digest_city_situation_max_positive_items <= 4):
            raise ValueError("digest_city_situation_max_positive_items must be between 0 and 4")
