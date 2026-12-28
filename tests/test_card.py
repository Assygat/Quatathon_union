"""Ответ в виде чека (CLAUDE.md 5.1): порядок блоков, веб-чат структурой, guard, кнопки под набором."""

import re
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import card, engine, guard, hours, menu, storage  # noqa: E402
from app.channels import web  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.state import DialogState  # noqa: E402
from app.templates import money  # noqa: E402

AT = datetime(2026, 12, 28, 13, 0, tzinfo=hours.TZ)
CASE = "Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸"


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setattr(hours, "now", lambda: AT)     # веб-чат берёт текущее время: вечером Wok Point уже не успевает


class Guest:
    def __init__(self, user="guest"):
        self.user, self.n = user, 0

    def __call__(self, text: str) -> engine.Reply:
        self.n += 1
        return engine.handle_reply(IncomingMessage("test", f"{self.user}-{self.n}", self.user, text), at=AT)

    @property
    def state(self) -> DialogState:
        return DialogState.from_dict(storage.load_state(self.user))

    def total(self) -> int:
        return sum(menu.get(i).price * q for i, q in self.state.cart)


# --- порядок блоков ------------------------------------------------------------------------

def test_set_is_a_receipt_in_fixed_order():
    r = Guest()(CASE).text
    blocks = r.split("\n\n")
    assert blocks[0].startswith("Советую Wok Point")                 # до чека одна фраза
    assert blocks[1] == "*Ваш набор*\nWok Point"
    assert blocks[2] == card.SEP
    i = 3
    while re.fullmatch(r".+  ×\d+\n\d[\d ]* ₸", blocks[i]):         # «Блюдо  ×1», цена на следующей строке
        i += 1
    assert i > 3 and blocks[i] == card.SEP
    assert blocks[i + 1].startswith("*Итого: ") and "\nНа двоих, по " in blocks[i + 1]
    assert blocks[i + 2] == card.SEP
    assert blocks[-1] == "Всё устраивает? Если нет, напишите, что поменять."
    comments = blocks[i + 3].splitlines()
    assert all(len(c) <= 90 for c in comments)                      # каждая строка комментария короткая
    assert any(c.startswith("Осталось из бюджета: ") for c in comments)


def test_whatsapp_gets_numbered_options_each_on_own_line():
    reply = Guest()(CASE)
    tail = reply.whatsapp_text.split("\n")[-6:]
    assert tail[-2:] == ["1 - Подходит", "2 - Поменять"]          # кнопки в два шага (CLAUDE.md 5.1)


@pytest.mark.parametrize("text", ["привет", "сколько стоит доставка за город?", "позовите человека", "есть бонусы?"])
def test_message_without_order_is_short(text):
    r = Guest(text)(text).text
    assert len(r.splitlines()) <= 3, r


def test_kazakh_receipt():
    g = Guest()
    g("маган еки адамга бирдене керек, 6 мын")
    r = g("ащы болмасын").text
    assert "*Сіздің жиынтығыңыз*" in r and "*Барлығы: " in r and "2 адамға, әрқайсысына" in r
    assert "Ваш набор" not in r and "Итого" not in r


# --- веб-чат: та же информация структурой ----------------------------------------------------

def web_client() -> TestClient:
    app = FastAPI()
    app.include_router(web.router)
    web.per_ip.clear()
    web.per_session.clear()
    return TestClient(app)


def test_web_gets_card_structure_matching_text():
    data = web_client().post("/chat/api/message", json={"text": CASE, "id": "a1"}).json()
    c = data["card"]
    assert c["before"].startswith("Советую Wok Point") and c["after"].startswith("Всё устраивает?")
    items = c["card"]["items"]
    assert sum(i["sum"] for i in items) == c["card"]["total"]
    for i in items:
        assert f"{i['name']}  ×{i['qty']}\n{money(i['sum'])}" in data["reply"]
        assert i["sum"] == i["price"] * i["qty"]
    assert c["card"]["restaurant"] == "Wok Point"
    assert "*" not in "".join(c["card"]["comments"])


# --- guard на новом формате ----------------------------------------------------------------

def good_card() -> tuple[str, list[int]]:
    rice, roll = menu.get("MK063"), menu.get("MK091")
    with guard.watch() as seen:
        text = card.Card("Ваш набор", "Wok Point", [(rice, 2), (roll, 1)], people=3).text()
    return text, seen


def test_good_card_passes():
    text, seen = good_card()
    assert guard.check(text, seen) == []


@pytest.mark.parametrize("change, why", [
    (lambda s: s.replace("\nWok Point\n", "\nBurger King\n"), "ресторана нет в базе"),
    (lambda s: s.replace("Жареный рис с курицей  ×2", "Жареный рис с золотом  ×2"), "блюда нет в базе"),
    (lambda s: s.replace("×2\n5 580 ₸", "×2\n5 000 ₸"), "не совпадает с ценой"),
    (lambda s: s.replace("*Итого: 7 370 ₸*", "*Итого: 7 000 ₸*"), "итог"),
    (lambda s: s + "\n\n999 ₸", "сумма без блюда"),
    (lambda s: s.replace("\nWok Point\n", "\nTaksim Fast Food\n"), "не совпадает с ценой"),
])
def test_bad_card_is_caught(change, why):
    text, seen = good_card()
    bad = change(text)
    assert bad != text
    problems = guard.check(bad, seen)
    assert any(why in p for p in problems), problems


# --- кнопки под набором ----------------------------------------------------------------------

def test_cheaper_is_cheaper_and_keeps_restrictions():
    g = Guest()
    g(CASE)
    g("без острого")
    before = g.total()
    r = g("дешевле").text
    assert g.total() < before and "✓ Дешевле на " in r
    assert not any(menu.get(i).spicy for i, _ in g.state.cart)
    assert {menu.get(i).restaurant for i, _ in g.state.cart} == {"Wok Point"}


def test_fuller_never_exceeds_budget():
    g = Guest()
    g(CASE)
    g("дешевле")
    cheap = g.total()
    r = g("сытнее").text
    assert cheap < g.total() <= 7000 and "+ Сытнее" in r
    r = g("сытнее").text
    assert "не помещается" in r and g.total() <= 7000


def test_replace_dish_by_number_keeps_budget_and_restaurant():
    g = Guest()
    g(CASE)
    old = [i for i, _ in g.state.cart]
    r = g("заменить блюдо")
    assert r.text == "Какое блюдо заменить?" and [label for label, _ in r.options] == [menu.get(i).name for i in old]
    r = g("1").text
    assert old[0] not in [i for i, _ in g.state.cart] and "✓ Заменил: «" in r
    assert g.total() <= 7000 and {menu.get(i).restaurant for i, _ in g.state.cart} == {"Wok Point"}
    first_new = g.state.cart[0][0]
    g("заменить блюдо")
    g("1")
    assert g.state.cart[0][0] not in (old[0], first_new)            # заменённое не возвращается


# --- итоговый заказ ----------------------------------------------------------------------------

def test_final_order_lines_and_change_address():
    g = Guest()
    g(CASE)
    g("доставка")
    r = g("ул. Абая 10, по городу, к 19:00, наличные, нет")
    assert r.text.splitlines() == ["Оплата только картой (имитация): наличные курьер не принимает.",
                                   "Для курьера: квартира, подъезд, этаж, домофон?"]
    assert [label for label, _ in r.options] == ["Частный дом", "Пропустить"]
    r = g("кв 12, подъезд 2")
    lines = r.text.splitlines()
    assert "Доставка: по городу, от 600 ₸, точную цену назовёт оператор" in lines
    assert "Адрес: ул. Абая 10" in lines and "Время: сегодня в 19:00" in lines and "Оплата: карта (имитация)" in lines
    assert "Для курьера: кв 12, подъезд 2" in lines
    assert lines[-1] == "Адрес верный?"
    assert [label for label, _ in r.options] == ["Всё верно", "Изменить адрес", "Изменить заказ"]
    r = g("изменить адрес")
    assert g.state.address is None and "новый адрес" in r.text
    r = g("ул. Сатпаева 7, по городу")
    assert "Для курьера" in r.text                 # новый адрес: квартиру спрашиваем заново
    r = g("пропустить")
    assert "Адрес: ул. Сатпаева 7" in r.text and r.text.endswith("Адрес верный?") and "Для курьера:" not in r.text
    r = g("да")
    assert g.state.status == "done" and "*Заказ №0001*" in r.text and "Адрес: ул. Сатпаева 7" in r.text


def test_change_order_goes_back_to_the_set():
    g = Guest()
    g(CASE)
    g("самовывоз")
    g("к 19:00, наличные, нет")
    r = g("изменить заказ")
    assert g.state.status == "proposed" and "*Ваш набор*" in r.text and "Поменять" in [lb for lb, _ in r.options]
    r = g("поменять")
    assert [lb for lb, _ in r.options][:3] == ["Дешевле", "Сытнее", "Заменить блюдо"]


def test_operator_note_only_once_per_order():
    g = Guest()
    texts = [g("нас трое, до 15000, Friday").text, g("без острого").text, g("дешевле").text]
    assert sum("Состав уточнит оператор" in x for x in texts) <= 1
