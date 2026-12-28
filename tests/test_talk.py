"""Разговор менеджера с гостем из панели (CLAUDE.md 7.10): 4 цифры номера, бот молчит, 24 часа."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, orders, panel, storage, talk, userqueue  # noqa: E402
from app.channels import meta, web  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402

AT = datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ)
PASSWORD = "test-panel-password-123"
H = {"X-Panel": "1"}
clock = {"now": AT}


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    clock["now"] = AT
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://demo.example")
    monkeypatch.setenv("PANEL_PASSWORD", PASSWORD)
    monkeypatch.setattr(hours, "now", lambda: clock["now"])
    monkeypatch.setattr(orders, "now", lambda: clock["now"])
    monkeypatch.setattr(userqueue, "_lines", {})
    monkeypatch.setattr(meta, "_recent", {})
    panel.fails.clear()


class Guest:
    def __init__(self, user="guest", channel="test"):
        self.user, self.channel, self.n = user, channel, 0

    def __call__(self, text):
        self.n += 1
        return engine.handle_reply(IncomingMessage(self.channel, f"{self.user}-{self.n}", self.user, text),
                                   at=clock["now"])

    @property
    def state(self):
        return DialogState.from_dict(storage.load_state(self.user))


def ordered(user="guest", channel="test") -> tuple[Guest, int]:
    g = Guest(user, channel)
    for text in ("донер из курицы 1 шт", "самовывоз", "как можно скорее, нет", "да"):
        g(text)
    assert g.state.status == "done"
    return g, g.state.order_id


def manager() -> TestClient:
    c = TestClient(app)
    assert c.post("/api/panel/login", json={"password": PASSWORD}, headers=H).status_code == 200
    return c


def talk_of(c, oid):
    r = c.get(f"/api/panel/orders/{oid}/talk")
    assert r.status_code == 200
    return r.json()


# --- переписка с передачи заказа ------------------------------------------------------------

def test_log_starts_only_after_handoff():
    g, oid = ordered()
    log = talk_of(manager(), oid)["log"]
    assert log == [{"who": "b", "text": f"Заказ №{oid:04d} передан оператору", "at": log[0]["at"]}]
    assert "донер" not in str(log)                    # до передачи оператору ничего не храним


def test_guest_and_bot_lines_after_handoff():
    g, oid = ordered()
    g("а можно побыстрее?")
    log = talk_of(manager(), oid)["log"]
    assert [m["who"] for m in log] == ["b", "g", "b"] and log[1]["text"] == "а можно побыстрее?"


def test_status_notice_is_in_the_log():
    g, oid = ordered()
    orders.advance(oid, "accepted")
    texts = [m["text"] for m in talk_of(manager(), oid)["log"]]
    assert any("принят" in x for x in texts)


# --- менеджер забирает разговор ---------------------------------------------------------------

def test_manager_message_takes_over_and_bot_is_silent():
    g, oid = ordered()
    c = manager()
    r = c.post(f"/api/panel/orders/{oid}/talk", json={"text": "Здравствуйте! Донер будет через 20 минут."}, headers=H)
    assert r.status_code == 200 and r.json()["taken"] is True
    notice = orders.take_pending("guest")[-1].text
    assert notice == "Менеджер: Здравствуйте! Донер будет через 20 минут."
    reply = g("хорошо, а соус какой?")
    assert reply.text == "" and reply.note == "Сообщение передано менеджеру, он ответит здесь."
    log = talk_of(c, oid)["log"]
    assert log[-2] == {**log[-2], "who": "o", "text": "Здравствуйте! Донер будет через 20 минут."}
    assert log[-1]["who"] == "g" and log[-1]["text"] == "хорошо, а соус какой?"


def test_bot_silent_even_for_new_order_text_until_release():
    g, oid = ordered()
    c = manager()
    c.post(f"/api/panel/orders/{oid}/talk", json={"quick": "kitchen"}, headers=H)
    assert g("хочу ещё плов").text == ""
    r = c.post(f"/api/panel/orders/{oid}/talk/release", headers=H)
    assert r.json()["taken"] is False
    assert orders.take_pending("guest")[-1].text == "Дальше вам снова отвечает бот."
    assert g("хочу плов").text != ""                  # бот снова отвечает


def test_quick_phrases_follow_guest_language():
    g = Guest("kk")
    for text in ("маган еки адамга бирдене керек, бес мын тенгеге дейин, ащы емес", "ұнайды", "өзім алып кетемін",
                 "тезірек", "иә"):
        g(text)
    oid = g.state.order_id
    manager().post(f"/api/panel/orders/{oid}/talk", json={"quick": "late10"}, headers=H)
    assert orders.take_pending("kk")[-1].text == "Менеджер: Шамамен 10 минутқа кешігеміз, кешіріңіз."
    assert g("жарайды").note == "Хабарлама менеджерге берілді, ол осында жауап береді."


def test_forget_me_works_while_manager_holds_chat():
    g, oid = ordered()
    manager().post(f"/api/panel/orders/{oid}/talk", json={"text": "Добрый день"}, headers=H)
    reply = g("забудь меня")
    assert reply.text and not talk.taken("guest") and talk.history("guest") == []


def test_bad_requests():
    g, oid = ordered()
    c = manager()
    assert c.post(f"/api/panel/orders/{oid}/talk", json={"text": "   "}, headers=H).status_code == 400
    assert c.post(f"/api/panel/orders/{oid}/talk", json={"quick": "discount"}, headers=H).status_code == 400
    assert c.post(f"/api/panel/orders/{oid}/talk", json={"text": "x" * 501}, headers=H).status_code == 422
    assert c.post(f"/api/panel/orders/{oid}/talk", json={"text": "привет"}).status_code == 403
    assert TestClient(app).get(f"/api/panel/orders/{oid}/talk").status_code == 401
    assert c.get(f"/api/panel/orders/{oid}/talk", params={"restaurant": "Wok Point"}).status_code == 404
    assert c.get("/api/panel/orders/999/talk").status_code == 404


def test_guest_text_is_stored_as_plain_text():
    g, oid = ordered()
    g('<img src=x onerror="alert(1)">')
    log = talk_of(manager(), oid)["log"]
    assert log[1]["text"] == '<img src=x onerror="alert(1)">'      # как есть: панель выводит через textContent
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "panel.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and 'text: m.text' in js


# --- WhatsApp: 4 цифры и окно 24 часа ---------------------------------------------------------

def test_whatsapp_tail_only_from_memory(monkeypatch):
    g, oid = ordered("wa", channel="meta")
    meta.remember("wa", "77011235107")
    c = manager()
    s = talk_of(c, oid)
    assert s["channel"] == "whatsapp" and s["tail"] == "5107" and s["can_write"]
    with storage._connect() as con:                       # в базе номера нет нигде
        for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            assert "77011235107" not in str(con.execute(f"SELECT * FROM {name}").fetchall()), name
    meta._recent.clear()                                  # сервер перезапустился
    s = talk_of(c, oid)
    assert s["tail"] is None and not s["can_write"] and "24 часов" in s["why"]
    assert c.post(f"/api/panel/orders/{oid}/talk", json={"text": "привет"}, headers=H).status_code == 409


def test_whatsapp_manager_message_sent_right_away(monkeypatch):
    sent = []
    monkeypatch.setattr(meta.channel, "send_text", lambda to, text: sent.append((to, text)) or True)
    g, oid = ordered("wa", channel="meta")
    meta.remember("wa", "77011235107")
    r = manager().post(f"/api/panel/orders/{oid}/talk", json={"text": "Курьер выехал"}, headers=H)
    assert r.json()["sent"] is True and sent == [("77011235107", "Менеджер: Курьер выехал")]


def test_silent_reply_sends_nothing_to_whatsapp(monkeypatch):
    calls = []
    for name in ("send_text", "send_image", "send_buttons", "send_list"):
        monkeypatch.setattr(meta.channel, name, lambda *a, **k: calls.append(a) or True)
    assert meta.deliver("77011235107", engine.Reply("", note="x")) is True and calls == []


# --- веб-чат ------------------------------------------------------------------------------

def test_web_chat_talk_both_ways(monkeypatch):
    monkeypatch.setattr(web.per_session, "allow", lambda *a, **k: True)
    c = TestClient(app)
    for i, text in enumerate(("донер из курицы 1 шт", "самовывоз", "как можно скорее, нет", "да")):
        c.post("/chat/api/message", json={"text": text, "id": f"m{i}"})
    uid = web.user_id(c.cookies.get(web.COOKIE))
    oid = DialogState.from_dict(storage.load_state(uid)).order_id
    m = manager()
    s = talk_of(m, oid)
    assert s["channel"] == "web" and s["tail"] is None and s["can_write"]
    r = m.post(f"/api/panel/orders/{oid}/talk", json={"text": "Добавить соус?"}, headers=H)
    assert r.json()["sent"] is False                    # веб-чат заберёт сам
    notices = c.get("/chat/api/updates").json()["notices"]
    assert notices[-1]["text"] == "Менеджер: Добавить соус?"
    data = c.post("/chat/api/message", json={"text": "да, чесночный", "id": "m9"}).json()
    assert data["reply"] is None and data["note"] == "Сообщение передано менеджеру, он ответит здесь."
    assert talk_of(m, oid)["log"][-1] == {**talk_of(m, oid)["log"][-1], "who": "g", "text": "да, чесночный"}


def test_chat_js_shows_note_for_silent_reply():
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "chat.js").read_text(encoding="utf-8")
    assert 'who: "info", text: r.data.note' in js        # подпись спокойная, не как ошибка


# --- 24 часа ------------------------------------------------------------------------------

def test_log_and_takeover_deleted_after_24_hours():
    g, oid = ordered()
    c = manager()
    c.post(f"/api/panel/orders/{oid}/talk", json={"text": "Добрый день"}, headers=H)
    g("спасибо")
    assert talk.taken("guest") and len(talk.history("guest")) >= 3
    clock["now"] = AT + timedelta(hours=24, minutes=1)
    assert talk.history("guest") == [] and not talk.taken("guest")
    s = talk_of(c, oid)
    assert s["log"] == [] and not s["can_write"]
    with storage._connect() as con:
        assert con.execute("SELECT COUNT(*) FROM talk_log").fetchone()[0] == 0


def test_no_log_without_order():
    g = Guest("nobody")
    g("привет")
    assert talk.history("nobody") == []


# --- /privacy -----------------------------------------------------------------------------

def test_privacy_mentions_manager_chat_and_24_hours():
    page = TestClient(app).get("/privacy").text
    assert "Переписка с менеджером" in page and "только 24 часа" in page and "последние 4 цифры" in page
