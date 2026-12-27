"""Ошибки из прогона 30 придуманных разговоров (27.12): каждая закрыта диалогом целиком, без ИИ."""

import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, menu, planner, rules, storage  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.state import DialogState  # noqa: E402

AT = datetime(2026, 12, 28, 12, 0, tzinfo=hours.TZ)


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")


class Guest:
    def __init__(self, user="guest", at=AT):
        self.user, self.at, self.n = user, at, 0

    def __call__(self, text: str) -> str:
        self.n += 1
        return engine.handle_reply(IncomingMessage("test", f"{self.user}-{self.n}", self.user, text), at=self.at).text

    @property
    def state(self) -> DialogState:
        return DialogState.from_dict(storage.load_state(self.user))

    def dishes(self) -> list:
        return [(menu.get(i), q) for i, q in self.state.cart]


# --- «Сәлеметсіз бе» — приветствие, а не «без мяса» -------------------------------------------

def test_kazakh_greeting_is_not_vegetarian():
    assert rules.parse("Сәлеметсіз бе! Бешбармак бар ма?").vegetarian is False
    assert rules.parse("етсіз тағам бар ма").vegetarian is True       # «без мяса» отдельным словом — да
    g = Guest()
    r = g("Сәлеметсіз бе! Бешбармак бар ма?")
    assert "вегетариан" not in r.lower() and "ұсынбаймын" not in r
    assert "Бешбармак из конины" in r                                  # показали настоящие варианты
    g("3 адам")
    assert not g.state.vegetarian
    assert any("Бешбармак" in d.name and q == 3 for d, q in g.dishes())


# --- «тысяч 5»: бюджет после слова ------------------------------------------------------------

def test_budget_word_before_number():
    assert rules.parse("я один, тысяч 5").budget == 5000
    assert rules.parse("мың 10 керек").budget == 10000
    g = Guest()
    r = g("привет, что посоветуете на обед? я один, тысяч 5")
    assert "на какую сумму" not in r.lower()
    assert g.state.budget == 5000 and g.state.people == 1
    assert sum(d.price * q for d, q in g.dishes()) <= 5000


# --- «2 порции» после набора: это число людей, а не адрес -------------------------------------

def test_two_portions_after_proposal_rebuilds_for_two():
    g = Guest()
    g("азиатское, до 8000")
    g("1")
    assert g.state.people == 1
    r = g("2 порции")
    assert g.state.people == 2 and "Набор на 2 чел." in r
    assert g.state.address is None


def test_portions_for_named_dish_set_quantity():
    g = Guest()
    g("хочу Плов чайханский")
    g("2 порции")
    assert [(d.name, q) for d, q in g.dishes()] == [("Плов чайханский", 2)]


# --- «1» после «Собрать набор? Сколько вас» — это один человек --------------------------------

def test_one_after_blocked_dish_means_one_person():
    g = Guest()
    r = g("у меня аллергия на молочное, хочу пиццу")
    assert "и ещё" in r                       # длинный список не вываливаем целиком
    assert r.split(" и ещё")[0].count("», «") <= 3     # не больше четырёх названий
    r = g("1")
    assert g.state.people == 1
    assert "сколько вас" not in r.lower()


# --- нет нигде: предлагаем похожее из базы ----------------------------------------------------

@pytest.mark.parametrize("text, similar", [("хочу шаурму", "донер"), ("хочу суши", "ролл")])
def test_missing_everywhere_offers_similar(text, similar):
    r = Guest()(text)
    assert "нет ни в одном" in r
    assert "Есть похожее" in r and similar in r.lower()


# --- круассаны не теряются ---------------------------------------------------------------------

def test_latte_and_croissants_both_kept():
    g = Guest()
    r = g("2 латте и 2 круассана в Traveler's Coffee")
    assert "Круассан с миндалем" in r
    r = g("Круассан с миндалем")
    assert "Латте S" in r                     # теперь выбор латте
    g("Латте S")
    assert sorted((d.name, q) for d, q in g.dishes()) == [("Круассан с миндалем", 2), ("Латте S", 2)]


# --- завтрак — это раздел меню ----------------------------------------------------------------

def test_breakfast_offers_breakfast_dishes():
    r = Guest()("завтрак на двоих в NAN")
    assert "КЛАССИЧЕСКИЙ ОМЛЕТ" in r or "МЕНЕМЕН" in r
    assert "БРИОШЬ" not in r


# --- «бургеры на троих»: каждому по бургеру, детское не первым --------------------------------

def test_burgers_for_three_each_gets_one_and_kids_dish_not_first():
    g = Guest()
    r = g("нам на троих бургеры, до 12 000")
    assert not r.split("\n")[1].startswith("1 - Детский")
    g("доставка")
    burgers = [(d, q) for d, q in g.dishes() if "бургер" in d.name.lower()]
    assert burgers and burgers[0][1] == 3 and "Детский" not in burgers[0][0].name
    assert sum(d.price * q for d, q in g.dishes()) <= 12000


def test_each_portion_shrinks_to_budget():
    """Каждому по блюду не влезает: берём сколько влезает, набор всё равно в бюджете."""
    pilaf = next(d for d in menu.all_dishes() if d.name == "Плов праздничный")
    p = planner.plan("AFSONA", 4, 14000, must=((pilaf.id, 4, True),))
    assert p.total <= 14000 and 1 <= dict((d.id, q) for d, q in p.lines).get(pilaf.id, 0) < 4


# --- Sarqyt без кухни: не четыре одинаковых пиде ----------------------------------------------

def test_sarqyt_by_name_gives_variety():
    g = Guest()
    g("сарқыттан бір нәрсе алайық, 4 адам, 15 мың")
    lines = g.dishes()
    assert len(lines) >= 3 and max(q for _, q in lines) <= 2
    assert sum(d.price * q for d, q in lines) <= 15000


# --- «есть что-нибудь острое?» — острое в наборе правда есть ----------------------------------

@pytest.mark.parametrize("user", [f"hot{n}" for n in range(6)])
def test_spicy_request_gets_spicy_dishes(user):
    g = Guest(user)
    r = g("Привет! Есть что-нибудь острое? Нас трое, до 9000")
    assert g.state.want_spicy
    assert any(d.spicy for d, _ in g.dishes()), r


def test_spicy_allowed_is_not_spicy_wanted():
    assert rules.parse("острое можно").want_spicy is False
    assert rules.parse("хочу острое").want_spicy is True
    assert rules.parse("ащы тағам керек").want_spicy is True


# --- вопрос о доставке без заказа --------------------------------------------------------------

@pytest.mark.parametrize("text", ["сколько стоит доставка за город?", "до скольки работает доставка?",
                                  "доставка бесплатная?"])
def test_delivery_question_answered(text):
    r = Guest()(text)
    assert "7 000 ₸" in r and "15 000 ₸" in r and "от 600 ₸" in r
    assert "10:00" in r and "24:00" in r and "60 минут" in r
    assert "Здравствуйте" not in r


def test_delivery_question_mid_order_keeps_cart():
    g = Guest()
    g("азиатское, двое, до 8000")
    cart = g.state.cart
    r = g("а сколько стоит доставка?")
    assert "7 000 ₸" in r and "Доставка или самовывоз?" in r
    assert g.state.cart == cart and g.state.status == "proposed"
