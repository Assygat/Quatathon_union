"""Панель менеджера, статусы заказа, уведомления гостю, оценка (CLAUDE.md 7.8)."""

import json
import re
import sys
import threading
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, menu, orders, panel, storage, table, userqueue  # noqa: E402
from app.channels import meta  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402

AT = datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ)
BASE = "https://demo.example"
PASSWORD = "test-panel-password-123"
H = {"X-Panel": "1"}


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE)
    monkeypatch.setenv("PANEL_PASSWORD", PASSWORD)
    monkeypatch.setattr(hours, "now", lambda: AT)
    monkeypatch.setattr(userqueue, "_lines", {})
    panel.fails.clear()


class Guest:
    def __init__(self, user="guest", channel="test"):
        self.user, self.channel, self.n, self.last = user, channel, 0, None

    def __call__(self, text):
        self.n += 1
        self.last = engine.handle_reply(IncomingMessage(self.channel, f"{self.user}-{self.n}", self.user, text), at=AT)
        return self.last.text

    @property
    def state(self):
        return DialogState.from_dict(storage.load_state(self.user))


def delivery_order(user="guest", pay="картой", channel="test") -> int:
    g = Guest(user, channel)
    g("донер из курицы 1 шт")
    g("доставка")
    g("нет")
    g(f"по городу, ул. Тестовая 5, как можно скорее, {pay}")
    g("пропустить")                       # «Для курьера: квартира, подъезд, этаж, домофон?»
    g("да")
    assert g.state.status == "done"
    return g.state.order_id


def old_cash(order_id: int) -> int:
    """Заказ с наличными, как до 28.12: такие старые заказы панель должна вести до конца."""
    with storage._connect() as con:
        payload = json.loads(con.execute("SELECT payload FROM orders WHERE id = ?", (order_id,)).fetchone()[0])
        payload["payment"] = "cash"
        con.execute("UPDATE orders SET payload = ? WHERE id = ?", (json.dumps(payload, ensure_ascii=False), order_id))
    with orders._db() as con:
        con.execute("UPDATE order_flow SET payment = 'cash' WHERE order_id = ?", (order_id,))
    return order_id


def pickup_order(user="guest2", text="донер из курицы 1 шт", pay="наличные") -> int:
    g = Guest(user)
    g(text)
    g("самовывоз")
    g("как можно скорее, нет")
    g("да")
    assert g.state.status == "done", g.last.text
    return old_cash(g.state.order_id) if pay == "наличные" else g.state.order_id


def client(login=True) -> TestClient:
    c = TestClient(app)
    if login:
        r = c.post("/api/panel/login", json={"password": PASSWORD}, headers=H)
        assert r.status_code == 200
    return c


# --- вход ---------------------------------------------------------------------------------

def test_empty_password_turns_panel_off(monkeypatch):
    monkeypatch.setenv("PANEL_PASSWORD", "")
    c = TestClient(app)
    assert c.get("/panel").status_code == 404
    assert c.get("/api/panel/orders").status_code == 404
    assert c.post("/api/panel/login", json={"password": ""}, headers=H).status_code == 404


def test_without_login_panel_is_closed():
    delivery_order()
    c = client(login=False)
    assert c.get("/panel").status_code == 200                 # страница входа открывается
    assert c.get("/api/panel/orders").status_code == 401       # а заказы нет
    assert c.get("/api/panel/stats").status_code == 401
    assert c.post("/api/panel/orders/1", json={"to": "accepted"}, headers=H).status_code == 401


def test_wrong_password_attempts_are_limited():
    c = client(login=False)
    for _ in range(panel.PER_IP_FAILS):
        assert c.post("/api/panel/login", json={"password": "nope"}, headers=H).status_code == 401
    r = c.post("/api/panel/login", json={"password": PASSWORD}, headers=H)
    assert r.status_code == 429                               # даже верный пароль: подождите


def test_forged_or_expired_session_is_rejected():
    good = panel.make_session(PASSWORD)
    assert panel.valid_session(good, PASSWORD)
    assert not panel.valid_session(good, "other-password")    # сменили пароль — входы недействительны
    assert not panel.valid_session(good[:-1] + ("0" if good[-1] != "0" else "1"), PASSWORD)
    assert not panel.valid_session(panel.make_session(PASSWORD, now=0), PASSWORD)
    assert not panel.valid_session("garbage", PASSWORD)


def test_change_needs_panel_header():
    oid = delivery_order()
    c = client()
    assert c.post(f"/api/panel/orders/{oid}", json={"to": "rejected", "reason": "x"}).status_code == 403


# --- заказы в панели ----------------------------------------------------------------------

def test_confirmed_order_appears_as_new_with_everything_manager_needs():
    oid = delivery_order()
    data = client().get("/api/panel/orders").json()["orders"]
    o = next(x for x in data if x["id"] == oid)
    assert o["status"] == "new" and o["restaurant"] == "Taksim Fast Food"
    assert o["items"] == [{"name": "Донер из курицы", "qty": 1, "sum": 2890}] and o["total"] == 2890
    assert o["address"] == "ул. Тестовая 5" and o["method"] == "Доставка" and o["payment"] == "Карта (имитация)"
    assert o["needs_fee"] and [n["to"] for n in o["next"]] == ["accepted", "rejected"]
    assert "Донер из курицы" in o["ask_kitchen"]              # описание неточное: уточнить на кухне


def test_order_is_visible_only_in_its_restaurant():
    oid = delivery_order()                                    # Taksim
    c = client()
    assert [o["id"] for o in c.get("/api/panel/orders", params={"restaurant": "Taksim Fast Food"}).json()["orders"]] == [oid]
    assert c.get("/api/panel/orders", params={"restaurant": "Wok Point"}).json()["orders"] == []
    r = c.post(f"/api/panel/orders/{oid}", json={"to": "rejected", "reason": "нет", "restaurant": "Wok Point"}, headers=H)
    assert r.status_code == 404                               # чужой заказ не изменить
    assert c.get("/api/panel/orders", params={"restaurant": "Нет такого"}).status_code == 400


def test_allergy_and_diet_are_shown_on_card():
    g = Guest("allergic")
    g("аллергия на орехи, донер из курицы 1 шт")
    g("да, добавить")                         # состав донера неточный: гость подтвердил сам
    g("самовывоз")
    g("как можно скорее, наличные, нет")
    g("да")
    o = client().get("/api/panel/orders").json()["orders"][0]
    assert o["allergens"] == ["орехи"]


def test_status_cannot_skip_steps():
    oid = delivery_order()
    c = client()
    for to in ("cooking", "delivering", "completed"):
        r = c.post(f"/api/panel/orders/{oid}", json={"to": to}, headers=H)
        assert r.status_code == 409 and r.json()["code"] == "wrong_step"
    assert c.post(f"/api/panel/orders/{oid}", json={"to": "paid"}, headers=H).status_code == 400   # оплату ставит только гость
    assert orders.get(oid)["status"] == "new"


def test_delivery_below_threshold_needs_fee_and_fee_goes_to_guest():
    oid = delivery_order()
    c = client()
    r = c.post(f"/api/panel/orders/{oid}", json={"to": "accepted"}, headers=H)
    assert r.status_code == 400 and r.json()["code"] == "fee_required"
    r = c.post(f"/api/panel/orders/{oid}", json={"to": "accepted", "fee": 800}, headers=H)
    assert r.status_code == 200
    o = r.json()["order"]
    assert o["fee"] == 800 and o["to_pay"] == 2890 + 800 and o["waiting_payment"] and o["next"] == [
        {"to": "rejected", "label": "Отклонить"}]           # картой: готовить только после оплаты
    note = orders.take_pending("guest")[0].text
    assert "доставка 800 ₸" in note and "К оплате 3 690 ₸" in note
    assert re.search(rf"{BASE}/pay/[\w-]{{16,}}", note) and "имитация" in note


def test_guest_gets_notice_with_next_reply_when_channel_cannot_send():
    oid = delivery_order()
    orders.advance(oid, "accepted", fee=700)
    r = Guest("guest")("спасибо")
    assert r.startswith("Заказ №") and "принят, доставка 700 ₸" in r
    assert orders.take_pending("guest") == []                 # второй раз не придёт


def test_web_chat_polls_notices(monkeypatch):
    from app.channels import web
    monkeypatch.setattr(web.per_session, "allow", lambda *a, **k: True)     # не ждём секунду между сообщениями
    c = TestClient(app)
    first = c.post("/chat/api/message", json={"text": "донер из курицы 1 шт", "id": "m1"})
    assert first.status_code == 200
    user = web.user_id(c.cookies.get(web.COOKIE))
    for i, text in enumerate(["самовывоз", "как можно скорее, наличные, нет", "да"], 2):
        c.post("/chat/api/message", json={"text": text, "id": f"m{i}"})
    oid = DialogState.from_dict(storage.load_state(user)).order_id
    orders.advance(oid, "accepted")
    notices = c.get("/chat/api/updates").json()["notices"]
    assert len(notices) == 1 and "К оплате 2 890 ₸" in notices[0]["text"] and "/pay/" in notices[0]["text"]
    assert c.get("/chat/api/updates").json()["notices"] == []


def test_cash_order_skips_payment_and_walks_to_completed():
    oid = pickup_order()
    for to in ("accepted", "cooking", "ready", "completed"):
        orders.advance(oid, to)
    texts = [n.text for n in orders.take_pending("guest2")]
    assert "готовится" in texts[1] and "Заберите в Taksim Fast Food:" in texts[2] and "Оцените от 1 до 5" in texts[3]


def test_cannot_pay_twice_and_rejected_cannot_be_paid():
    oid = delivery_order()
    row = orders.advance(oid, "accepted", fee=600)
    token = row["pay_token"]
    assert orders.pay(token)["status"] == "paid"
    with pytest.raises(orders.OrderError) as e:
        orders.pay(token)
    assert e.value.code == "already_paid"
    oid2 = delivery_order("guest3")
    token2 = orders.advance(oid2, "accepted", fee=600)["pay_token"]
    orders.advance(oid2, "rejected", reason="закончилась курица")
    with pytest.raises(orders.OrderError) as e:
        orders.pay(token2)
    assert e.value.code == "rejected"
    assert "отклонён: закончилась курица" in orders.take_pending("guest3")[-1].text


def test_reject_needs_reason_and_not_after_cooking():
    oid = pickup_order()
    with pytest.raises(orders.OrderError) as e:
        orders.advance(oid, "rejected", reason="  ")
    assert e.value.code == "reason_required"
    orders.advance(oid, "accepted")
    orders.advance(oid, "cooking")
    with pytest.raises(orders.OrderError):
        orders.advance(oid, "rejected", reason="поздно")


def test_two_managers_click_at_once_only_one_step():
    oid = pickup_order()
    results = []

    def accept():
        try:
            orders.advance(oid, "accepted")
            results.append("ok")
        except orders.OrderError as e:
            results.append(e.code)

    threads = [threading.Thread(target=accept) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert results.count("ok") == 1
    assert len([n for n in orders.take_pending("guest2")]) == 1      # гость получил одно уведомление


# --- оценка -------------------------------------------------------------------------------

def test_rating_after_completion_is_saved_and_shown():
    oid = pickup_order()
    g = Guest("guest2")
    assert "Спасибо за оценку" not in g("5")                  # заказ ещё не выполнен: это не оценка
    for to in ("accepted", "cooking", "ready", "completed"):
        orders.advance(oid, to)
    r = g("4, всё вкусно но долго")
    assert "Спасибо за оценку" in r
    row = orders.get(oid)
    assert row["rating"] == 4 and row["comment"] == "всё вкусно но долго"
    assert "Спасибо за оценку" not in g("5")                  # второй раз не перезаписывает
    s = client().get("/api/panel/stats").json()
    assert s["rating"] == {"count": 1, "average": 4.0, "latest": [
        {"number": f"{oid:04d}", "rating": 4, "comment": "всё вкусно но долго", "restaurant": "Taksim Fast Food"}]}


@pytest.mark.parametrize("text, expected", [
    ("5", (5, "")), ("4 всё вкусно", (4, "всё вкусно")), ("оценка 3: остыло", (3, "остыло")),
    ("5 звёзд", (5, "")), ("2/5 долго", (2, "долго")), ("6", None), ("хочу плов", None), ("15 минут", None),
])
def test_parse_rating(text, expected):
    assert orders.parse_rating(text) == expected


# --- общий стол и аналитика ---------------------------------------------------------------

def test_table_order_in_panel_has_people_and_sums_equal_check():
    g = Guest("org")
    r = g("нас двое, создай общий стол из Wok Point")
    code = re.search(r"/table/([\w-]+)\n", r).group(1)
    wok = [d for d in menu.all_dishes() if d.restaurant == "Wok Point" and d.course == "основное"]
    a, b = table.join(code, "Аня", "аллергия на орехи"), table.join(code, "Бек")
    table.add(code, a["member"], wok[0].id, 2)
    table.add(code, b["member"], wok[1].id)
    g("закрыть стол")
    g("самовывоз")
    g("как можно скорее, наличные")
    g("да")
    o = client().get("/api/panel/orders", params={"restaurant": "Wok Point"}).json()["orders"][0]
    assert [p["name"] for p in o["groups"]] == ["Аня", "Бек"]
    assert sum(p["sum"] for p in o["groups"]) == o["total"] == wok[0].price * 2 + wok[1].price
    assert o["groups"][0]["note"] == "аллергия: орехи"


def test_stats_are_real_numbers_only():
    s = client().get("/api/panel/stats").json()
    assert s["orders"] == 0 and s["average"] is None and s["popular"] == [] and s["rating"]["average"] is None
    a = delivery_order()
    b = pickup_order(text="донер из курицы 2 шт")
    Guest("hungry")("хочу пиццу с ананасами из Sarqyt")
    storage.save_handoff("someone", "гость просит оператора")
    orders.advance(b, "rejected", reason="нет курицы")
    s = client().get("/api/panel/stats").json()
    assert s["orders"] == 1 and s["rejected"] == 1 and s["average"] == storage.get_order(a)["total"]
    assert s["popular"][0] == {"name": "Донер из курицы", "restaurant": "Taksim Fast Food", "qty": 1}
    assert s["upsell"]["shown"] == 1 and s["upsell"]["taken"] == 0 and s["upsell"]["share"] == 0
    assert any("пицц" in q["query"] for q in s["not_found"])
    assert s["handoffs"][0]["reason"] == "гость просит оператора"


def test_notice_amounts_pass_guard():
    oid = delivery_order()
    orders.advance(oid, "accepted", fee=650)
    text = orders.take_pending("guest")[0].text
    assert "статус «" not in text                             # не запасной текст: guard пропустил суммы


# --- WhatsApp: уведомление уходит само, пока открыто окно 24 часа ---------------------------

def test_meta_sends_notice_within_24h(monkeypatch):
    sent = []
    monkeypatch.setattr(meta, "deliver", lambda to, reply: sent.append((to, reply.text)) or True)
    oid = delivery_order("wa-user", channel="meta")
    meta.remember("wa-user", "77001234567")
    orders.advance(oid, "accepted", fee=600)
    assert sent and sent[0][0] == "77001234567" and "принят" in sent[0][1]
    assert orders.take_pending("wa-user") == []               # отправлено: со следующим ответом не повторяем


def test_meta_window_closed_notice_waits(monkeypatch):
    monkeypatch.setattr(meta, "deliver", lambda to, reply: pytest.fail("окно закрыто, писать нельзя"))
    oid = delivery_order("wa-old", channel="meta")
    meta.remember("wa-old", "77009999999", at=-meta.WINDOW - 10)
    orders.advance(oid, "accepted", fee=600)
    assert len(orders.take_pending("wa-old")) == 1


def test_forget_me_removes_notices():
    oid = pickup_order()
    orders.advance(oid, "accepted")
    Guest("guest2")("забудь меня")
    assert orders.take_pending("guest2") == []
    assert orders.get(oid)["user_id"] is None
