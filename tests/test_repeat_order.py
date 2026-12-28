"""Повтор прошлого заказа (29.12, блок 4). Всё делает код, ИИ ничего не придумывает.

18. «закажи мой предыдущий заказ», «повтори прошлый заказ», «то же самое, что в прошлый раз», «как обычно»,
    «алдыңғы тапсырысымды қайтала»; на приветствие гостю с прошлым заказом третья кнопка «Повторить заказ».
19. Последний неотменённый заказ ЭТОГО гостя: «В прошлый раз вы брали:», набор, «Подходит» / «Поменять».
    Сразу не оформляем. Из общего стола — только блюда самого гостя.
20. Цены сегодняшние: «было … ₸, сейчас … ₸». Блюда больше нет — говорим и предлагаем похожее.
    Аллергию проверяем заново, старое согласие не действует.
21. Заказов нет: «Прошлого заказа не нашёл. Давайте соберу новый». «Забудь меня» удаляет историю.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, menu, orders, storage
from app.templates import money  # noqa: E402
from tests.test_table import Guest, runtime_db  # noqa: E402,F401

DONER, PLOV, PAKHLAVA = "MK009", "MK302", "MK360"


def labels(g):
    return [label for label, _ in g.last.options]


def state(g):
    return storage.load_state(g.user)


def cart(g):
    return sorted(tuple(x) for x in state(g)["cart"])


def item(dish_id, qty, price=None):
    d = menu.get(dish_id)
    return {"id": d.id, "name": d.name, "price": d.price if price is None else price, "qty": qty,
            "restaurant": d.restaurant}


def past(user, items, **extra):
    """Прошлый заказ в базе, как его пишет движок после подтверждения."""
    payload = {"restaurant": items[0]["restaurant"], "items": items, "people": 2, "allergens": [], "lang": "ru",
               **extra}
    order_id = storage.save_order(user, sum(i["price"] * i["qty"] for i in items), payload)
    orders.start(order_id, user, "test")          # как после подтверждения: заказ появился в панели
    return order_id


def done(g):
    """Настоящий заказ через диалог: донер, самовывоз, подтверждение."""
    g("донер из курицы 2 шт, самовывоз к 19:00")
    r = g("1")
    if "Добавить" in r or "Да, добавить" in labels(g):
        g("нет")
    g("1")
    assert state(g)["status"] == "done"


# --- 18. фразы и кнопка ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["закажи мой предыдущий заказ", "повтори прошлый заказ",
                                  "то же самое, что в прошлый раз", "как обычно", "Повторить заказ",
                                  "повтори мой заказ", "как в прошлый раз"])
def test_repeat_phrases_russian(text):
    g = Guest("same")
    past("same", [item(DONER, 2)])
    r = g(text)
    assert r.startswith("В прошлый раз вы брали:") and "Донер из курицы  ×2" in r
    assert labels(g) == ["Подходит", "Поменять"]
    assert cart(g) == [(DONER, 2)] and state(g)["status"] == "proposed"


@pytest.mark.parametrize("text", ["алдыңғы тапсырысымды қайтала", "алдынгы тапсырысымды кайтала",
                                  "Тапсырысты қайталау"])
def test_repeat_phrases_kazakh(text):
    g = Guest("same")
    past("same", [item(DONER, 2)])
    r = g(text)
    assert r.startswith("Өткен жолы алғаныңыз:") and "×2" in r
    assert labels(g) == ["Ұнайды", "Өзгерту"]


def test_greeting_shows_repeat_button_only_with_history():
    g = Guest("same")
    g("привет")
    assert "Повторить заказ" not in labels(g)
    past("same", [item(DONER, 1)])
    other = Guest("same2")
    storage.delete_state("same")
    g = Guest("same")
    g("привет")
    assert labels(g)[-1] == "Повторить заказ" and len(labels(g)) == 3
    other("привет")
    assert "Повторить заказ" not in labels(other)


def test_greeting_repeat_button_kazakh():
    past("same", [item(DONER, 1)])
    g = Guest("same")
    g("сәлем")
    assert labels(g)[-1] == "Тапсырысты қайталау"


def test_repeat_is_not_checked_out_at_once_and_continues_normally():
    g = Guest("same")
    done(g)
    r = g("повтори прошлый заказ")
    assert "В прошлый раз вы брали:" in r and state(g)["status"] == "proposed" and state(g)["order_id"] is None
    r = g("подходит")
    assert labels(g) == ["Доставка", "Самовывоз"]


def test_repeat_then_change_keeps_items():
    g = Guest("same")
    past("same", [item(DONER, 2)])
    g("повтори прошлый заказ")
    g("поменять")
    assert "Дешевле" in labels(g)


# --- 19. чей заказ ---------------------------------------------------------------------------------

def test_takes_last_not_cancelled_order_of_this_guest_only():
    g = Guest("same")
    past("same", [item(PLOV, 1)])
    newer = past("same", [item(DONER, 3)])
    past("someone", [item(PAKHLAVA, 1)])
    orders.cancel(newer, "same")
    r = g("повтори прошлый заказ")
    assert "Плов чайханский" in r and "Донер" not in r and "Пахлава" not in r


def test_shared_table_repeats_only_guest_own_items():
    g = Guest("same")
    wok = [d for d in menu.all_dishes() if d.restaurant == "Wok Point"]
    mine, theirs = wok[0], wok[1]
    past("same", [item(mine.id, 1), item(theirs.id, 2)], restaurant="Wok Point",
         table=[{"name": "Аня", "owner": False, "items": [item(theirs.id, 2)]},
                {"name": "Я", "owner": True, "items": [item(mine.id, 1)]}])
    g("повтори прошлый заказ")
    assert cart(g) == [(mine.id, 1)]


def test_shared_table_without_own_items_takes_older_order():
    g = Guest("same")
    past("same", [item(PLOV, 1)])
    wok = next(d for d in menu.all_dishes() if d.restaurant == "Wok Point")
    past("same", [item(wok.id, 1)], restaurant="Wok Point",
         table=[{"name": "Аня", "owner": False, "items": [item(wok.id, 1)]}])
    g("повтори прошлый заказ")
    assert cart(g) == [(PLOV, 1)]


# --- 20. цены, пропавшие блюда, аллергия ------------------------------------------------------------

def test_changed_price_is_today_price_with_note():
    g = Guest("same")
    now = menu.get(DONER).price
    past("same", [item(DONER, 2, price=now - 300)])
    r = g("повтори прошлый заказ")
    assert f"Донер из курицы: было {money(now - 300)}, сейчас {money(now)}" in r
    assert f"*Итого: {money(now * 2)}*" in r


def test_changed_price_kazakh():
    g = Guest("same")
    now = menu.get(DONER).price
    past("same", [item(DONER, 1, price=now + 100)])
    r = g("алдыңғы тапсырысымды қайтала")
    assert f"бұрын {money(now + 100)}, қазір {money(now)}" in r


def test_gone_dish_is_named_and_similar_offered():
    g = Guest("same")
    gone = {"id": "MK999", "name": "Плов свадебный", "price": 4000, "qty": 1, "restaurant": "AFSONA"}
    past("same", [gone, item(PLOV, 1)], restaurant="AFSONA")
    r = g("повтори прошлый заказ")
    assert "«Плов свадебный» больше нет в меню." in r
    assert "Похожее: Плов" in r
    assert cart(g) == [(PLOV, 1)]


def test_all_dishes_gone_says_so_and_offers_similar():
    g = Guest("same")
    past("same", [{"id": "MK999", "name": "Плов свадебный", "price": 4000, "qty": 1, "restaurant": "AFSONA"}],
         restaurant="AFSONA")
    r = g("повтори прошлый заказ")
    assert "«Плов свадебный» больше нет в меню." in r and "Похожее: Плов" in r
    assert cart(g) == []


def test_allergen_is_checked_again_old_consent_does_not_count():
    g = Guest("same")
    past("same", [item(PAKHLAVA, 1), item(PLOV, 1)], restaurant="AFSONA", allergens=["орехи"],
         allergy_confirmed=True)
    r = g("повтори прошлый заказ")
    assert "Пахлава" in r and "орех" in r.lower()
    assert (PAKHLAVA, 1) not in cart(g)       # блюдо с аллергеном без нового согласия в набор не попало


def test_allergen_from_profile_now_checked_too():
    g = Guest("same")
    past("same", [item(PAKHLAVA, 1)], restaurant="AFSONA")
    g("аллергия на орехи")
    r = g("повтори прошлый заказ")
    assert "орех" in r.lower() and (PAKHLAVA, 1) not in cart(g)


def test_repeat_at_night_does_not_promise_now():
    g = Guest("same")
    past("same", [item(DONER, 1)])
    from datetime import datetime
    from app import hours
    night = datetime(2026, 12, 29, 3, 0, tzinfo=hours.TZ)
    r = engine.handle_reply(engine.IncomingMessage("test", "n1", "same", "повтори прошлый заказ"), at=night).text
    assert "В прошлый раз вы брали:" in r or "закрыт" in r.lower() or "открыва" in r.lower()


# --- 21. нет заказов, «забудь меня» -------------------------------------------------------------------

def test_no_orders_says_so():
    g = Guest("same")
    r = g("повтори прошлый заказ")
    assert r.startswith("Прошлого заказа не нашёл. Давайте соберу новый")


def test_no_orders_kazakh():
    g = Guest("same")
    r = g("алдыңғы тапсырысымды қайтала")
    assert r.startswith("Алдыңғы тапсырысты таппадым")


def test_cancelled_only_counts_as_none():
    g = Guest("same")
    orders.cancel(past("same", [item(DONER, 1)]), "same")
    assert g("как обычно").startswith("Прошлого заказа не нашёл")


def test_forget_me_deletes_history():
    g = Guest("same")
    past("same", [item(DONER, 1)])
    g("забудь меня")
    r = g("повтори прошлый заказ")
    assert r.startswith("Прошлого заказа не нашёл")


def test_repeat_words_inside_normal_order_are_not_repeat():
    from app import rules
    assert "repeat_order" not in rules.parse("хочу плов как обычный").intents
    assert "repeat_order" not in rules.parse("повторите адрес").intents
