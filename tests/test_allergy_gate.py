"""Гость сам выбрал блюдо со своим аллергеном (правка 29.12).

Правило: сначала находим названное блюдо по всей базе, потом проверяем ограничения. Если в нём
аллерген гостя, блюдо не добавляем, не выбрасываем молча и не подменяем, а спрашиваем:
«Без него», «Заменить похожим», «Да, добавить». Добавляем только после явного «да» и только
названные блюда. Одинаково для текста, голоса, кнопки на /menu, корзины и общего стола.
"""

import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import menu, panel, receipts, storage, table, table_page  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_table import Guest, runtime_db  # noqa: E402,F401

SARBON, PANCAKE, LULYA, MANTY = "MK265", "MK149", "MK215", "MK293"
BUTTONS = ["Без него", "Заменить похожим", "Да, добавить"]


def want_ids(user):
    return [i.get("id") for i in storage.load_state(user)["want"]]


def cart_ids(user):
    return [i for i, _ in storage.load_state(user)["cart"]]


def labels(g):
    return [label for label, _ in g.last.options]


def nuts(g):
    g("аллергия на орехи")
    return g


# --- найти блюдо по всей базе и спросить -----------------------------------------------------

def test_sarbon_is_found_and_asked_not_replaced_by_other_salads():
    g = nuts(Guest("sarbon"))
    r = g("хочу Салат «Сарбон»")
    assert r == "В описании «Салат «Сарбон»» указано: грецкий орех, а у вас аллергия на орехи. Точно добавить?"
    assert labels(g) == BUTTONS
    assert "Саркыт" not in r and "Гулсара" not in r                 # раньше предлагал другие салаты
    assert cart_ids("sarbon") == []


def test_chocolate_pancake_from_nan_is_asked():
    g = Guest("pancake")
    r = g("аллергия на орехи, хочу ШОКОЛАДНЫЙ ПАНКЕЙК из NAN")
    assert r == "В описании «ШОКОЛАДНЫЙ ПАНКЕЙК» указано: нутелла, а у вас аллергия на орехи. Точно добавить?"
    assert labels(g) == BUTTONS and cart_ids("pancake") == []


def test_nan_style_lulya_may_contain_nuts():
    g = Guest("lulya")
    r = g("аллергия на орехи, НАН СТАЙЛ ЛЮЛЯ")
    # орехи в описании не названы, но обычно есть в мухаммаре (likely_hidden): «может содержать»
    assert r == "«НАН СТАЙЛ ЛЮЛЯ» может содержать: орехи, а у вас аллергия на орехи. Точно добавить?"
    assert labels(g) == BUTTONS and cart_ids("lulya") == []


def test_basket_safe_dish_added_at_once_and_one_question_for_the_rest():
    g = nuts(Guest("basket"))
    r = g("Салат «Сарбон» ×1, Манты «Афсона» ×1")
    assert cart_ids("basket") == [MANTY]                              # безопасное — сразу в наборе
    assert "Манты «Афсона»  ×1\n2 990 ₸" in r
    assert r.rstrip().endswith("В описании «Салат «Сарбон»» указано: грецкий орех, "
                               "а у вас аллергия на орехи. Точно добавить?")
    assert labels(g) == BUTTONS
    r = g("да, добавить")
    assert sorted(cart_ids("basket")) == [SARBON, MANTY]


def test_two_allergen_dishes_one_common_question_with_list():
    g = nuts(Guest("two"))
    r = g("ШОКОЛАДНЫЙ ПАНКЕЙК ×1, НАН СТАЙЛ ЛЮЛЯ ×1")
    assert "В этих блюдах может быть ваш аллерген (орехи):" in r
    assert "- «ШОКОЛАДНЫЙ ПАНКЕЙК»: указано в описании (нутелла)" in r
    assert "- «НАН СТАЙЛ ЛЮЛЯ»: может содержать (орехи)" in r
    assert labels(g) == ["Без них", "Заменить похожими", "Да, добавить"]


def test_allergy_named_after_choice_checks_chosen_dish():
    g = Guest("after")
    g("хочу Салат «Сарбон»")
    r = g("аллергия на орехи")
    assert "В описании «Салат «Сарбон»» указано: грецкий орех" in r and labels(g) == BUTTONS


def test_allergy_named_after_set_is_shown_checks_the_set():
    g = Guest("after2")
    g("Салат «Сарбон» ×1, Манты «Афсона» ×1")
    assert sorted(cart_ids("after2")) == [SARBON, MANTY]
    r = g("у меня аллергия на орехи")
    assert "В описании «Салат «Сарбон»» указано: грецкий орех" in r and labels(g) == BUTTONS


# --- ответы -----------------------------------------------------------------------------------

def test_without_it_drops_dish_and_says_so():
    g = nuts(Guest("no"))
    g("хочу Салат «Сарбон»")
    r = g("без него")
    assert "Хорошо, «Салат «Сарбон»» не добавляю." in r
    assert SARBON not in want_ids("no") + cart_ids("no")


def test_replace_with_similar_takes_salad_without_nuts_from_same_restaurant():
    g = nuts(Guest("similar"))
    g("Салат «Сарбон» ×1")
    r = g("заменить похожим")
    new = menu.get(want_ids("similar")[0])
    assert new.id != SARBON and new.restaurant == "AFSONA" and new.course == "салат"
    assert not menu.allergen_hits(new, ["орехи"])
    assert f"Вместо «Салат «Сарбон»» взял «{new.name}»" in r and "полный состав уточнит оператор" in r


def test_fits_and_all_right_are_not_consent():
    g = nuts(Guest("fits"))
    g("Салат «Сарбон» ×1")
    first, second = g("подходит"), g("всё верно")
    assert "Добавлю только после ответа «Да, добавить»" in first and "Точно добавить?" in first
    assert "Без явного «Да, добавить» это блюдо в заказ не кладу." in second and "Точно добавить?" in second
    assert SARBON not in cart_ids("fits")


def test_number_button_works_like_text():
    g = nuts(Guest("digit"))
    g("Салат «Сарбон» ×1")
    g("3")                                              # «3 - Да, добавить» в WhatsApp
    assert cart_ids("digit") == [SARBON]


def test_consent_is_only_for_named_dish():
    g = nuts(Guest("once"))
    g("Салат «Сарбон» ×1")
    g("да, добавить")
    r = g("и ещё Дубайский шоколад")
    assert "В описании «Дубайский шоколад» указано: фисташки" in r       # согласие на Сарбон сюда не переходит


def test_consent_is_marked_in_set_order_panel_and_receipt():
    g = nuts(Guest("yes"))
    g("Салат «Сарбон» ×1, Манты «Афсона» ×1")
    r = g("да, добавить")
    assert "! В «Салат «Сарбон»» указано: орехи. Добавил по вашей просьбе" in r
    g("самовывоз")
    g("как можно скорее, картой")
    g("да")
    order_id = storage.load_state("yes")["order_id"]
    order = storage.get_order(order_id)
    assert order["allergy_confirmed"] == [{"name": "Салат «Сарбон»", "allergens": ["орехи"], "who": ""}]
    assert panel.allergy_line(order["allergy_confirmed"][0]) == \
        "Гость с аллергией на орехи сам подтвердил: Салат «Сарбон»"
    note = receipts.receipt_order(order_id, order)["note"]
    assert "Гость сам подтвердил блюда с аллергеном: «Салат «Сарбон»»." in note


def test_never_says_safe():
    g = nuts(Guest("safe"))
    replies = [g("Салат «Сарбон» ×1, Манты «Афсона» ×1"), g("заменить похожим"), g("нас двое, до 10000")]
    for r in replies:
        assert "безопасн" not in r.lower() and "можно есть" not in r.lower()


def test_regular_selection_still_never_offers_allergens():
    g = Guest("plain")
    g("аллергия на орехи, нас двое, до 12000, AFSONA")
    for dish_id in cart_ids("plain"):
        assert not menu.allergen_hits(menu.get(dish_id), ["орехи"])


# --- казахский --------------------------------------------------------------------------------

def test_kazakh_whole_answer_is_kazakh():
    g = Guest("kk")
    r = g("жаңғаққа аллергия")
    assert r.startswith("Ескеремін: жаңғақ.") and "Учту" not in r and "орехи" not in r
    r = g("Салат «Сарбон» керек")
    assert r == "«Салат «Сарбон»» сипаттамасында көрсетілген: жаңғақ. Сізде аллергия бар: жаңғақ. Шынымен қосайын ба?"
    assert labels(g) == ["Онсыз", "Ұқсасына ауыстыру", "Иә, қосу"]
    r = g("онсыз")
    assert "қоспаймын" in r and SARBON not in want_ids("kk")


# --- кнопка на /menu, голос, общий стол -------------------------------------------------------

def test_menu_button_dish_is_asked_the_same_way():
    client = TestClient(app)
    text = client.get(f"/chat/api/dish/{SARBON}").json()["text"]
    g = nuts(Guest("menu"))
    r = g(text)
    assert "В описании «Салат «Сарбон»» указано: грецкий орех" in r and labels(g) == BUTTONS


def test_table_page_asks_before_adding_allergen_and_hides_it_from_others():
    table_page.per_ip.clear()
    table_page.per_member.clear()
    t = table.create("AFSONA", 30000, 2)
    c = TestClient(app)
    me = c.post(f"/api/table/{t.code}/join", json={"name": "Аня", "restrictions": "аллергия на орехи"}).json()["member"]
    other = c.post(f"/api/table/{t.code}/join", json={"name": "Бек"}).json()["member"]
    r = c.post(f"/api/table/{t.code}/items", json={"dish_id": SARBON}, headers={"X-Member": me})
    assert r.status_code == 409 and r.json()["error"] == "allergy"
    assert r.json()["message"] == ("В описании «Салат «Сарбон»» указано: грецкий орех, "
                                   "а у вас аллергия на орехи. Точно добавить?")
    similar = menu.get(r.json()["similar"]["id"])
    assert similar.restaurant == "AFSONA" and not menu.allergen_hits(similar, ["орехи"])
    assert table.view(t.code, me)["members"][0]["items"] == []           # без согласия не добавили
    r = c.post(f"/api/table/{t.code}/items", json={"dish_id": SARBON, "allergy_ok": True}, headers={"X-Member": me})
    assert r.status_code == 200
    seen_by_other = str(c.get(f"/api/table/{t.code}", headers={"X-Member": other}).json())
    assert "орех" not in seen_by_other and "аллерг" not in seen_by_other   # чужие аллергии не видны
    groups = table.groups(t.code)
    assert groups[0]["allergy"] == [{"name": "Салат «Сарбон»", "allergens": ["орехи"]}]


def test_table_menu_marks_allergen_dishes_for_the_dialog():
    table_page.per_ip.clear()
    table_page.per_member.clear()
    t = table.create("AFSONA", 30000, 2)
    me = table.join(t.code, "Аня", "аллергия на орехи")["member"]
    dishes = {d["id"]: d for d in table.menu_for(t.code, me)}
    assert dishes[SARBON]["allergy"] is True and dishes[MANTY]["allergy"] is False
