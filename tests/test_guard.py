"""guard.py: ни одной выдуманной цены, блюда, суммы или ресторана в ответе гостю."""

import random
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, guard, hours, menu, storage  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.templates import money, t  # noqa: E402

AT = datetime(2026, 12, 28, 13, 0, tzinfo=hours.TZ)


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")


def dish(dish_id):
    return menu.get(dish_id)


SOMYAN, RICE, FRIES = dish("MK068"), dish("MK063"), dish("MK100")


def good_set() -> tuple[str, list[int]]:
    with guard.watch() as seen:
        total = SOMYAN.price + RICE.price
        text = "\n".join([
            t("ru", "advice", restaurant="Wok Point", cuisine="азиатская", address="ТРЦ Keruen City"),
            t("ru", "set_for", people=2),
            f"- {SOMYAN.name} - {money(SOMYAN.price)}",
            f"- {RICE.name} - {money(RICE.price)}",
            t("ru", "total", total=money(total), per_person=money(total // 2)),
            t("ru", "upsell_pair", name=FRIES.name, price=money(FRIES.price), new_total=money(total + FRIES.price)),
        ])
    return text, seen


def test_correct_answer_passes():
    text, seen = good_set()
    assert guard.check(text, seen) == []


@pytest.mark.parametrize("bad, why", [
    ("- Пицца с ананасами - 2 500 ₸", "блюда нет в базе"),
    (f"- {SOMYAN.name} - 100 ₸", "не совпадает с базой"),
    (f"- {SOMYAN.name}: 2 × {money(SOMYAN.price)} = 999 ₸", "неверное умножение"),
    ("Советую Burger King (фастфуд, ул. Тестовая).", "ресторана нет в базе"),
    ("Ещё вариант: Макдональдс (бургеры), 5 000 ₸. Напишите название, если хотите его.", "ресторана нет в базе"),
    ("Скидка 90%: вы сэкономите 717 ₸.", "не посчитана кодом"),
    (f"К заказу подойдёт Чай с золотом за {money(SOMYAN.price)}: итого 9 000 ₸.", "блюда нет в базе"),
    (f"К заказу подойдёт {FRIES.name} за 10 ₸: итого 9 000 ₸.", "не совпадает с базой"),
    ("- Картофель фри (большой) — 1 190 ₸", "непонятная строка"),
])
def test_invented_things_are_caught(bad, why):
    text, seen = good_set()
    problems = guard.check(text + "\n" + bad, seen)
    assert any(why in p for p in problems), problems


def test_wrong_total_is_caught():
    text, seen = good_set()
    wrong = text.replace("Итого: 5 980 ₸", "Итого: 5 000 ₸")
    assert wrong != text
    assert any("итог" in p for p in guard.check(wrong, seen + [5000]))


def test_price_from_other_restaurant_is_caught():
    """Одинаковые названия в разных ресторанах: цена должна быть из ресторана в ответе."""
    same = {}
    for d in menu.all_dishes():
        same.setdefault(d.name, {})[d.restaurant] = d.price
    name, by_r = next((n, r) for n, r in same.items() if len(set(r.values())) > 1)
    (r1, p1), (r2, p2) = [(r, p) for r, p in by_r.items()][:2]
    if p1 == p2:
        pytest.skip("нет пары с разной ценой")
    with guard.watch() as seen:
        text = f"{r1}:\n- {name} - {money(p2)}\nИтого: {money(p2)}."
    assert guard.check(text, seen)


def test_lookup_line_checks_restaurant():
    with guard.watch() as seen:
        ok = f"- {SOMYAN.name}, Wok Point - {money(SOMYAN.price)}"
        bad = f"- {SOMYAN.name}, Sarqyt - {money(SOMYAN.price)}"
    assert guard.check(ok, seen) == []
    assert guard.check(bad, seen)


def test_kazakh_total_is_checked():
    with guard.watch() as seen:
        text = f"Wok Point:\n- {SOMYAN.name} - {money(SOMYAN.price)}\nБарлығы: {money(SOMYAN.price + 1)}."
    assert any("итог" in p for p in guard.check(text, seen))


# --- в движке: не совпало → шаблон и оператор ------------------------------------

def handoffs() -> list[str]:
    with sqlite3.connect(storage.DB) as con:
        return [r[0] for r in con.execute("SELECT reason FROM handoffs")]


def test_engine_replaces_bad_answer_with_template(monkeypatch):
    def broken(state, msg, at):
        state.people = 99
        return "Советую Burger King. - Пицца с ананасами - 2 500 ₸\nИтого: 100 ₸."
    monkeypatch.setattr(engine, "respond", broken)
    reply = engine.handle(IncomingMessage("test", "1", "guest", "нас двое"), at=AT)
    assert reply == t("ru", "guard_fallback")
    assert storage.load_state("guest") is None        # непроверенный набор не сохраняем
    assert handoffs() and handoffs()[0].startswith("guard")


# --- прогон: 300 случайных запросов, у каждого ответа guard проверяет всё ----------

PHRASES = [
    "{p} человек, до {b} ₸", "нас {p}, {c}, до {b}", "хочу {c} на {p} человек, бюджет {b}",
    "что-нибудь до {b}", "{c}, нас {p}, без острого", "маган {p} адамга бирдене, {b} тенгеге дейин",
    "нас {p}, {b} тг, аллергия на орехи", "{c} на {p} человек, вегетарианское, до {b}",
    "детское меню на {p}, до {b}", "хочу плов, нас {p}, до {b}", "нас {p}, до {b}, стол №5",
]
CUISINES = ["азиатское", "казахское", "узбекское", "турецкое", "фастфуд", "европейское", "халал", "кофейня"]
NEXT = [["1", "ул. Тестовая 7, по городу, к 19:00, наличные, да", "да"],
        ["2", "к 20:00, картой, нет", "да"],
        ["доставка", "мкр Тестовый 3, за город, побыстрее, карта", "нет", "да"],
        ["а без острого?", "самовывоз", "как можно скорее, наличные"],
        ["нас на одного больше", "1", "ул. Пробная 1, по городу, к 21:00, наличные", "да"]]


def test_300_random_dialogs_pass_guard(monkeypatch):
    rnd = random.Random(2026)
    failures = []
    real_check = guard.check

    def spy(text, computed=None):
        problems = real_check(text, computed)
        if problems:
            failures.append((text, problems))
        return problems
    monkeypatch.setattr(guard, "check", spy)

    replies = 0
    for n in range(300):
        when = datetime(2026, 12, 28, rnd.choice([0, 8, 10, 12, 13, 17, 19, 22, 23]), rnd.choice([0, 30]),
                        tzinfo=hours.TZ)
        first = rnd.choice(PHRASES).format(p=rnd.randint(1, 14), b=rnd.choice([500, 3000, 5000, 7000, 12000, 40000]),
                                            c=rnd.choice(CUISINES))
        user = f"g{n}"
        for i, text in enumerate([first] + rnd.choice(NEXT)):
            engine.handle(IncomingMessage("test", f"{user}-{i}", user, text), at=when)
            replies += 1
    assert replies > 1000
    assert failures == [], failures[:3]
