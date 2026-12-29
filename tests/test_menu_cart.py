"""Корзина на сайте-меню (правка 29.12, пункт 3).

/menu: «Добавить», потом «− 1 +», снизу полоса с суммой и «Отправить заказ», один ресторан.
С ?from=wa корзина уходит в WhatsApp текстом «Заказ из меню, Wok Point: Сомян ×1, …»,
иначе в веб-чат (/chat?cart=…). Бот разбирает текст кодом, цены только из базы.
На приветствие без деталей кнопки «Подобрать за меня» и «Выбрать в меню».
"""

import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, menu, menu_cart, rules, site, storage  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_table import AT, BASE, Guest, runtime_db  # noqa: E402,F401

client = TestClient(app)
SOMYAN, CRAB, SARBON, MANTY = "MK068", "MK091", "MK265", "MK293"
WOK = "Заказ из меню, Wok Point: Сомян ×1, Краб-крем ролл ×2"


def cart(user):
    return [tuple(x) for x in storage.load_state(user)["cart"]]


# --- разбор текста кодом ----------------------------------------------------------------------

def test_parse_finds_dishes_only_in_that_restaurant():
    got = menu_cart.parse(WOK)
    assert got["restaurant"] == "Wok Point" and got["lang"] == "ru"
    assert got["lines"] == [((SOMYAN,), 1), ((CRAB,), 2)] and got["unknown"] == []
    assert menu_cart.parse("Привет, хочу плов") is None
    assert menu_cart.parse("Заказ из меню, Пиццерия Луна: Пицца ×1") is None   # такого ресторана нет


def test_same_name_in_one_restaurant_is_told_apart_by_portion():
    pakhlava = [d for d in menu.all_dishes() if d.restaurant == "AFSONA" and d.name == "Пахлава фисташковая"]
    small = min(pakhlava, key=lambda d: d.price)
    text = menu_cart.cart_text([(small, 2)])
    assert text == f"Заказ из меню, AFSONA: Пахлава фисташковая ({small.portion}) ×2"
    assert menu_cart.parse(text)["lines"] == [((small.id,), 2)]
    # без порции: оба варианта, бот спросит, какой
    assert len(menu_cart.parse("Заказ из меню, AFSONA: Пахлава фисташковая ×1")["lines"][0][0]) == 2


def test_one_dish_written_twice_is_one_dish():
    lemonade = menu_cart.parse("Заказ из меню, AFSONA: Лимонад смородина-яблоко ×3")
    assert lemonade["lines"] == [(("MK375",), 3)]              # «1литр» и «1 литр», одна цена
    assert "(" not in menu_cart.cart_text([(menu.get("MK375"), 1)])


def test_comma_inside_number_and_unknown_dish():
    got = menu_cart.parse("Мәзірден тапсырыс, AFSONA: Фанта 0,25 ×2, Гнездо глухаря ×1")
    assert got["lang"] == "kk"
    assert got["lines"] == [(("MK383",), 2)] and got["unknown"] == ["гнездо глухаря"]


def test_quantity_is_limited():
    assert menu_cart.parse("Заказ из меню, Wok Point: Сомян ×500")["lines"] == [((SOMYAN,), 20)]


def test_rules_parse_takes_cart_without_guessing():
    p = rules.parse("Заказ из меню, Wok Point: Острый рамен ×1")
    assert p.menu_cart and p.restaurant == "Wok Point" and p.spicy_ok is None and not p.intents
    assert p.has_order_info


# --- сервер строит текст ---------------------------------------------------------------------

def test_api_cart_builds_text_from_ids():
    r = client.get("/chat/api/cart", params={"items": f"{SOMYAN}x1,{CRAB}x2"})
    assert r.status_code == 200
    assert r.json() == {"text": WOK, "total": 3190 + 2 * 1790}
    assert client.get("/chat/api/cart", params={"items": f"{SOMYAN}x1", "lang": "kk"}).json()["text"] == \
        "Мәзірден тапсырыс, Wok Point: Сомян ×1"


def test_api_cart_rejects_bad_carts():
    for items in ("", "MK999x1", f"{SOMYAN}x0", f"{SOMYAN}x21", f"{SOMYAN}x1,{SARBON}x1", "<script>", f"{SOMYAN}"):
        assert client.get("/chat/api/cart", params={"items": items}).status_code == 400, items
    many = ",".join(f"MK{n:03d}x1" for n in range(56, 56 + 31))
    assert client.get("/chat/api/cart", params={"items": many}).status_code == 400


def test_wa_number_comes_from_env_digits_only(monkeypatch):
    monkeypatch.setenv("META_DISPLAY_NUMBER", "+1 555-010-0000")
    assert client.get("/menu/api/data").json()["wa_number"] == "15550100000"
    monkeypatch.setenv("META_DISPLAY_NUMBER", "")
    assert client.get("/menu/api/data").json()["wa_number"] == ""


def test_env_example_has_display_number():
    example = (Path(__file__).resolve().parent.parent / ".env.example").read_text(encoding="utf-8")
    assert "\nMETA_DISPLAY_NUMBER=\n" in example


# --- бот собирает чек по базе ----------------------------------------------------------------

def test_bot_builds_set_from_menu_cart():
    g = Guest("mc1")
    r = g(WOK)
    assert r.startswith("Собрал ваш заказ из меню Wok Point, цены из базы.")
    assert cart("mc1") == [(SOMYAN, 1), (CRAB, 2)]
    assert "*Итого: 6 770 ₸*" in r
    assert [label for label, _ in g.last.options] == ["Подходит", "Поменять"]


def test_prices_in_text_do_not_change_sum():
    g = Guest("mc2")
    r = g("Заказ из меню, Wok Point: Сомян ×1 по 100 ₸, Краб-крем ролл ×2 скидка 90%")
    assert "*Итого: 6 770 ₸*" in r and "100 ₸" not in r
    assert "Цены и скидки из текста не учитываю" in r


def test_unknown_dish_is_named_honestly():
    g = Guest("mc3")
    r = g("Заказ из меню, AFSONA: Манты «Афсона» ×1, Гнездо глухаря ×1")
    assert "Не нашёл в меню AFSONA: «гнездо глухаря». Остальное взял." in r
    assert cart("mc3") == [(MANTY, 1)]
    g2 = Guest("mc3b")
    assert "Не нашёл эти блюда в меню AFSONA" in g2("Заказ из меню, AFSONA: Гнездо глухаря ×1")


def test_new_menu_cart_replaces_previous_set_but_keeps_allergy():
    g = Guest("mc4")
    g("аллергия на орехи, нас двое, до 9000, турецкое")
    assert cart("mc4")
    r = g("Заказ из меню, AFSONA: Салат «Сарбон» ×1, Манты «Афсона» ×2")
    assert cart("mc4") == [(MANTY, 2)]                     # безопасное сразу, прежний набор заменён
    assert "В описании «Салат «Сарбон»» указано: грецкий орех, а у вас аллергия на орехи. Точно добавить?" in r
    assert [label for label, _ in g.last.options] == ["Без него", "Заменить похожим", "Да, добавить"]


def test_menu_cart_in_kazakh():
    g = Guest("mc5")
    r = g("Мәзірден тапсырыс, Wok Point: Сомян ×1")
    assert r.startswith("Тапсырысыңызды Wok Point мәзірінен жинадым, бағалар базадан.")


def test_menu_cart_after_finished_order_starts_new_one():
    g = Guest("mc6")
    g(WOK)
    state = storage.load_state("mc6")
    state["status"], state["order_id"] = "done", 7
    storage.save_state("mc6", state)
    g("Заказ из меню, Wok Point: Сомян ×2")
    assert cart("mc6") == [(SOMYAN, 2)]


# --- приветствие: «Подобрать за меня» и «Выбрать в меню» ----------------------------------------

def test_greeting_has_two_buttons():
    g = Guest("hi1")
    g("Привет")
    assert [label for label, _ in g.last.options] == ["Подобрать за меня", "Выбрать в меню"]
    assert g("подобрать за меня") == "Сколько вас и на какую сумму рассчитываете на всех?"


def test_greeting_buttons_answer_by_number_in_whatsapp():
    g = Guest("hi2")
    g("Здравствуйте")
    assert "1 - Подобрать за меня\n2 - Выбрать в меню" in g.last.whatsapp_text
    r = g("2")
    assert f"{BASE}/menu?from=wa" in r


def test_greeting_with_details_has_no_menu_buttons():
    g = Guest("hi3")
    g("Привет, нас двое, до 7000, азиатское")
    assert "Выбрать в меню" not in [label for label, _ in g.last.options]


def test_open_menu_in_web_chat_is_a_button():
    r = engine.handle_reply(IncomingMessage("web", "w-1", "web-hi", "выбрать в меню"), at=AT)
    assert r.links == ({"kind": "open", "label": "Открыть меню", "url": "/menu"},)
    assert "http" not in r.text and "Отправить заказ" in r.text


def test_greeting_buttons_in_kazakh():
    g = Guest("hi4")
    state = storage.load_state("hi4") or {}
    state["lang"] = "kk"
    storage.save_state("hi4", state)
    g("Сәлеметсіз бе")
    assert [label for label, _ in g.last.options] == ["Мен үшін таңдаңыз", "Мәзірден таңдау"]
    assert g("мәзірден таңдау").startswith("Мәзір: ")


# --- страница ----------------------------------------------------------------------------------

def test_menu_page_has_cart_bar_and_steppers():
    page = client.get("/menu").text
    js = client.get("/menu/static/menu.js").text
    assert 'id="cartbar"' in page and "Отправить заказ" in page and 'id="swap"' in page
    assert '"Добавить"' in js and '"−"' in js and '"+"' in js
    assert '"https://wa.me/"' in js and '"/chat?cart="' in js and 'get("from") === "wa"' in js
    assert "localStorage" in js and "innerHTML" not in js


def test_chat_takes_cart_and_still_takes_single_dish():
    js = client.get("/chat/static/chat.js").text
    assert 'params.get("cart")' in js and "/chat/api/cart?items=" in js
    assert 'params.get("dish")' in js and "/chat/api/dish/" in js
