"""Ночная проверка 29.12: исправления, найденные прогоном «как жюри» (scripts/jury_check.py).

1. Организатор общего стола пишет «кто что выбрал»: имена, блюда и суммы, как у участников, без чужих аллергий.
Остальные тесты ниже — ошибки, найденные скриптом jury_check.py; у каждого в комментарии, что было не так.
"""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import menu, storage, table  # noqa: E402
from app.templates import money  # noqa: E402
from tests.test_table import Guest, runtime_db  # noqa: E402,F401


def _table(g):
    g("нас 3, бюджет 30 000, создай ссылку")
    r = g("Wok Point")
    code = re.search(r"/table/([\w-]+)", r).group(1)
    wok = [d for d in menu.all_dishes() if d.restaurant == "Wok Point"]
    a = table.join(code, "Аня", "аллергия на орехи")
    b = table.join(code, "Бек")
    table.join(code, "Дана")
    table.add(code, a["member"], wok[0].id, 2)
    table.add(code, b["member"], wok[1].id, 1)
    return wok


@pytest.mark.parametrize("ask", ["кто что выбрал", "Кто что выбрал?", "кім не таңдады", "ким не тандады"])
def test_organizer_sees_who_chose_what_without_allergies(ask):
    g = Guest()
    wok = _table(g)
    r = g(ask)
    assert f"Аня: {wok[0].name} ×2 ({money(wok[0].price * 2)})" in r
    assert f"Бек: {wok[1].name} ×1 ({money(wok[1].price)})" in r
    assert "Дана" in r
    assert "орех" not in r.lower() and "аллерг" not in r.lower() and "жаңғақ" not in r.lower()
    assert money(wok[0].price * 2 + wok[1].price) in r


def test_organizer_who_in_kazakh_header():
    g = Guest()
    _table(g)
    assert g("кім не таңдады").startswith("Кім не таңдады:")


def test_organizer_who_after_closing_still_works():
    g = Guest()
    wok = _table(g)
    g("закрыть стол")
    r = g("кто что выбрал")
    assert f"Аня: {wok[0].name} ×2" in r and "орех" not in r.lower()


def test_guest_without_table_who_is_normal_dialog():
    g = Guest("lonely")
    r = g("кто что выбрал")
    assert "Кто что выбрал:" not in r
    assert storage.load_state("lonely")["table_code"] is None
