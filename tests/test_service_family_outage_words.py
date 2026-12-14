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


@pytest.mark.parametrize(
    ("text", "families"),
    [
        # Chat words that Gate lost on 2026-12-11..14 (ungrounded_service_family).
        ("Не работает. По крайней мере на Орджоникидзе батареи холодные", {"heating"}),
        ("На Жуковского пришла 218", {"power"}),
        ("Потому-что на линии фаза отгорела.", {"power"}),
        ("Мигнул и все. Нет.", {"power"}),
        ("Интернет мигает", {"telecom"}),
        ("Уже больше часа ни одного не проехало", {"transport"}),
        ("Там плиты сняли, не ездят", {"transport"}),
        ("У всех иннет лагает?", {"telecom"}),
        # Ukrainian-language channels.
        ("Бердянці повідомлять що був вибух біля ТЦ", {"safety"}),
        ("Росіяни перекрили в’їзд, проїзд цією дорогою неможливий", {"transport"}),
        ("Окупанти перекрили рух вулицею Свободи", {"transport"}),
        ("Коли повернуть опалення, не повідомили", {"heating"}),
        ("На Горі немає світла", {"power"}),
        ("Батареи не греют", {"heating"}),
        ("Сейчас 190в", {"power"}),
        # Numbers that are not a voltage.
        ("Было 200 человек", set()),
        ("В 2 часа пришла 3 машины", set()),
        ("Пришли 200 человек", set()),
        ("Платим 150 в месяц", set()),
        ("Стоим 200 в очереди", set()),
        # Batteries are power storage, not heating; a car radiator is not heating.
        ("Купила батарейки для фонарика", set()),
        ("Аккумуляторная батарея села", set()),
        ("Радиатор в машине потёк", set()),
        # «почти» is not the post.
        ("Посылку получила почти сразу", set()),
        ("Почта не работает", {"logistics"}),
    ],
)
def test_chat_and_ukrainian_service_words(text, families):
    assert set(detect_service_families(text)) == families
