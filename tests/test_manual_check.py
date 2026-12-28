"""Ошибки из ручной проверки 27.12 (CLAUDE.md §9): каждая закрыта диалогом целиком, без ИИ."""

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, menu, rules, storage  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.state import DialogState  # noqa: E402
from app.text import has_kz_letters  # noqa: E402

AT = datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ)


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")


class Guest:
    def __init__(self, user="guest", at=AT):
        self.user, self.at, self.n = user, at, 0
        self.last = None

    def __call__(self, text: str) -> str:
        self.n += 1
        self.last = engine.handle_reply(IncomingMessage("test", f"{self.user}-{self.n}", self.user, text), at=self.at)
        return self.last.text

    @property
    def state(self) -> DialogState:
        return DialogState.from_dict(storage.load_state(self.user))

    def cart(self) -> dict[str, int]:
        return {menu.get(i).name: q for i, q in self.state.cart}

    def finish(self, *messages: str) -> str:
        r = ""
        for m in messages:
            r = self(m)
        assert self.state.status == "done", r
        return r


def ask_budget(reply: str) -> bool:
    return bool(re.search(r"на какую сумму|бюджет\?|сколько вас и", reply.lower()))


# --- 1. Названное блюдо держим до конца, количество, получение и время не теряем ---------

def test_plov_and_tea_then_two_then_not_spicy_keeps_plov_to_the_end():
    g = Guest()
    r = g("хочу плов и чай")
    assert "1 - Плов чайханский, AFSONA - 3 390 ₸" in r              # вариантов несколько: выбор
    r = g("двое")
    assert g.cart() == {"Плов чайханский": 2}                         # гость не выбрал: взяли первый и сказали
    assert "Пока взял «Плов чайханский»" in r and "Taksim" not in r
    r = g("без острого")
    assert g.cart() == {"Плов чайханский": 2} and "Taksim" not in r
    g.finish("самовывоз", "как можно скорее, наличные, нет", "да")
    order = storage.get_order(g.state.order_id)
    assert [i["name"] for i in order["items"]] == ["Плов чайханский"] and order["items"][0]["qty"] == 2


def test_doner_two_pieces_pickup_in_two_hours_keeps_everything():
    g = Guest()
    r = g("донер с курицей 2 шт самовывоз через 2 часа")
    assert "1 - Сэндвич-донер курица, Taksim Fast Food - 1 590 ₸" in r
    assert "2 - Донер из курицы, Taksim Fast Food - 2 890 ₸" in r
    r = g("2")
    assert g.cart() == {"Донер из курицы": 2}
    assert g.state.method == "pickup"
    assert datetime.fromisoformat(g.state.time) == AT + timedelta(hours=2)
    assert not ask_budget(r) and "Напишите время" not in r            # известное не переспрашиваем
    r = g("наличные, нет")
    assert "*Ваш заказ*" in r and "Время: сегодня в 16:00" in r and "Донер из курицы  ×2\n5 780 ₸" in r
    g.finish("да")


def test_pizza_three_pieces_and_cola_keeps_quantity_and_cola():
    g = Guest()
    g("пицца 3 штуки и кола")
    r = g("1")
    assert g.cart() == {"Пицца «Маргарита»": 3, "Кока-Кола": 1}
    assert {menu.get(i).restaurant for i, _ in g.state.cart} == {"Taksim Fast Food"}
    assert "Пицца «Маргарита»  ×3\n8 070 ₸" in r and "*Итого: 9 020 ₸*" in r
    assert not ask_budget(r)
    g.finish("самовывоз", "как можно скорее, картой, нет", "да")


def test_exact_dish_and_quantity_is_ordered_without_budget_question():
    g = Guest()
    r = g("плов праздничный 2 порции, самовывоз")
    assert g.cart() == {"Плов праздничный": 2}
    assert not ask_budget(r) and "Под «" not in r
    assert g.state.status == "details"


def test_named_dish_survives_budget_and_people_change():
    g = Guest()
    g("хочу лагман сомян из AFSONA")
    g("нас трое, до 15000")
    assert "Лагман сомян" in g.cart()
    g("нет, нас четверо")
    assert "Лагман сомян" in g.cart() and g.state.people == 4


def test_guest_can_drop_named_dish():
    g = Guest()
    g("хочу плов праздничный и айран турецкий, двое")
    assert g.cart() == {"Плов праздничный": 2, "Айран турецкий": 2}
    g("не надо айран")
    assert g.cart() == {"Плов праздничный": 2}


# --- 2. Несколько подходящих блюд: варианты с номерами -------------------------------

def test_several_matches_are_numbered_and_chosen_by_number_or_name():
    g = Guest()
    r = g("хочу плов")
    lines = re.findall(r"^(\d) - (.+) - [\d ]+ ₸$", r, re.M)
    assert [n for n, _ in lines] == ["1", "2", "3", "4"]
    assert [label for label, _ in g.last.options][:2] == ["Плов чайханский, AFSONA · 3 390 ₸", "Плов, Afsona Family · 3 590 ₸"]
    assert g.last.whatsapp_text.count("1 - ") == 1                     # в WhatsApp номера не дублируются
    g("праздничный")
    assert g.state.want[0]["id"] == "MK301"
    h = Guest("h")
    h("хочу плов")
    h("2")
    assert h.state.want[0]["id"] == "MK445"


# --- 3. Блюда из двух ресторанов: один ресторан за раз -----------------------------

def test_two_restaurants_asks_where_to_start_and_remembers_second():
    g = Guest()
    r = g("плов из Afsona и чизкейк из NAN")
    assert "из одного ресторана за раз" in r and "С какого начать?" in r
    assert "1 - AFSONA: плов" in r and "2 - NAN Cakes&Bakes: чизкейк" in r
    assert g.state.cart == []
    g("2")                                                               # начинаем с NAN
    assert g.state.restaurant == "NAN Cakes&Bakes"
    g("ЧИЗКЕЙК МАЛИНА, NAN Cakes&Bakes")                                 # кнопка варианта
    g("1")                                                               # «Сколько порций?» — 1
    assert g.cart() == {"ЧИЗКЕЙК МАЛИНА": 1}
    r = g.finish("самовывоз", "как можно скорее, наличные, нет", "да")
    assert "Следующим заказом можно оформить: плов (AFSONA)" in r


# --- 4. Язык по всей фразе: NAN, Sarqyt, Afsona — названия -----------------------------

@pytest.mark.parametrize("text", ["плов из Afsona и торт из NAN", "хочу что-нибудь из Sarqyt", "манты из афсоны"])
def test_restaurant_names_are_not_kazakh_words(text):
    assert rules.parse(text).lang == "ru"


def test_kazakh_phrase_with_restaurant_name_is_still_kazakh():
    assert rules.parse("Sarqyt-тан бешбармак керек, екі адамға").lang == "kk"


def test_plov_from_afsona_and_cake_from_nan_answers_in_russian_about_both():
    g = Guest()
    r = g("плов из Afsona и торт из NAN")
    assert not has_kz_letters(r) and "Жиынтық" not in r
    assert "Торта в NAN Cakes&Bakes нет." in r                         # про торт не молчим, коротко
    assert re.search(r"^Есть [^\n]+ (?:по|от) [\d ]+ ₸\.$", r, re.M)
    assert "Плов чайханский, AFSONA" in r
    assert g.state.lang == "ru"


# --- 5. «один», «на одного», «для себя» — один человек -----------------------------------

@pytest.mark.parametrize("text", ["стол номер 5, до 5000, один", "хочу похудеть, один, 4000", "на одного до 4000",
                                  "для себя, до 3000", "я одна, до 5000", "один человек, 4000"])
def test_one_person_words(text):
    assert rules.parse(text).people == 1


@pytest.mark.parametrize("text", ["стол номер 5, до 5000, один", "хочу похудеть, один, 4000"])
def test_one_person_gets_set_without_asking_people_again(text):
    g = Guest()
    r = g(text)
    assert "Сколько вас" not in r
    assert "*Ваш набор*" in r and "На " not in r and g.state.people == 1
    g.finish("самовывоз", "как можно скорее, наличные, нет", "да")


def test_one_doner_is_quantity_not_people():
    p = rules.parse("один донер из курицы")
    assert p.people is None and p.items[0]["qty"] == 1


# --- 6. Аллергия: сразу предупреждаем, если ингредиент в названном блюде ---------------------

def test_fish_allergy_and_tom_yum_is_warned_and_fish_versions_not_offered():
    g = Guest()
    r = g("аллергия на рыбу, хочу том ям")
    assert "«Том-ям чикен», «Том-ям» указано: рыба" in r
    assert "указаны морепродукты" in r
    # «Том ям» — точное название блюда без рыбы в описании: берём, про морепродукты предупредили;
    # том-ямы с лососем не предлагаем
    picked = [menu.get(i["id"]) for i in g.state.want]
    assert "Сколько порций?" in r and [d.name for d in picked] == ["Том ям"] and "рыба" not in picked[0].mentions
    r = g("один")
    dish = menu.get(g.state.cart[0][0])
    assert "рыба" not in dish.mentions
    assert "! Аллергия (рыба): полного состава нет" in r
    g.finish("самовывоз", "как можно скорее, наличные, нет", "да")


def test_allergy_after_choice_removes_dish_and_says_why():
    g = Guest()
    g("хочу жареный рис с курицей из Wok Point, двое")
    assert "Жареный рис с курицей" in g.cart()
    r = g("у меня аллергия на яйца")
    # аллергию назвали после выбора: блюдо не выбрасываем молча, а спрашиваем (CLAUDE.md, правка 29.12)
    assert "В описании «Жареный рис с курицей» указано: яйцо, а у вас аллергия на яйца. Точно добавить?" in r
    r = g("без него")
    assert "Хорошо, «Жареный рис с курицей» не добавляю." in r and "Жареный рис с курицей" not in g.cart()


# --- 7. Чего нет в ресторане: говорим и предлагаем замену из базы ----------------------------

def test_tea_in_afsona_is_missing_and_replaced_from_afsona_drinks():
    g = Guest()
    r = g("хочу плов и чай в AFSONA")
    # CLAUDE.md §9, проверка 28.12: две короткие строки вместо списка
    assert "Чая в AFSONA нет.\nЕсть компот и айс-ти по 1 090 ₸." in r
    prices = {d.price for d in menu.all_dishes() if d.restaurant == "AFSONA" and d.course == "напиток"
              and re.match(r"(компот|айс-ти)", d.name.lower())}
    assert min(prices) == 1090                                        # цена из базы, не из головы
    r = g("1")                                                           # плов чайханский
    assert "Сколько порций?" in r
    g("2")
    assert g.cart() == {"Плов чайханский": 2}
    g("и айс-ти ягодный 2 шт")                                           # замену добавляем из того же ресторана
    assert g.cart() == {"Плов чайханский": 2, "Айс-ти ягодный": 2}


def test_pizza_in_sarqyt_is_honest_no_with_real_pizza():
    g = Guest()
    r = g("Хочу пиццу с ананасами из Sarqyt")
    assert "В меню Sarqyt такого нет: «пиццу с ананасами»" in r
    assert "Пицца «Маргарита», Wok Point - 2 690 ₸" in r
    assert g.state.restaurant is None                                   # Sarqyt был нужен только для пиццы


# --- 8. Выбор ресторана объясняем; без кухни не всегда Taksim, два разных ресторана -------------

def test_without_cuisine_two_different_restaurants_and_not_always_taksim():
    first = set()
    for n in range(12):
        g = Guest(f"guest-{n}")
        r = g("нас двое, до 8000")
        main = menu.get(g.state.cart[0][0]).restaurant
        first.add(main)
        assert r.startswith(f"Кухню вы не назвали: советую {main}, второй вариант внизу.")
        alt = re.search(r"Ещё вариант: (.+?) \(", r).group(1)
        assert alt != main
    assert len(first) >= 3 and first != {"Taksim Fast Food"}


def test_same_guest_keeps_restaurant_when_set_is_rebuilt():
    g = Guest("stable")
    g("нас двое, до 8000")
    before = menu.get(g.state.cart[0][0]).restaurant
    g("без острого")
    assert menu.get(g.state.cart[0][0]).restaurant == before


@pytest.mark.parametrize("text, reason", [
    ("азиатское, нас двое, до 7000", "Советую Wok Point: это ваша кухня"),
    ("нас двое, до 9000, Sarqyt", "Собрал в Sarqyt, как вы просили."),
    ("детское меню, нас трое, до 9000", ": здесь есть детское меню."),
    ("хочу лагман сомян из AFSONA, двое, до 12000", "Советую AFSONA: здесь есть то, что вы назвали."),
])
def test_every_proposal_explains_restaurant(text, reason):
    r = Guest()(text)
    assert "Под «" not in r, r
    why, receipt = r.split("\n\n")[:2]
    assert reason in why and receipt.startswith("*Ваш набор*")      # одна фраза до чека


# --- Проверка 28.12 (CLAUDE.md §9): ближайшее время, точное название, короткая замена -----

AT_1850 = datetime(2026, 12, 28, 18, 50, tzinfo=hours.TZ)


def test_pickup_at_1900_asked_at_1850_names_1950():
    g = Guest(at=AT_1850)
    r = g("донер из курицы 2 шт, самовывоз к 19:00")
    assert "сегодня в 19:50" in r                                     # не просто отказ, а реальное время
    assert r.count("60 минут") == 1                                   # одна причина, без повтора
    assert g.cart() == {"Донер из курицы": 2}


def test_deliver_in_10_minutes_names_nearest_time():
    g = Guest(at=AT_1850)
    r = g("привезите через 10 минут")
    assert "Ближайшее реальное время: сегодня в 19:50" in r
    assert g.state.time and datetime.fromisoformat(g.state.time).strftime("%H:%M") == "19:50"


def test_deliver_in_10_minutes_during_details_names_nearest_time():
    g = Guest(at=AT_1850)
    g("донер из курицы 2 шт")
    g("доставка")
    r = g("привезите через 10 минут")
    assert "сегодня в 19:50" in r


def test_exact_dish_name_is_taken_without_choice():
    g = Guest()
    r = g("донер из курицы")
    assert "Какое выбрать?" not in r and "Сэндвич-донер" not in r
    assert g.state.want[0].get("id") == next(d.id for d in menu.all_dishes() if d.name == "Донер из курицы")


def test_one_word_is_a_kind_not_a_name():
    r = Guest()("хочу плов")                                          # «Плов» есть, но и других пловов много
    assert "Какое выбрать?" in r


def test_tea_note_is_two_short_lines():
    r = Guest()("хочу плов и чай в AFSONA")
    lines = r.split("\n")
    i = lines.index("Чая в AFSONA нет.")
    assert lines[i + 1] == "Есть компот и айс-ти по 1 090 ₸."
    assert "Traveler's Coffee" not in r and "Вместо этого" not in r


def test_kazakh_side_missing_is_short_too():
    r = Guest()("AFSONA палау және шай керек")
    assert "AFSONA мейрамханасында" in r and "жоқ" in r
