# ruff: noqa: S101
"""Configuration of the envelope re-ask and the degenerate-answer limit."""

from __future__ import annotations

import pytest

from src.config.parsers.publication import _parse_event_pipeline_config


def test_defaults_restore_two_reasks_and_a_six_cycle_limit() -> None:
    parsed = _parse_event_pipeline_config({})
    assert parsed.envelope_retries == 2
    assert parsed.envelope_retry_min_seconds == 45
    assert parsed.degenerate_max_attempts == 6


def test_zero_reasks_is_a_valid_setting() -> None:
    parsed = _parse_event_pipeline_config({"event_pipeline": {"envelope_retries": 0}})
    assert parsed.envelope_retries == 0


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("envelope_retries", -1),
        ("envelope_retry_min_seconds", 0),
        ("degenerate_max_attempts", 0),
    ],
)
def test_invalid_values_are_rejected(key: str, value: int) -> None:
    with pytest.raises(ValueError):
        _parse_event_pipeline_config({"event_pipeline": {key: value}})
