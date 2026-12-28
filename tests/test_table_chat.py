"""«Общий стол» по коду (правка 29.12, пункт 4).

Кроме ссылки бот даёт код из 6 знаков и готовый текст для друзей со ссылкой wa.me. Друг пишет
«стол КОД» («үстел КОД»), называет имя и аллергию и выбирает блюда в чате: добавить, убрать,
«подбери мне», «готово», «выйти». Корзина общая со страницей /table, проверки те же.
Не больше 5 неверных кодов за 10 минут. Чужие аллергии не показываем.
"""

import re
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, menu, table  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_table import AT, BASE, Guest, runtime_db  # noqa: E402,F401

client = TestClient(app)
SARBON, MANTY = "MK265", "MK293"


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch):
    monkeypatch.setattr(table, "_wrong", {})
    monkeypatch.setenv("META_DISPLAY_NUMBER", "")


def make_table(rest="Wok Point", budget=30000, people=4):
    org = Guest("org")
    r = org(f"нас {people}, бюджет {budget}, {rest}, создай ссылку")
    short = re.search(r"Код стола: (\w{6})", r).group(1)
    return org, short, table.find_short(short)


def mine(code, name):
    return next(m for m in table.view(code)["members"] if m["name"] == name)


def labels(g):
    return [label for label, _ in g.last.options]


# --- код ----------------------------------------------------------------------------------------

def test_code_is_six_signs_same_in_latin_and_cyrillic():
    for _ in range(30):
        made = table.create("Wok Point", None, 2)
        assert len(made.short) == 6 and set(made.short) <= set("ABCEHKMPTX23456789")
        assert re.search(r"\d", made.short) and re.search(r"[A-Z]", made.short)
        assert table.find_short(made.short) == made.code
        assert table.info(made.code)["short"] == made.short


def test_code_found_in_text_from_any_keyboard():
    assert table.short_in("стол HK47M2") == "HK47M2"
    assert table.short_in("Үстел нк47м2") == "HK47M2"          # кириллица вместо латиницы
    assert table.short_in("стол код hk47m2, я Аня") == "HK47M2"
    for text in ("стол 5", "стол №5 диета", "закрыть стол", "стол закрыт", "стол 123456", "хочу на стол 4"):
        assert table.short_in(text) is None, text


def test_organizer_gets_code_and_text_for_friends():
    org, short, code = make_table()
    text = org.last.text
    assert f"Код стола: {short}. Друзья могут написать боту «стол {short}»" in text
    assert "Текст для друзей:\nСобираем общий заказ из Wok Point. Выберите себе блюда по ссылке: " \
           f"{BASE}/table/{code}\nИли напишите боту: «стол {short}»" in text
    assert f"Код стола: {short}" in org("привет")                # и в напоминании организатору


def test_friends_text_has_wa_link_when_number_is_set(monkeypatch):
    monkeypatch.setenv("META_DISPLAY_NUMBER", "+1 555 010 0000")
    org, short, _ = make_table()
    assert f"https://wa.me/15550100000?text=%D1%81%D1%82%D0%BE%D0%BB%20{short}" in org.last.text


def test_web_chat_gives_copy_button_with_friends_text():
    r = engine.handle_reply(IncomingMessage("web", "w-1", "web-org", "нас 3, Friday, создай ссылку"), at=AT)
    copy = next(link for link in r.links if link["kind"] == "copytext")
    assert copy["label"] == "Скопировать текст для друзей"
    assert copy["text"].startswith("Собираем общий заказ из Friday.") and "/table/" in copy["text"]
    js = client.get("/chat/static/chat.js").text
    assert 'l.kind === "copytext"' in js


# --- друг выбирает блюда в чате ----------------------------------------------------------------

def test_friend_joins_by_code_and_orders_in_chat():
    org, short, code = make_table()
    a = Guest("anya")
    r = a(f"стол {short}")
    assert r.startswith("Вы за общим столом, ресторан Wok Point. Общий бюджет: 30 000 ₸.")
    r = a("Аня")
    assert r == "Записал: Аня.\nЕсть аллергия или другие ограничения? Напишите, например: «аллергия на рыбу», " \
                "«стол 5», «без острого». Если нет — «Нет»."
    assert labels(a) == ["Нет"]
    r = a("нет")
    assert r.startswith("Можно взять из меню Wok Point:") and "1 - " in r
    r = a("сомян 2 шт")
    assert "Добавил: Сомян ×2, 6 380 ₸." in r and "осталось 23 620 ₸" in r
    assert [(x["name"], x["qty"]) for x in mine(code, "Аня")["items"]] == [("Сомян", 2)]   # та же корзина, что на /table
    r = a("подбери мне")
    assert r.startswith("Подобрал: ")
    assert len(mine(code, "Аня")["items"]) >= 2
    r = a("убрать")
    assert r.startswith("Какое убрать?")
    r = a("1")
    assert r.startswith("Убрал: Сомян.")
    assert "Сомян" not in [x["name"] for x in mine(code, "Аня")["items"]]
    r = a("готово")
    assert f"напишите «стол {short}», пока стол открыт" in r
    # организатор закрывает стол: блюда Ани в общем заказе
    r = org("закрыть стол")
    assert "Аня ·" in r


def test_choice_by_number_and_by_word():
    _, short, code = make_table()
    a = Guest("b1")
    a(f"стол {short}")
    a("Бек")
    r = a("рамен")
    assert r.startswith("Точно «рамен» в меню Wok Point нет, ничего не добавил. Похожие:") and "2 - " in r
    assert mine(code, "Бек")["items"] == []                     # точного блюда нет: ничего не добавили
    first = re.search(r"1 - (.+) - ", r).group(1)
    r = a("1")
    assert f"Добавил: {first} ×1" in r


def test_name_with_allergy_and_others_do_not_see_it():
    _, short, code = make_table("AFSONA", 20000, 2)
    a, b = Guest("an"), Guest("be")
    a(f"стол {short}")
    assert a("аллергия на орехи").startswith("Как вас записать?")      # имени нет — спрашиваем
    r = a("Дана, аллергия на орехи")
    assert "Учту: орехи." in r
    b(f"стол {short}")
    r = b("Бек")
    assert "орех" not in r and "Дана" not in r
    a("манты «афсона»")
    view = table.view(code)
    assert all("restrictions" not in m for m in view["members"])        # в общей корзине только блюда и суммы


def test_allergy_question_buttons_and_explicit_yes():
    _, short, code = make_table("AFSONA", 20000, 2)
    a = Guest("al")
    a(f"стол {short}")
    a("Дана, аллергия на орехи")
    r = a("салат «сарбон» и манты «афсона» 2 шт")
    assert "Добавил: Манты «Афсона» ×2" in r                           # подходящее сразу
    assert r.endswith("В описании «Салат «Сарбон»» указано: грецкий орех, а у вас аллергия на орехи. Точно добавить?")
    assert labels(a) == ["Без него", "Заменить похожим", "Да, добавить"]
    assert a("подходит").startswith("Добавлю только после ответа «Да, добавить».")
    assert SARBON not in [x["dish_id"] for x in mine(code, "Дана")["items"]]
    r = a("да, добавить")
    assert "Добавил: Салат «Сарбон» ×1" in r and "вы подтвердили сами" in r
    assert "безопас" not in r.lower()
    groups = table.groups(code)
    assert groups[0]["allergy"] == [{"name": "Салат «Сарбон»", "allergens": ["орехи"]}]


def test_allergy_replace_and_without():
    _, short, code = make_table("AFSONA", 20000, 2)
    a = Guest("al2")
    a(f"стол {short}")
    a("Дана, аллергия на орехи")
    a("салат сарбон")
    r = a("заменить похожим")
    assert r.startswith("Вместо «Салат «Сарбон»» взял «")
    a("салат сарбон")
    assert a("без него") == "Хорошо, «Салат «Сарбон»» не добавляю."
    assert SARBON not in [x["dish_id"] for x in mine(code, "Дана")["items"]]


def test_budget_is_checked_like_on_page():
    _, short, code = make_table("Wok Point", 3000, 2)
    a = Guest("bud")
    a(f"стол {short}")
    a("Аня")
    r = a("сомян 1")
    assert r == "«Сомян» не помещается в общий бюджет: осталось 3 000 ₸."
    assert mine(code, "Аня")["items"] == []


def test_leave_removes_my_dishes():
    _, short, code = make_table()
    a = Guest("lv")
    a(f"стол {short}")
    a("Аня")
    a("сомян")
    assert a("выйти") == "Вы вышли из-за стола, ваши блюда убраны."
    assert table.view(code)["members"] == []


def test_back_to_table_after_done():
    _, short, code = make_table()
    a = Guest("bk")
    a(f"стол {short}")
    a("Аня")
    a("сомян")
    a("готово")
    r = a(f"стол {short}")
    assert r.startswith("Вы снова за столом Wok Point.") and "Сомян ×1" in r


def test_closed_table_cannot_be_changed_from_chat():
    org, short, code = make_table()
    a = Guest("cl")
    a(f"стол {short}")
    a("Аня")
    a("сомян")
    org("закрыть стол")
    assert a("краб-крем ролл") == "Этот стол уже закрыт: менять заказ нельзя."


def test_kazakh_table_chat():
    _, short, _ = make_table()
    b = Guest("kz")
    r = b(f"үстел {short}")
    assert r.startswith("Сіз ортақ үстелдесіз, мейрамхана Wok Point.")
    assert b("Бек").startswith("Жаздым: Бек.\nАллергияңыз немесе басқа шектеуіңіз бар ма?")
    assert labels(b) == ["Жоқ"]
    assert b("жоқ").startswith("Wok Point мәзірінен алуға болады:")
    assert labels(b) == ["Маған таңдап бер", "Кім не таңдады", "Дайын"]
    assert b("шығу") == "Сіз үстелден шықтыңыз, тағамдарыңыз алынып тасталды."


# --- неверные коды ------------------------------------------------------------------------------

def test_five_wrong_codes_in_ten_minutes_then_blocked(monkeypatch):
    _, short, _ = make_table()
    g = Guest("brute")
    for left in (4, 3, 2, 1, 0):
        assert g("стол AB23CK").endswith(f"Осталось попыток: {left}.")
    assert g(f"стол {short}") == "Слишком много неверных кодов. Попробуйте через 10 минут."
    monkeypatch.setattr(hours, "now", lambda: AT + timedelta(minutes=11))
    assert g(f"стол {short}").startswith("Вы за общим столом")


def test_table_page_shows_code():
    made = table.create("Wok Point", None, 2)
    assert client.get(f"/api/table/{made.code}").json()["short"] == made.short
    js = client.get("/table-static/table.js").text
    assert "код для чата: " in js
