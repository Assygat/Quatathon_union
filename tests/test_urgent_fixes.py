"""Срочные ошибки (29.12, блок 1).

1. Надпись любой кнопки, набранная руками, работает как кнопка («все верно» на итоге заказа).
2. «Заменить похожим» меняет блюдо с аллергеном, а не первое блюдо набора; потом «Подходит» / «Поменять».
3. Общий стол по коду: после имени отдельный вопрос «Есть аллергия?» с кнопкой «Нет»; точного блюда нет —
   похожие кнопками, ничего не добавляем; «Кто что выбрал»; краб-крем при аллергии на рыбу — «может содержать».
"""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, menu, storage, table, templates  # noqa: E402
from tests.test_table import Guest, runtime_db  # noqa: E402,F401

SARBON, MANTY, CRAB = "MK265", "MK293", "MK091"
SARBON_CART = "Заказ из меню, AFSONA: Салат «Сарбон» ×1, Манты «Афсона» ×1"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(table, "_wrong", {})
    monkeypatch.setenv("META_DISPLAY_NUMBER", "")


def labels(g):
    return [label for label, _ in g.last.options]


def kazakh(g):
    state = storage.load_state(g.user) or {}
    state["lang"] = "kk"
    storage.save_state(g.user, state)
    return g


def cart(g):
    return [tuple(x) for x in storage.load_state(g.user)["cart"]]


def to_confirm(g):
    g("донер из курицы 2 шт")
    g("1")                     # «Подходит»
    g("самовывоз")
    g("как можно скорее")      # допродажу пропускаем: сразу итог
    return g


# --- 1. надпись кнопки руками = кнопка ------------------------------------------------------------

@pytest.mark.parametrize("lang", ["ru", "kk"])
def test_every_option_label_typed_by_hand_works_as_button(lang):
    for key, (label, sent) in templates.OPTIONS[lang].items():
        buttons = [["Другое", "другое"], [label, sent]]
        assert engine.typed_button(buttons, label) == sent, key
        assert engine.typed_button(buttons, label.lower().replace("ё", "е") + ".") == sent, key
    assert engine.typed_button([["Всё верно", "да"]], "всё верно, но позже") == "всё верно, но позже"


@pytest.mark.parametrize("typed", ["всё верно", "все верно", "Всё верно!"])
def test_typed_all_ok_confirms_order(typed):
    g = to_confirm(Guest("ok" + str(len(typed))))
    assert labels(g)[0] == "Всё верно"
    r = g(typed)
    assert r.startswith("Готово! Заказ №") and "то же самое" not in r


def test_typed_all_ok_in_kazakh():
    g = Guest("okkz")
    for text in ("Сәлеметсіз бе, маған донер из курицы 2 дана керек", "1", "өзім алып кетемін", "тезірек"):
        g(text)
    assert labels(g)[0] == "Бәрі дұрыс"
    r = g("бари дурыс")                                     # без казахских букв
    assert "№" in r and "то же самое" not in r


def test_bot_and_table_buttons_typed_by_hand():
    g = Guest("btn")
    g("Привет")
    assert g("Выбрать в меню").startswith("Меню: ")            # кнопка приветствия
    t = Guest("tbtn")
    org = Guest("torg")
    short = re.search(r"Код стола: (\w{6})", org("нас 2, Wok Point, создай ссылку")).group(1)
    t(f"стол {short}")
    t("Аня")
    assert t("Нет").startswith("Можно взять из меню Wok Point:")
    assert t("Кто что выбрал").startswith("Кто что выбрал:")


# --- 2. «Заменить похожим» меняет блюдо с аллергеном ---------------------------------------------

def test_replace_similar_changes_the_allergen_dish_only():
    g = Guest("sim")
    g("аллергия на орехи")
    g(SARBON_CART)
    r = g("Заменить похожим")
    ids = [i for i, _ in cart(g)]
    assert MANTY in ids and SARBON not in ids and len(ids) == 2          # манты на месте, салат заменён
    assert "Вместо «Салат «Сарбон»» взял «" in r
    assert labels(g) == ["Подходит", "Поменять"]


def test_replace_similar_in_kazakh():
    g = kazakh(Guest("simkz"))
    g("жаңғаққа аллергия")
    g("Мәзірден тапсырыс, AFSONA: Салат «Сарбон» ×1, Манты «Афсона» ×1")
    assert labels(g) == ["Онсыз", "Ұқсасына ауыстыру", "Иә, қосу"]
    r = g("ұқсасына ауыстыру")
    ids = [i for i, _ in cart(g)]
    assert MANTY in ids and SARBON not in ids
    assert "«Салат «Сарбон»» орнына" in r
    assert labels(g) == ["Ұнайды", "Өзгерту"]


# --- 3. общий стол по коду --------------------------------------------------------------------

def table_of(rest, org="org"):
    o = Guest(org)
    short = re.search(r"Код стола: (\w{6})", o(f"нас 3, бюджет 30000, {rest}, создай ссылку")).group(1)
    return o, short, table.find_short(short)


def member(code, name):
    return next(m for m in table.view(code)["members"] if m["name"] == name)


def test_allergy_asked_after_name_and_second_message_understood():
    _, short, code = table_of("Wok Point")
    a = Guest("fish")
    a(f"стол {short}")
    r = a("Аня")
    assert "Есть аллергия или другие ограничения?" in r and labels(a) == ["Нет"]
    r = a("аллергия на рыбу")
    assert r.startswith("Учту: рыба.") and "1 - " in r
    r = a("краб-крем ролл")
    assert r == "«Краб-крем ролл» может содержать: рыба, а у вас аллергия на рыбу. Точно добавить?"
    assert member(code, "Аня")["items"] == []


def test_allergy_in_kazakh_second_message():
    _, short, code = table_of("Wok Point", "orgkz")
    a = Guest("fishkz")
    a(f"үстел {short}")
    a("Әлия")
    r = a("балыққа аллергия")
    assert r.startswith("Ескеремін: балық.")
    r = a("краб-крем ролл")
    assert "аллергия" in r.lower() and labels(a) == ["Онсыз", "Ұқсасына ауыстыру", "Иә, қосу"]


def test_allergy_named_later_checks_chosen_dishes():
    _, short, code = table_of("Wok Point", "org3")
    a = Guest("later")
    a(f"стол {short}")
    a("Бек")
    a("нет")
    a("краб-крем ролл")
    assert [x["dish_id"] for x in member(code, "Бек")["items"]] == [CRAB]
    r = a("аллергия на рыбу")
    assert "«Краб-крем ролл» может содержать: рыба" in r
    r = a("без него")
    assert r.startswith("Убрал: Краб-крем ролл.") and member(code, "Бек")["items"] == []


def test_no_exact_dish_shows_similar_buttons_and_adds_nothing():
    _, short, code = table_of("AFSONA", "org4")
    a = Guest("rice")
    a(f"стол {short}")
    a("Дана")
    a("нет")
    r = a("жареный рис с курицей")
    assert r.startswith("Точно «жареный рис с курицей» в меню AFSONA нет, ничего не добавил. Похожие:")
    assert member(code, "Дана")["items"] == []                         # «Рис» молча не добавили
    assert labels(a) and all(" · " in label for label in labels(a))     # кнопки: блюдо и цена
    first = re.search(r"1 - (.+) - ", r).group(1)
    assert f"Добавил: {first} ×1" in a(labels(a)[0])                     # надпись кнопки руками тоже работает


def test_exact_names_with_and_inside_are_kept_whole():
    _, short, code = table_of("Taksim Fast Food", "org5")
    a = Guest("and")
    a(f"стол {short}")
    a("Ерлан")
    a("нет")
    names = {d.name for d in menu.all_dishes() if d.restaurant == "Taksim Fast Food"}
    dish = next(n for n in ("Пицца и наггетсы", "Два бургера и наггетсы") if n in names)
    r = a(dish.lower())
    assert f"Добавил: {dish} ×1" in r


def test_who_chose_what_shows_names_dishes_sums_not_allergies():
    _, short, code = table_of("Wok Point", "org6")
    a, b = Guest("w1"), Guest("w2")
    a(f"стол {short}")
    a("Аня, аллергия на орехи")
    a("сомян 2 шт")
    b(f"стол {short}")
    b("Бек")
    b("нет")
    r = b("кто что выбрал")
    assert r.startswith("Кто что выбрал:\nАня: Сомян ×2 (6 380 ₸)\nБек: пока ничего\nВсего 6 380 ₸, осталось 23 620 ₸.")
    assert "орех" not in r
    kk = kazakh(Guest("w3"))
    kk(f"үстел {short}")
    kk("Әлия")
    kk("жоқ")
    assert kk("кім не таңдады").startswith("Кім не таңдады:\nАня: Сомян ×2 (6 380 ₸)")


def test_crab_cream_may_contain_fish_everywhere():
    crab = menu.get(CRAB)
    assert ("рыба", "maybe", "рыба") in menu.allergen_hits(crab, ("рыба",))
    assert "рыба" in menu.blocked_by(crab, allergens=("рыба",))
    tom_yam = next(d for d in menu.all_dishes() if d.name == "Том ям")
    assert not menu.allergen_hits(tom_yam, ("рыба",)) or "краб" in tom_yam.description.lower()
