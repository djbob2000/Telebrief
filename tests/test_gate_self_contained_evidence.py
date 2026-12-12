# ruff: noqa: S101
"""PUBLISH evidence must read on its own, and a closed street keeps its name.

Regression: the digest of 11 Dec 2026 printed «Экологические убытки в Приазовье
оцениваются в десятки миллиардов гривен» because Gate kept the cause (pollution,
the destroyed island, the occupation) and the scientist's attribution in a CONTEXT
item. The digest of 12 Dec 2026 printed «улица перекрыта» because Gate read
«Они не могут проехать по Ля-Сейновской / Свобода закрыта» as a closure of
Ля-Сейновская and dropped «Свобода».
"""

from __future__ import annotations

from src.processing.event_analysis import _EVENT_ANALYSIS_SYSTEM_PROMPT
from src.processing.event_triage import _GATE_V2_SYSTEM_PROMPT

_SELF_CONTAINED = "A PUBLISH evidence item must make sense to a reader who sees only that item."


def test_gate_prompt_keeps_cause_and_attribution_in_the_publish_item() -> None:
    assert _SELF_CONTAINED in _GATE_V2_SYSTEM_PROMPT
    assert "leave a bare figure in PUBLISH" in _GATE_V2_SYSTEM_PROMPT


def test_rich_analysis_prompt_keeps_cause_and_attribution_in_the_publish_item() -> None:
    assert _SELF_CONTAINED in _EVENT_ANALYSIS_SYSTEM_PROMPT


def test_gate_prompt_keeps_each_closed_street_with_its_own_name() -> None:
    assert "Keep each place with its own state" in _GATE_V2_SYSTEM_PROMPT
    assert 'never replace a named closed street with "улица перекрыта"' in _GATE_V2_SYSTEM_PROMPT
