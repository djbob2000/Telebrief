"""Policy service for publication eligibility, editorial selection, and writer versions."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import psycopg

from src.publication.digest_contracts import DIGEST_ELIGIBILITY_VERSION, DIGEST_PUBLICATION_TYPES
from src.publication.errors import UnsupportedFrozenSemanticVersion
from src.publication.models import (
    PublicationPolicySet,
)
from src.publication.narrative_contract import DIGEST_NARRATIVE_PROMPT_VERSION
from src.publication.repository import PublicationPolicyRepository

logger = logging.getLogger(__name__)

DIGEST_EDITORIALIZER_PROMPT_VERSION = "digest-editorializer-v22-item-cohesion"
DIGEST_EDITOR_PROMPT_VERSION = "digest-editor-v6-unsupported-quote-repair"

ARTICLE_PUBLICATION_TYPES: frozenset[str] = frozenset(
    {
        "daily_article",
        "article",
        "weekly_article",
        "monthly_article",
        "quarterly_article",
        "half_year_article",
        "yearly_article",
    }
)

DEFAULT_ELIGIBILITY_CONFIG_HASH = "elig-cfg-default"
DEFAULT_ELIGIBILITY_PROMPT_VERSION = "elig-prompt-v1"
DEFAULT_SCOPE_CONFIG_HASH = "scope-cfg-default"

DEFAULT_SELECTION_CONFIG_HASH = "selection-cfg-default"
DEFAULT_SELECTION_PROMPT_VERSION = "selection-prompt-v1"

DEFAULT_WRITER_CONFIG_HASH = "writer-cfg-default"
DEFAULT_WRITER_PROMPT_VERSION = "writer-prompt-v1"

SELECTION_SEMANTICS_VERSION = "v3"
SELECTION_PROMPT_VERSION = "v2"

ARTICLE_WRITER_VERSION = "v17"
PREVIOUS_ARTICLE_WRITER_VERSION = "v16"
LEGACY_ARTICLE_WRITER_VERSION = "v2"
PREVIOUS_ARTICLE_EDITORIAL_PLAN_VERSION = "v8"
ARTICLE_EDITORIAL_PLAN_VERSION = "v9"
ARTICLE_COVERAGE_PLAN_VERSION = "v2"
PREVIOUS_ARTICLE_RECOVERY_VERSION = "v2"
ARTICLE_RECOVERY_VERSION = "v3"

SUPPORTED_SELECTION_SEMANTICS_VERSIONS = {"v2", SELECTION_SEMANTICS_VERSION}
SUPPORTED_ARTICLE_WRITER_VERSIONS = {
    LEGACY_ARTICLE_WRITER_VERSION,
    "v3",
    "v5",
    "v6",
    "v7",
    "v8",
    "v9",
    "v10",
    "v13",
    "v14",
    "v15",
    PREVIOUS_ARTICLE_WRITER_VERSION,
    "v4",
    ARTICLE_WRITER_VERSION,
}
SUPPORTED_ARTICLE_EDITORIAL_PLAN_VERSIONS = {
    "v1",
    "v2",
    "v3",
    "v4",
    "v5",
    "v6",
    "v7",
    PREVIOUS_ARTICLE_EDITORIAL_PLAN_VERSION,
    ARTICLE_EDITORIAL_PLAN_VERSION,
}
SUPPORTED_ARTICLE_COVERAGE_PLAN_VERSIONS = {ARTICLE_COVERAGE_PLAN_VERSION}
SUPPORTED_ARTICLE_RECOVERY_VERSIONS = {
    PREVIOUS_ARTICLE_RECOVERY_VERSION,
    ARTICLE_RECOVERY_VERSION,
}

__all__ = [
    "DEFAULT_ELIGIBILITY_CONFIG_HASH",
    "DEFAULT_ELIGIBILITY_PROMPT_VERSION",
    "DEFAULT_SCOPE_CONFIG_HASH",
    "DEFAULT_SELECTION_CONFIG_HASH",
    "DEFAULT_SELECTION_PROMPT_VERSION",
    "DEFAULT_WRITER_CONFIG_HASH",
    "DEFAULT_WRITER_PROMPT_VERSION",
    "SELECTION_SEMANTICS_VERSION",
    "SELECTION_PROMPT_VERSION",
    "ARTICLE_WRITER_VERSION",
    "ARTICLE_EDITORIAL_PLAN_VERSION",
    "PREVIOUS_ARTICLE_EDITORIAL_PLAN_VERSION",
    "ARTICLE_COVERAGE_PLAN_VERSION",
    "ARTICLE_RECOVERY_VERSION",
    "PREVIOUS_ARTICLE_RECOVERY_VERSION",
    "SUPPORTED_SELECTION_SEMANTICS_VERSIONS",
    "SUPPORTED_ARTICLE_WRITER_VERSIONS",
    "SUPPORTED_ARTICLE_EDITORIAL_PLAN_VERSIONS",
    "SUPPORTED_ARTICLE_COVERAGE_PLAN_VERSIONS",
    "SUPPORTED_ARTICLE_RECOVERY_VERSIONS",
    "UnsupportedFrozenSemanticVersion",
    "PublicationPolicyService",
    "compute_config_hash",
    "resolve_publication_lookback_hours",
]


def compute_config_hash(payload: dict[str, Any] | str) -> str:
    if isinstance(payload, dict):
        raw = json.dumps(payload, sort_keys=True)
    else:
        raw = str(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def resolve_publication_lookback_hours(
    publication_type: str,
    config: Any | None = None,
    override: int | None = None,
) -> int:
    """Resolve the effective lookback window in hours for a given publication type."""
    if override is not None:
        return int(override)

    default_by_type = {
        "weekly_article": 168,
        "monthly_article": 720,
        "quarterly_article": 2208,
        "half_year_article": 4416,
        "yearly_article": 8784,
        "daily_article": 24,
        "article": 24,
    }
    default_hours = default_by_type.get(publication_type, 24)

    if config is None:
        return default_hours

    # 1. Check publication-specific settings on config
    cfg_attr_name = (
        publication_type
        if publication_type
        in (
            "weekly_article",
            "monthly_article",
            "quarterly_article",
            "half_year_article",
            "yearly_article",
        )
        else "article"
        if publication_type in ("daily_article", "article")
        else None
    )

    if cfg_attr_name:
        settings_obj = getattr(config, "settings", None)
        sub_cfg = (
            getattr(settings_obj, cfg_attr_name, None)
            if settings_obj is not None
            else getattr(config, cfg_attr_name, None)
        )
        if sub_cfg is not None and hasattr(sub_cfg, "lookback_hours"):
            return int(sub_cfg.lookback_hours)
        elif isinstance(config, dict):
            dict_settings = config.get("settings")
            if not isinstance(dict_settings, dict):
                dict_settings = config
            sub_dict = dict_settings.get(cfg_attr_name) if isinstance(dict_settings, dict) else None
            if isinstance(sub_dict, dict) and "lookback_hours" in sub_dict:
                return int(sub_dict["lookback_hours"])

    # 2. Check general lookback_hours
    if hasattr(config, "settings") and hasattr(config.settings, "lookback_hours"):
        return int(config.settings.lookback_hours)
    elif isinstance(config, dict):
        if "lookback_hours" in config:
            return int(config["lookback_hours"])
        dict_settings = config.get("settings")
        if isinstance(dict_settings, dict) and "lookback_hours" in dict_settings:
            return int(dict_settings["lookback_hours"])

    return default_hours


class PublicationPolicyService:
    """Service to ensure and load active publication policy sets."""

    def __init__(self, repo: PublicationPolicyRepository | None = None) -> None:
        self._repo = repo or PublicationPolicyRepository()

    async def ensure_current(
        self,
        conn: psycopg.AsyncConnection,
        *,
        edition_id: int,
        publication_type: str,
        config: Any | None = None,
        lookback_hours_override: int | None = None,
        eligibility_config_hash: str = DEFAULT_ELIGIBILITY_CONFIG_HASH,
        eligibility_prompt_version: str = DEFAULT_ELIGIBILITY_PROMPT_VERSION,
        selection_config_hash: str = DEFAULT_SELECTION_CONFIG_HASH,
        selection_prompt_version: str = DEFAULT_SELECTION_PROMPT_VERSION,
        writer_config_hash: str = DEFAULT_WRITER_CONFIG_HASH,
        writer_prompt_version: str = DEFAULT_WRITER_PROMPT_VERSION,
        triage_version: str | None = None,
        scope_version: str | None = None,
        scope_config_hash: str | None = None,
    ) -> PublicationPolicySet:
        lookback_hours = resolve_publication_lookback_hours(
            publication_type,
            config,
            override=lookback_hours_override,
        )
        excluded_platforms: list[str] = []

        if config is not None:
            fb_cfg = getattr(config, "facebook", None)
            if fb_cfg is not None:
                if not getattr(fb_cfg, "editorial_enabled", True):
                    excluded_platforms.append("facebook")
            elif isinstance(config, dict):
                fb_dict = config.get("facebook")
                if isinstance(fb_dict, dict) and not fb_dict.get("editorial_enabled", True):
                    excluded_platforms.append("facebook")

        if triage_version is None:
            # Candidates are matched to Gate decisions of exactly this version.
            # A stale hardcoded "v10" left article run 317 with zero candidates
            # once production Gate moved to v18.
            from src.processing.event_triage import TRIAGE_VERSION

            triage_version = TRIAGE_VERSION
        if scope_version is None:
            scope_version = "v1"
        if scope_config_hash is None and config is not None:
            try:
                from src.processing.edition_scope import resolve_edition_scope
                from src.processing.edition_scope import scope_config_hash as calc_scope_hash

                _, scope_obj = await resolve_edition_scope(conn, config, edition_id)
                scope_config_hash = calc_scope_hash(scope_obj)
            except Exception as exc:
                logger.debug(
                    "Could not resolve scope_config_hash for edition %s: %s", edition_id, exc
                )

        if scope_config_hash is None:
            scope_config_hash = DEFAULT_SCOPE_CONFIG_HASH

        is_digest = publication_type in DIGEST_PUBLICATION_TYPES
        eligibility_config = {
            "lookback_hours": lookback_hours,
            "excluded_platforms": sorted(set(excluded_platforms)),
            "triage_version": triage_version,
            "scope_version": scope_version,
            "scope_config_hash": scope_config_hash,
        }
        if is_digest:
            eligibility_config["digest_eligibility_version"] = DIGEST_ELIGIBILITY_VERSION
        if eligibility_config_hash == DEFAULT_ELIGIBILITY_CONFIG_HASH:
            eligibility_config_hash = compute_config_hash(eligibility_config)

        effective_sel_prompt_ver = (
            selection_prompt_version
            if selection_prompt_version != DEFAULT_SELECTION_PROMPT_VERSION
            else SELECTION_PROMPT_VERSION
        )
        selection_config: dict[str, Any] = {
            "selection_semantics_version": SELECTION_SEMANTICS_VERSION,
            "selection_prompt_version": effective_sel_prompt_ver,
        }
        if selection_config_hash == DEFAULT_SELECTION_CONFIG_HASH:
            selection_config_hash = compute_config_hash(selection_config)

        writer_config: dict[str, Any] = {}
        if is_digest:
            ai_prov = ""
            ai_mod = ""
            if config is not None:
                settings_obj = getattr(config, "settings", None)
                if settings_obj is not None:
                    ai_prov = str(getattr(settings_obj, "ai_provider", ""))
                    ai_mod = str(
                        getattr(settings_obj, "ai_model", "")
                        or getattr(settings_obj, "openai_model", "")
                    )
            writer_config = {
                "editorializer_prompt_version": DIGEST_EDITORIALIZER_PROMPT_VERSION,
                "digest_editor_prompt_version": DIGEST_EDITOR_PROMPT_VERSION,
                "narrative_contract_prompt_version": DIGEST_NARRATIVE_PROMPT_VERSION,
                "ai_provider": ai_prov,
                "ai_model": ai_mod,
            }
            if writer_prompt_version == DEFAULT_WRITER_PROMPT_VERSION:
                writer_prompt_version = DIGEST_EDITORIALIZER_PROMPT_VERSION
        else:
            writer_config = {
                "article_writer_version": ARTICLE_WRITER_VERSION,
                "article_editorial_plan_version": ARTICLE_EDITORIAL_PLAN_VERSION,
                "article_coverage_plan_version": ARTICLE_COVERAGE_PLAN_VERSION,
                "article_recovery_version": ARTICLE_RECOVERY_VERSION,
            }

        if writer_config_hash == DEFAULT_WRITER_CONFIG_HASH:
            writer_config_hash = compute_config_hash(writer_config)

        elig = await self._repo.get_or_create_eligibility_policy(
            conn,
            edition_id=edition_id,
            config_hash=eligibility_config_hash,
            prompt_version=eligibility_prompt_version,
            config=eligibility_config,
        )
        sel = await self._repo.get_or_create_selection_policy(
            conn,
            edition_id=edition_id,
            config_hash=selection_config_hash,
            prompt_version=selection_prompt_version,
            config=selection_config,
        )
        wri = await self._repo.get_or_create_writer_policy(
            conn,
            edition_id=edition_id,
            config_hash=writer_config_hash,
            prompt_version=writer_prompt_version,
            config=writer_config,
        )
        return PublicationPolicySet(eligibility=elig, selection=sel, writer=wri)
