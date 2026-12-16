# ruff: noqa: S101
"""The shared profanity pattern flags vulgar words, not place names that share a prefix."""

from __future__ import annotations

import pytest

from src.publication.profanity_terms import PROFANITY_AND_ABUSE_RE


@pytest.mark.parametrize(
    "word",
    ["хер", "херня", "херни", "херню", "херней", "херово", "херовый", "херачить", "сука", "жопа"],
)
def test_vulgar_words_are_flagged(word):
    assert PROFANITY_AND_ABUSE_RE.search(word)
    assert PROFANITY_AND_ABUSE_RE.search(f"По словам жителя, {word}.")


@pytest.mark.parametrize(
    "name",
    ["Херсонская", "Херсонской", "Херсонскую", "Херсон", "Херсонщина", "Херсонского"],
)
def test_place_names_with_the_same_start_are_not_flagged(name):
    assert PROFANITY_AND_ABUSE_RE.search(name) is None
    sentence = f"воды нет на улице Верещагина от Ялтинской до {name}, по сообщениям жителей."
    assert PROFANITY_AND_ABUSE_RE.search(sentence) is None


def test_run_476_water_break_sentence_is_clean():
    text = (
        "Прорыв водогона: без воды Верещагина, Херсонская и Мелитопольское шоссе. "
        "На улице Херсонской — от Мелитопольского шоссе до улицы Ивана Богуна."
    )
    assert PROFANITY_AND_ABUSE_RE.search(text) is None
