# ruff: noqa: S101
"""Residents name a power cut by its sign or a provider by its name, not by «свет»."""

from __future__ import annotations

import pytest

from src.domain.service_taxonomy import detect_service_families, profile_telecom_provider_names


@pytest.mark.parametrize(
    ("text", "families"),
    [
        ("Центр точно потух", {"power"}),
        ("Всё погасло", {"power"}),
        ("На генераторах", {"power"}),
        ("Сутки мигало, и стабилизатор не помог", {"power"}),
        # The remark names what went out, so it is not a power cut.
        ("Юпитер у всех погас", {"telecom"}),
        ("Юпитер точно не работает", {"telecom"}),
        # Paying off a debt is not a light going out.
        ("Надо погасить кредит", set()),
        ("По всему городу нет", set()),
    ],
)
def test_outage_signs_and_providers(text, families):
    assert set(detect_service_families(text)) == families


def test_provider_names_come_from_profiles_and_skip_multiword_aliases():
    names = profile_telecom_provider_names()
    assert {"юпитер", "онет"} <= names
    # «Юпитер Интернет» and «ONet Group» are aliases, not names of their own.
    assert "group" not in names
    assert all(" " not in name for name in names)


@pytest.mark.parametrize(
    ("text", "families"),
    [
        # A street name is a place, not a service mention.
        ("На улице Транспортной света нет две недели", {"power"}),
        ("На ул. Газовой нет воды", {"water"}),
        ("Транспортный переулок без воды", {"water"}),
        ("На улицах Автобусной и Ленина нет газа", {"gas"}),
        # A lowercase word after «улице» is not a name, so it still counts.
        ("На улице автобусы не ходят", {"transport"}),
        # A noun before «улицы» is not a street name.
        ("Водопровод улицы Ленина прорвало", {"water"}),
        # «Проезд» before a name is a fare, not a street type.
        ("Проезд Бердянск — Мариуполь стоит 500 рублей", {"transport"}),
    ],
)
def test_street_names_do_not_name_a_service(text, families):
    assert set(detect_service_families(text)) == families
