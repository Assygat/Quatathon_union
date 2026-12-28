"""Медицинские столы и длинные сообщения (CLAUDE.md 7.1 и §9): справочник diets/, вопрос о номере стола,
разные ограничения у разных людей, одинаковый ответ подряд запрещён."""

import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import diets, engine, hours, menu, planner, storage  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.state import DialogState  # noqa: E402
from app.templates import t  # noqa: E402
from app.text import norm  # noqa: E402

AT = datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ)
LONG = ("Привет, у меня есть аллергия на орех, а у второго гастрит, ему какой-то там стол. Лимит 40 тысяч, "
        "из горячих 5 блюд, салатика 2. Сколько денег остаётся? Ну, цомьян давай 5 штук. Салат цезарь и "
        "гнездо глухаря. И есть у вас салат огурчики, помидоры?")


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")


class Guest:
    def __init__(self, user="guest"):
        self.user, self.n, self.last = user, 0, None

    def __call__(self, text: str) -> str:
        self.n += 1
        self.last = engine.handle_reply(IncomingMessage("test", f"{self.user}-{self.n}", self.user, text), at=AT)
        return self.last.text

    @property
    def state(self) -> DialogState:
        return DialogState.from_dict(storage.load_state(self.user))

    def dishes(self):
        return [(menu.get(i), q) for i, q in self.state.cart]

    def labels(self):
        return [label for label, _ in self.last.options]


# --- справочник ----------------------------------------------------------------

def test_reference_covers_every_dish_and_ten_tables():
    assert len(diets.info()["diets"]) == 10
    assert all(diets.verdict(d.id, 5) in ("avoid", "ask", "likely") for d in menu.all_dishes())
    assert diets.verdict("MK068", 5) == "avoid" and "жареное" in diets.because("MK068", 5)   # Сомян из вока


@pytest.mark.parametrize("text, table", [
    ("стол 5", 5), ("стол №5", 5), ("стол номер 5", 5), ("5 стол", 5), ("пятый стол", 5), ("5 диета", 5),
    ("диета 5", 5), ("стол 5 диеты короче", 5), ("бесінші үстел", 5), ("бесинши устел", 5), ("9-й стол", 9),
    ("у второго стол", None), ("общий стол на 5", None), ("нас 5, создай общий стол", None), ("стол 11", None),
])
def test_table_number_is_read_in_many_forms(text, table):
    assert diets.parse_table(norm(text)) == table


def test_planner_never_offers_avoid_and_puts_likely_first():
    for r in ("NAN Cakes&Bakes", "Sarqyt", "AFSONA"):
        p = planner.plan(r, 2, 20000, diet=(5,))
        assert p is not None
        assert all(diets.verdict(d.id, 5) != "avoid" for d in p.dishes()), r
    found = menu.search(restaurant="Sarqyt", courses={"основное"}, diet=(5,))
    ranks = [diets.rank(d.id, (5,)) for d in found]
    assert ranks == sorted(ranks) and ranks[0][0] == 0           # сначала likely, потом ask


# --- гость называет только номер стола -----------------------------------------

def test_table_only_number_bot_knows_what_to_remove():
    g = Guest()
    r = g("стол 5, до 5000, один")
    assert "✕ Стол №5: убрал острое, жареное" in r
    assert "Я не врач" in r and "безопасно" not in r.lower() and "вам можно" not in r.lower()
    assert g.dishes() and all(diets.verdict(d.id, 5) != "avoid" for d, _ in g.dishes())
    assert g.state.restaurant is None and g.dishes()[0][0].restaurant in ("NAN Cakes&Bakes", "Sarqyt", "AFSONA",
                                                                          "Afsona Family", "Traveler's Coffee")


def test_ask_dishes_are_marked_for_kitchen():
    g = Guest()
    r = g("5 диета, нас двое, 8000")
    asks = [d for d, _ in g.dishes() if diets.verdict(d.id, 5) == "ask"]
    if asks:
        assert "! Как готовят, уточнит кухня:" in r


def test_table_9_no_upsell_and_no_sweet():
    g = Guest()
    g("стол 9, нас двое, 10000, казахская кухня")
    assert g.state.upsell_declined
    assert all(diets.verdict(d.id, 9) != "avoid" for d, _ in g.dishes())


def test_few_suitable_dishes_said_honestly():
    g = Guest()
    r = g("стол 5, из Wok Point, один, 5000")
    assert "NAN Cakes&Bakes и Sarqyt" in r


# --- болезнь без номера: один вопрос, номер не выбираем ---------------------------

def test_illness_without_number_asks_once_with_buttons():
    g = Guest()
    r = g("у меня гастрит")
    assert r == t("ru", "ask_table", who="")
    assert g.labels() == ["№1", "№2", "№5", "Не знаю"]
    assert g.state.diet_table is None              # бот сам номер не назначил


def test_dont_know_gives_soft_dishes_and_doctor_note():
    g = Guest()
    g("у меня язва")
    r = g("не знаю")
    assert "Номер стола назначает врач" in r
    g("нас двое, 12000")
    for d, _ in g.dishes():
        assert diets.verdict(d.id, 1) == "likely" and diets.verdict(d.id, 5) == "likely", d.name


def test_button_number_picks_table():
    g = Guest()
    g("печень болит, нас двое, 10000")
    g("3")                                         # третья кнопка: №5
    assert g.state.diet_table == 5


def test_typed_table_number_answers_question():
    g = Guest()
    g("у мамы гастрит")
    g("5")
    assert g.state.diet_table == 5


# --- длинное сообщение из §9, целиком -----------------------------------------------

def test_long_message_from_section_9_whole_dialog():
    g = Guest()
    r1 = g(LONG)
    st = g.state
    assert st.allergens == ["орехи"]                                     # аллергию запомнил
    assert st.budget == 40000                                            # бюджет понял
    assert ("Сомян", 5) in [(d.name, q) for d, q in g.dishes()]          # «цомьян» → Сомян, 5 штук
    assert "Сомян  ×5\n15 950 ₸" in r1
    assert "Осталось из бюджета: 24 050 ₸" in r1                        # остаток посчитал код
    assert "Салат «Цезарь», Taksim Fast Food - 2 190 ₸" in r1           # цезарь честно в другом ресторане
    assert "Такого нет ни в одном нашем ресторане: «гнездо глухаря»" in r1
    assert "Салат чобан, Taksim Fast Food - 1 690 ₸" in r1              # замена с огурцами и помидорами
    assert "! «Сомян»: жареное" in r1                                    # стол ещё не назван, но вок — жареное
    assert r1.rstrip().endswith(t("ru", "ask_table", who=t("ru", "who_q_other")))   # номер стола спросил
    assert g.labels() == ["№1", "№2", "№5", "Не знаю"]
    assert "не врач" in r1.lower() and "вам можно" not in r1.lower() and "безопасно" not in r1.lower()

    r2 = g("стол 5 диеты короче")
    assert r2 != r1                                                       # тот же ответ дважды — запрещено
    assert g.state.diet_table == 5 and g.state.allergens == ["орехи"]    # одна тема не отменяет другую
    assert "✓ Учёл каждого: у вас аллергия (орехи); у второго гостя стол №5" in r2
    assert "Сомян  ×5\n15 950 ₸\nдля вас" in r2                          # подписано, для кого
    assert "! «Сомян»: жареное, для стола №5 не подходит" in r2
    assert "больше в NAN Cakes&Bakes и Sarqyt" in r2
    assert "Осталось из бюджета: 24 050 ₸" in r2


def test_who_is_who_parsed_from_one_message():
    g = Guest()
    g("у меня аллергия на орехи, а у жены стол 5, нас двое, 15000")
    st = g.state
    assert st.who == {"allergens": "self", "diet": "other"}
    assert st.people == 2 and st.diet_table == 5
    for d, _ in g.dishes():                         # подобранное само подходит всем
        assert diets.verdict(d.id, 5) != "avoid" and "орехи" not in d.mentions


def test_same_reply_twice_is_never_sent():
    g = Guest()
    first = g("что-то непонятное абв")
    second = g("что-то непонятное абв")
    assert first != second
