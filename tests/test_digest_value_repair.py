# ruff: noqa: S101
"""Repair instructions for findings that name a value the supplied evidence lacks."""

from __future__ import annotations

from src.publication.digest_editor import _value_repair_lines

QUOTE = (
    "UNSUPPORTED_CONCRETE_CLAIM: [direct_quote] '«самым абсурдным включением»' "
    "is not supported by its exact fact support in block block:safety:composition"
)
TIME = "UNSUPPORTED_CONCRETE_CLAIM: [time] 'с 08:00 до 18:00' is absent from exact item supports"
BINDING = "DIGEST_FACT_BINDING_MISMATCH:clock_service:evidence-item:story:1:0:ab: different service"


def test_unsupported_quote_or_time_gets_a_delete_instruction():
    lines = _value_repair_lines([QUOTE, TIME])
    assert len(lines) == 1
    assert "delete the named quotation or clock/date value" in lines[0]
    assert "indirect speech" in lines[0]


def test_binding_mismatch_gets_its_own_instruction():
    lines = _value_repair_lines([BINDING])
    assert len(lines) == 1
    assert "DIGEST_FACT_BINDING_MISMATCH" in lines[0]


def test_no_such_findings_adds_no_instruction():
    assert _value_repair_lines(["EDITORIAL_CONSTRAINT: keep the lead"]) == []
