"""Диалог (29.12, блок 2).

4. Названо блюдо и количество: бюджет, людей и острое не спрашиваем, сразу собираем заказ.
5. Блюда нет в названном ресторане: «В Taksim … нет. Есть в других:» и кнопки «ресторан · цена»;
   «Да, это то», «пеперони», «пепперони пицца», «которая стоит 4990», «Маргарита» меняет выбранную пиццу.
6. «Не добавляй», «всё, заказывай», «давай оформляй»: больше ничего не предлагаем.
7. Допродажа и вопрос про адрес — отдельными сообщениями.
8. Прошлый адрес этого же гостя: «На прошлый адрес: …?», «Да» / «Другой адрес», «на тот же адрес»; «забудь меня».
9. Для курьера один вопрос: «Квартира, подъезд, этаж, домофон?», «Частный дом» / «Пропустить»; в заказе и панели.
10. Разговора в базе нет, а гость отвечает «да» или жмёт кнопку: «Я обновился и потерял наш разговор…».
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, legal, menu, orders, panel, storage  # noqa: E402
from tests.test_table import Guest, runtime_db  # noqa: E402,F401

PEPPERONI_WOK, PEPPERONI_AFSONA, MARGARITA_WOK, CAESAR_WOK = "MK073", "MK324", "MK075", "MK074"


def labels(g):
    return [label for label, _ in g.last.options]


def state(g):
    return storage.load_state(g.user)


def cart(g):
    return [tuple(x) for x in state(g)["cart"]]


def ordered(g, *first, address="ул. Тестовая 5, по городу, через 2 часа"):
    """Заказ доставкой: блюдо, «доставка», «нет» на допродажу, адрес."""
    for text in first or ("донер из курицы 3 шт",):
        g(text)
    r = g("доставка")
    if "Добавить " in r:
        r = g("нет")
    if address:
        r = g(address)
    return r


# --- 4. блюдо и количество: сразу заказ ------------------------------------------------------------

@pytest.mark.parametrize("first, pick", [("одну пиццу пепперони", "1"), ("бір пицца пепперони", "1"),
                                         ("одну пиццу пепперони", "я один, бери это")])
def test_named_dish_with_quantity_builds_order_without_people_and_budget(first, pick):
    g = Guest()
    g(first)
    r = g(pick)
    assert cart(g) == [(PEPPERONI_WOK, 1)]
    assert "Сколько вас" not in r and "бюджет" not in r.lower() and "остр" not in r
    assert labels(g) in (["Подходит", "Поменять"], ["Ұнайды", "Өзгерту"])


# --- 5. блюда нет в названном ресторане ------------------------------------------------------------

def test_dish_missing_in_named_restaurant_shows_others_as_buttons():
    g = Guest()
    r = g("пицца пепперони из Taksim")
    assert r.startswith("В Taksim Fast Food нет «пицца пепперони». Есть в других:")
    assert labels(g)[:2] == ["Пицца пепперони, Wok Point · 3 190 ₸", "Пицца пепперони, AFSONA · 3 990 ₸"]
    assert state(g)["restaurant"] is None and cart(g) == []


def test_dish_missing_in_named_restaurant_kazakh():
    g = Guest()
    r = g("Taksim-нан бір пицца пепперони")
    assert r.startswith("Taksim Fast Food мәзірінде «пицца пепперони» жоқ. Басқаларында бар:")
    assert "Пицца пепперони, Wok Point · 3 190 ₸" in labels(g)


def test_one_other_restaurant_yes_this_one_picks_it():
    g = Guest()
    r = g("пицца цезарь из Taksim")
    assert "Есть в других:" in r and labels(g) == ["Wok Point · 3 190 ₸"]     # блюдо одно: ресторан и цена
    g("да, это то")
    assert state(g)["want"][0]["id"] == CAESAR_WOK


def test_one_other_restaurant_kazakh_yes():
    g = Guest()
    g("Taksim-нан пицца цезарь")
    g("иә")
    assert state(g)["want"][0]["id"] == CAESAR_WOK


@pytest.mark.parametrize("text", ["пеперони пицца", "пепперони пицца", "пицца пеперони", "маған пеперони пицца"])
def test_pepperoni_typo_and_reversed_order(text):
    g = Guest()
    g(text)
    ids = state(g)["choosing"]["ids"]
    assert PEPPERONI_WOK in ids and PEPPERONI_AFSONA in ids
    assert "MK189" in ids                       # «ПИЦЦА ПЕПЕРОНИ» в NAN тоже находится


def test_choice_by_price():
    g = Guest()
    g("пицца пепперони из Taksim")
    g("которая стоит 3990")
    assert state(g)["want"][0]["id"] == PEPPERONI_AFSONA


def test_choice_by_price_two_dishes_asks_only_between_them():
    g = Guest()
    g("хочу пиццу")
    r = g("которая стоит 3190")
    assert sorted(state(g)["choosing"]["ids"]) == [PEPPERONI_WOK, CAESAR_WOK]
    assert "Маргарита" not in r


def test_choice_by_price_that_is_not_in_the_list():
    g = Guest()
    g("хочу пиццу")
    r = g("за 9990")
    assert r.startswith("Ни одно блюдо из списка не стоит 9 990 ₸.") and "Какое выбрать?" in r


def test_choice_by_price_kazakh():
    g = Guest()
    g("Taksim-нан пицца пепперони")
    g("3990 тұратыны")
    assert state(g)["want"][0]["id"] == PEPPERONI_AFSONA


def test_margarita_replaces_chosen_pizza_in_the_set():
    g = Guest()
    g("одну пиццу пепперони")
    g("1")
    r = g("маргарита")
    assert cart(g) == [(MARGARITA_WOK, 1)]       # заменила пепперони, ресторан тот же
    assert "Пицца «Маргарита»" in r and "Пицца пепперони" not in r


def test_margarita_while_choosing_replaces_and_does_not_auto_pick():
    g = Guest()
    g("пицца пепперони 1 шт")
    r = g("маргарита")
    assert "Пока взял" not in r
    assert all("аргарит" in menu.get(i).name.lower() for i in state(g)["choosing"]["ids"])


def test_and_margarita_adds_second_pizza():
    g = Guest()
    g("одну пиццу пепперони")
    g("1")
    g("и одну маргариту")
    assert dict(cart(g)) == {PEPPERONI_WOK: 1, MARGARITA_WOK: 1}


def test_omelet_with_pepperoni_is_one_dish():
    g = Guest()
    g("омлет с пепперони")
    assert len(state(g)["want"]) == 1


# --- 6. «всё, заказывай» -------------------------------------------------------------------------

@pytest.mark.parametrize("stop", ["всё, заказывай", "не добавляй, давай оформляй", "больше ничего не надо",
                                  "басқа ештеңе керек емес"])
def test_no_more_offers_after_stop_words(stop):
    g = Guest()
    g("плов чайханский 2")
    r = g(stop)
    assert "Добавить" not in r and labels(g) in (["Доставка", "Самовывоз"], ["Жеткізу", "Өзім алып кетемін"])
    r = g("доставка")
    assert "Добавить" not in r and "қосайын" not in r and ("адрес" in r or "мекенжай" in r)
    assert state(g)["upsell_declined"]


# --- 7. допродажа отдельным сообщением ---------------------------------------------------------------

def test_upsell_comes_alone_then_address_question():
    g = Guest()
    g("донер из курицы 2 шт")
    r = g("доставка")
    assert "Добавить" in r and "адрес" not in r
    assert labels(g) == ["Да, добавить", "Нет, не надо"]
    r = g("да")
    assert r.startswith("Добавил ") and "Напишите одним сообщением:" in r and "адрес" in r
    assert "Добавить" not in r


def test_upsell_alone_kazakh():
    g = Guest()
    g("маған тауық донер 2 дана")
    g("1")
    r = g("жеткізу")
    assert "қосайын ба" in r and "мекенжай" not in r
    r = g("жоқ")
    assert "мекенжай" in r


# --- 8. прошлый адрес ------------------------------------------------------------------------------------

def test_previous_address_offered_to_same_guest_only():
    g = Guest("same")
    ordered(g)
    g("кв 12, подъезд 2")
    g("да")
    assert state(g)["status"] == "done"
    r = ordered(g, "донер из курицы 3 шт", address=None)
    assert "На прошлый адрес: ул. Тестовая 5, кв 12, подъезд 2?" in r
    assert labels(g) == ["Да", "Другой адрес"]
    g("да")
    assert state(g)["address"] == "ул. Тестовая 5" and state(g)["zone"] == "city"
    assert state(g)["address_extra"] == "кв 12, подъезд 2"
    other = Guest("other")
    r = ordered(other, address=None)
    assert "прошлый адрес" not in r and "Напишите одним сообщением" in r


def test_same_address_words_and_other_address_button():
    g = Guest("same")
    ordered(g)
    g("частный дом")
    g("да")
    r = ordered(g, address="на тот же адрес через 2 часа")
    assert "Адрес: ул. Тестовая 5" in r and "Для курьера: частный дом" in r and "Адрес верный?" in r
    g("да")
    r = ordered(g, address=None)
    assert "На прошлый адрес" in r
    r = g("другой адрес")
    assert "Напишите одним сообщением" in r and state(g)["address"] is None


def test_cancelled_order_address_is_not_offered():
    g = Guest("same")
    ordered(g)
    g("пропустить")
    g("да")
    orders.cancel(state(g)["order_id"], "same")
    r = ordered(g, address=None)
    assert "прошлый адрес" not in r


def test_previous_address_kazakh_and_forget_me():
    g = Guest("same")
    ordered(g)
    g("пропустить")
    g("да")
    g("маған тауық донер 2 дана")
    g("1")
    r = g("жеткізу")
    if "қосайын ба" in r:
        r = g("жоқ")
    assert "Өткен мекенжайға жеткізейін бе: ул. Тестовая 5?" in r and labels(g) == ["Иә", "Басқа мекенжай"]
    g("забудь меня")
    assert storage.user_orders("same") == []
    r = ordered(g, address=None)
    assert "прошлый адрес" not in r


def test_previous_address_is_not_sent_to_ai(monkeypatch):
    sent = []
    monkeypatch.setattr(engine.llm, "parse", lambda text, user: sent.append(text) or engine.llm.Result(None, "no_key"))
    monkeypatch.setattr(engine.llm, "wanted", lambda *a: True)
    g = Guest("same")
    ordered(g)
    g("пропустить")
    g("да")
    ordered(g, address=None)
    g("да")
    assert sent and not any("Тестовая" in s for s in sent)


def test_privacy_mentions_previous_address():
    assert "На прошлый адрес?" in legal.PRIVACY and "заказы с адресами" in legal.PRIVACY


# --- 9. для курьера ------------------------------------------------------------------------------------

def test_courier_question_buttons_order_and_panel():
    g = Guest()
    r = ordered(g)
    assert r == "Для курьера: квартира, подъезд, этаж, домофон?" and labels(g) == ["Частный дом", "Пропустить"]
    r = g("кв 12, подъезд 2, этаж 3, домофон 12")
    assert "Для курьера: кв 12, подъезд 2, этаж 3, домофон 12" in r and "Адрес верный?" in r
    g("да")
    order_id = state(g)["order_id"]
    assert storage.get_order(order_id)["address_extra"] == "кв 12, подъезд 2, этаж 3, домофон 12"
    assert panel.card(orders.get(order_id))["courier"] == "кв 12, подъезд 2, этаж 3, домофон 12"


def test_courier_skip_and_private_house_kazakh():
    g = Guest()
    g("маған тауық донер 2 дана")
    g("1")
    r = g("жеткізу")
    if "қосайын ба" in r:
        g("жоқ")
    r = g("ул. Тестовая 5, қала ішінде, 19:00")
    assert r == "Курьерге: пәтер, кіреберіс, қабат, домофон?" and labels(g) == ["Жеке үй", "Өткізіп жіберу"]
    r = g("жеке үй")
    assert "Курьерге: жеке үй" in r


def test_courier_skip_hides_the_line():
    g = Guest()
    ordered(g)
    r = g("пропустить")
    assert "Адрес верный?" in r and "Для курьера:" not in r and state(g)["address_extra"] == ""


def test_apartment_in_address_is_not_asked_again():
    g = Guest()
    r = ordered(g, address="ул. Тестовая 10, кв 5, по городу, через 2 часа")
    assert "Адрес верный?" in r and "Для курьера" not in r


# --- 10. сервер потерял разговор ----------------------------------------------------------------------

@pytest.mark.parametrize("text, lang", [("да", "ru"), ("Подходит", "ru"), ("2", "ru"), ("Всё верно", "ru"),
                                        ("иә", "kk"), ("Ұнайды", "kk"), ("Бәрі дұрыс", "kk")])
def test_lost_conversation_answer_is_honest(text, lang):
    g = Guest()
    r = g(text)
    if lang == "ru":
        assert r == "Я обновился и потерял наш разговор, извините. Напишите, что хотите, сколько вас и бюджет."
    else:
        assert r.startswith("Мен жаңардым да, әңгімемізді жоғалттым")


def test_lost_conversation_after_restart_mid_order():
    g = Guest()
    g("донер из курицы 2 шт")
    storage.delete_state(g.user)            # сервер перезапустился, разговора нет
    assert g("подходит").startswith("Я обновился и потерял наш разговор")
    assert "Taksim" in g("донер из курицы 2 шт")       # дальше обычный заказ


@pytest.mark.parametrize("text", ["привет", "хочу плов", "Подобрать за меня", "доставка"])
def test_normal_first_messages_are_not_lost(text):
    g = Guest()
    assert "потерял наш разговор" not in g(text)
