"""Кнопки под набором в два шага, оплата только картой, отмена и изменение заказа (CLAUDE.md 5.1, 7.9)."""

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, orders, panel, storage, userqueue  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402

AT = datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ)
CASE = "Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸"
KK = "маган еки адамга бирдене керек, бес мын тенгеге дейин, ащы емес"
PASSWORD = "test-panel-password-123"
H = {"X-Panel": "1"}


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://demo.example")
    monkeypatch.setenv("PANEL_PASSWORD", PASSWORD)
    monkeypatch.setattr(hours, "now", lambda: AT)
    monkeypatch.setattr(userqueue, "_lines", {})
    panel.fails.clear()


class Guest:
    def __init__(self, user="guest"):
        self.user, self.n, self.last = user, 0, None

    def __call__(self, text):
        self.n += 1
        self.last = engine.handle_reply(IncomingMessage("test", f"{self.user}-{self.n}", self.user, text), at=AT)
        return self.last.text

    @property
    def labels(self):
        return [label for label, _ in self.last.options]

    @property
    def state(self):
        return DialogState.from_dict(storage.load_state(self.user))


def ordered(user="guest", first=CASE) -> Guest:
    g = Guest(user)
    g(first)
    g("самовывоз")
    g("как можно скорее, нет")
    g("да")
    assert g.state.status == "done", g.last.text
    return g


def notices(user="guest") -> list[str]:
    return [n.text for n in orders.take_pending(user)]


def manager() -> TestClient:
    c = TestClient(app)
    assert c.post("/api/panel/login", json={"password": PASSWORD}, headers=H).status_code == 200
    return c


# --- а) кнопки под набором в два шага ------------------------------------------------------

def test_set_shows_only_fits_and_change():
    g = Guest()
    g(CASE)
    assert g.labels == ["Подходит", "Поменять"]


def test_fits_then_delivery_or_pickup():
    g = Guest()
    g(CASE)
    r = g("подходит")
    assert r == "Доставка или самовывоз?" and g.labels == ["Доставка", "Самовывоз"]
    g("самовывоз")
    assert g.state.status == "details"


def test_change_then_cheaper_fuller_replace():
    g = Guest()
    g(CASE)
    r = g("поменять")
    assert "Что поменять?" in r and g.labels[:3] == ["Дешевле", "Сытнее", "Заменить блюдо"]
    assert "Доставка" not in g.labels                 # доставку и состав в одном списке не смешиваем
    g("дешевле")
    assert g.state.status == "proposed" and g.labels == ["Подходит", "Поменять"]


@pytest.mark.parametrize("word", ["доставка", "самовывоз"])
def test_typed_method_works_right_away(word):
    g = Guest()
    g(CASE)
    g(word)
    assert g.state.status == "details" and g.state.method == ("delivery" if word == "доставка" else "pickup")


def test_typed_cheaper_works_right_away():
    g = Guest()
    g(CASE)
    r = g("дешевле")
    assert "Дешевле на" in r


def test_no_means_change():
    g = Guest()
    g(CASE)
    g("нет")
    assert g.state.set_step == "change" and "Дешевле" in g.labels


def test_digits_follow_the_step():
    g = Guest()
    g(CASE)
    g("2")                                            # «Поменять»
    assert "Сытнее" in g.labels
    g = Guest("g2")
    g(CASE)
    g("1")                                            # «Подходит»
    g("2")                                            # «Самовывоз»
    assert g.state.method == "pickup"


def test_kazakh_two_steps():
    g = Guest()
    g(KK)
    assert g.labels == ["Ұнайды", "Өзгерту"]
    g("өзгерту")
    assert g.labels[:3] == ["Арзанырақ", "Тоқырақ", "Тағамды ауыстыру"] and g.state.lang == "kk"
    g = Guest("g2")
    g(KK)
    g("ұнайды")
    assert g.labels == ["Жеткізу", "Өзім алып кетемін"]


# --- б) оплата только картой ---------------------------------------------------------------

def test_payment_is_never_asked():
    g = Guest()
    g(CASE)
    r = g("доставка")
    if "Добавить " in r:
        r = g("нет")                     # допродажа отдельным сообщением, потом адрес
    assert "наличные" not in r and "Оплата картой (имитация)." in r
    assert not {"Наличные", "Карта"} & set(g.labels)


def test_cash_answer_says_card_only_and_order_is_card():
    g = Guest()
    g(CASE)
    g("самовывоз")
    r = g("как можно скорее, наличными, нет")
    assert r.startswith("Оплата только картой (имитация): наличные курьер не принимает.")
    assert "Оплата: карта (имитация)" in r
    g("да")
    order = storage.get_order(g.state.order_id)
    assert order["payment"] == "card" and orders.get(g.state.order_id)["payment"] == "card"


def test_cash_question_kazakh():
    g = Guest()
    g(KK)
    g("ұнайды")
    g("өзім алып кетемін")
    r = g("тезірек, қолма-қол")
    assert "Төлем тек картамен (имитация)" in r and "Төлем: карта (имитация)" in r


def test_old_state_without_payment_still_orders_by_card():
    g = Guest()
    g(CASE)
    g("самовывоз")
    data = storage.load_state("guest")
    data["payment"] = None                            # диалог, начатый до 28.12
    storage.save_state("guest", data)
    g("как можно скорее, нет")
    g("да")
    assert storage.get_order(g.state.order_id)["payment"] == "card"


# --- в) отмена ----------------------------------------------------------------------------

def test_cancel_new_order_asks_first_then_cancels():
    g = ordered()
    oid = g.state.order_id
    r = g("отмени заказ")
    assert r == f"Точно отменить заказ №{oid:04d}?" and g.labels == ["Да, отменить", "Нет, оставить"]
    assert orders.get(oid)["status"] == "new"         # без «да» ничего не отменяем
    r = g("да, отменить")
    assert "отменён" in r and orders.get(oid)["status"] == "cancelled"
    assert "Похоже, я отвечаю то же самое" not in r


def test_cancel_by_button_digit():
    g = ordered()
    g("отменить заказ")
    g("1")
    assert orders.get(g.state.order_id)["status"] == "cancelled"


def test_cancel_no_keeps_order():
    g = ordered()
    g("отмени заказ")
    r = g("нет, оставить")
    assert "остаётся" in r and orders.get(g.state.order_id)["status"] == "new"


def test_cancel_question_then_something_else_is_not_cancel():
    g = ordered()
    g("отмени заказ")
    g("спасибо")
    assert orders.get(g.state.order_id)["status"] == "new" and g.state.cancel_pending is None


def test_cancel_accepted_goes_to_manager():
    g = ordered()
    oid = g.state.order_id
    orders.advance(oid, "accepted")
    r = g("отмени заказ")
    assert "уже принят" in r and "менеджеру" in r
    assert orders.get(oid)["status"] == "accepted" and orders.get(oid)["cancel_req"]
    r = g("отмените мой заказ")
    assert "уже у менеджера" in r
    card = manager().get("/api/panel/orders").json()["orders"][0]
    assert card["cancel_requested"] is True


def test_manager_approves_cancel_request():
    g = ordered()
    oid = g.state.order_id
    orders.advance(oid, "accepted")
    g("отмени заказ")
    notices()
    orders.advance(oid, "rejected", reason="по просьбе гостя")
    assert notices() == [f"Заказ №{oid:04d} отменён по вашей просьбе."]


def test_manager_keeps_order_after_request():
    g = ordered()
    oid = g.state.order_id
    orders.advance(oid, "accepted")
    g("отмени заказ")
    notices()
    c = manager()
    r = c.post(f"/api/panel/orders/{oid}/keep", headers=H)
    assert r.status_code == 200 and r.json()["order"]["cancel_requested"] is False
    assert "отменить не получилось" in notices()[0]
    assert c.post(f"/api/panel/orders/{oid}/keep", headers=H).status_code == 409
    assert c.post(f"/api/panel/orders/{oid}/keep").status_code in (400, 403)      # без заголовка панели


def test_paid_order_moving_on_declines_request():
    g = ordered()
    oid = g.state.order_id
    token = orders.advance(oid, "accepted")["pay_token"]
    orders.pay(token)
    g("отмени заказ")
    notices()
    row = orders.advance(oid, "cooking")
    assert row["cancel_req"] is None
    texts = notices()
    assert "отменить не получилось" in texts[0] and "готовится" in texts[1]


def test_cooking_order_cannot_be_cancelled():
    g = ordered()
    oid = g.state.order_id
    orders.pay(orders.advance(oid, "accepted")["pay_token"])
    orders.advance(oid, "cooking")
    r = g("отмени заказ")
    assert "уже готовится" in r and "оператор" in r and g.labels == ["Оператор"]
    assert orders.get(oid)["status"] == "cooking"


def test_cancel_twice_says_no_active_order():
    g = ordered()
    g("отмени заказ")
    g("да")
    r = g("отмени заказ")
    assert "Активного заказа нет" in r


def test_cancel_draft_before_confirmation():
    g = Guest()
    g(CASE)
    g("самовывоз")
    r = g("отмени заказ")
    assert "не оформляю" in r and g.state.status == "new" and not g.state.cart


def test_other_guest_cannot_cancel():
    g = ordered()
    assert orders.cancel(g.state.order_id, "someone-else") is False
    assert orders.request_cancel(g.state.order_id, "someone-else") is False
    assert orders.get(g.state.order_id)["status"] == "new"


def test_kazakh_cancel():
    g = ordered(first=KK)
    oid = g.state.order_id
    r = g("тапсырыстан бас тарту")
    assert r == f"№{oid:04d} тапсырыстан шынымен бас тартасыз ба?"
    assert g.labels == ["Иә, бас тартамын", "Жоқ, қалсын"]
    r = g("иә, бас тартамын")
    assert "жойылды" in r and orders.get(oid)["status"] == "cancelled"


def test_cancelled_order_out_of_stats_and_labelled():
    g = ordered()
    g("отмени заказ")
    g("да")
    c = manager()
    assert c.get("/api/panel/stats").json()["orders"] == 0
    card = c.get("/api/panel/orders").json()["orders"][0]
    assert card["label"] == "Отменён" and card["next"] == []


def test_old_runtime_db_gets_cancel_column(tmp_path, monkeypatch):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE order_flow (order_id INTEGER PRIMARY KEY, user_id TEXT, channel TEXT, restaurant TEXT, "
                "method TEXT, payment TEXT, ready_at TEXT, created_at TEXT, status TEXT NOT NULL, fee INTEGER, "
                "reason TEXT, pay_token TEXT UNIQUE, paid_at TEXT, updated_at TEXT, history TEXT, rating INTEGER, "
                "comment TEXT, rated_at TEXT)")
    con.commit()
    con.close()
    monkeypatch.setattr(storage, "DB", db)
    assert orders.get(1) is None
    with orders._db() as c:
        assert "cancel_req" in {r[1] for r in c.execute("PRAGMA table_info(order_flow)")}


# --- в) изменение заказа ------------------------------------------------------------------

def test_change_new_order_returns_cart_and_confirms_again():
    g = ordered()
    oid, cart = g.state.order_id, g.state.cart
    r = g("изменить заказ")
    assert f"Заказ №{oid:04d} отменил, чтобы его изменить." in r and "*Ваш набор*" in r
    assert orders.get(oid)["status"] == "cancelled"
    assert g.state.status == "proposed" and g.state.cart == cart and g.state.order_id is None
    assert g.labels[:3] == ["Дешевле", "Сытнее", "Заменить блюдо"]
    g("дешевле")
    g("самовывоз")                                    # время уже известно: сразу итог
    assert g.state.status == "confirm"
    g("да")
    assert g.state.status == "done" and g.state.order_id != oid
    assert orders.get(g.state.order_id)["status"] == "new"


def test_change_accepted_order_is_not_possible_alone():
    g = ordered()
    oid = g.state.order_id
    orders.advance(oid, "accepted")
    r = g("изменить заказ")
    assert "уже принят" in r and g.labels == ["Отменить заказ", "Оператор"]
    assert orders.get(oid)["status"] == "accepted" and g.state.status == "done"


def test_kazakh_change():
    g = ordered(first=KK)
    oid = g.state.order_id
    r = g("тапсырысты өзгерту")
    assert f"№{oid:04d} тапсырысты өзгерту үшін оны жойдым." in r and g.state.status == "proposed"
