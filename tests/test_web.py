"""Веб-чат: страница, свой диалог у каждого посетителя, «Начать заново», защита от спама."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from datetime import datetime

from app import engine, hours, storage  # noqa: E402
from app.channels import web  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402
from app.templates import t  # noqa: E402

CASE = "Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸"


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setattr(hours, "now", lambda: datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ))   # не зависим от часов
    # в обычных тестах лимит не мешает; отдельные тесты проверяют настоящий
    monkeypatch.setattr(web, "per_session", web.RateLimiter(per_minute=1000))
    monkeypatch.setattr(web, "per_ip", web.RateLimiter(per_minute=1000))


def client() -> TestClient:
    return TestClient(app)


def say(c: TestClient, text: str, mid: str | None = None):
    return c.post("/chat/api/message", json={"text": text, "id": mid or ""})


def state_of(c: TestClient) -> DialogState:
    return DialogState.from_dict(storage.load_state(web.user_id(c.cookies[web.COOKIE])))


def test_page_opens_without_login():
    c = client()
    r = c.get("/chat")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "Начать заново" in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "width=device-width" in r.text          # удобно на телефоне
    assert "whatsapp" not in r.text.lower()
    for path in ("/chat/static/chat.css", "/chat/static/chat.js", "/chat/static/onest.ttf"):
        assert c.get(path).status_code == 200


def test_root_leads_to_chat():
    r = client().get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/chat"


def test_config_has_examples():
    data = client().get("/chat/api/config").json()
    assert 3 <= len(data["examples"]) <= 4
    assert data["max_length"] == engine.MAX_TEXT
    assert data["greeting"] == t("ru", "start")


def test_examples_work():
    for example in web.EXAMPLES:
        c = client()
        reply = say(c, example).json()["reply"]
        assert reply and reply != t("ru", "error"), example


def test_dialog_continues_in_same_session():
    c = client()
    r = say(c, CASE)
    assert r.status_code == 200
    assert "Wok Point" in r.json()["reply"]
    assert web.COOKIE in c.cookies
    r = say(c, "доставка")
    assert state_of(c).method == "delivery"
    assert r.headers["cache-control"] == "no-store"


def test_each_visitor_has_own_dialog():
    a, b = client(), client()
    say(a, CASE)
    reply = say(b, "привет").json()["reply"]
    assert reply == t("ru", "start")
    assert a.cookies[web.COOKIE] != b.cookies[web.COOKIE]
    assert state_of(a).cart
    assert not state_of(b).cart


def test_start_over_clears_dialog():
    c = client()
    say(c, CASE)
    old = c.cookies[web.COOKIE]
    uid = web.user_id(old)
    r = c.post("/chat/api/reset")
    assert r.status_code == 200 and r.json()["greeting"] == t("ru", "start")
    assert storage.load_state(uid) is None
    assert c.cookies[web.COOKIE] == old            # профиль гостя переживает «Начать заново»
    assert say(c, "привет").json()["reply"] == t("ru", "start")


def test_too_long_text_is_not_parsed():
    c = client()
    reply = say(c, "плов " * 200).json()["reply"]
    assert reply == t("ru", "too_long", limit=engine.MAX_TEXT)
    assert not state_of(c).cart


def test_huge_body_is_rejected():
    assert say(client(), "а" * 6000).status_code == 422


def test_empty_message():
    assert say(client(), "   ").json()["reply"] == t("ru", "no_text")


def test_repeated_message_id_answered_once():
    c = client()
    first = say(c, CASE, mid="abc-1").json()
    again = say(c, CASE, mid="abc-1").json()
    assert first["reply"] and again == {"reply": None, "duplicate": True}
    assert state_of(c).turns == 1


def test_too_frequent_messages(monkeypatch):
    monkeypatch.setattr(web, "per_session", web.RateLimiter(per_minute=15, min_gap=1.0))
    c = client()
    assert say(c, "привет").status_code == 200
    r = say(c, "привет ещё раз")
    assert r.status_code == 429 and r.json()["error"] == t("ru", "too_fast")


def test_rate_limiter_window():
    lim = web.RateLimiter(per_minute=15, min_gap=1.0)
    assert lim.allow("s", now=0.0)
    assert not lim.allow("s", now=0.5)            # чаще раза в секунду
    for i in range(1, 15):
        assert lim.allow("s", now=float(i * 2))
    assert not lim.allow("s", now=40.0)           # 16-е за минуту
    assert lim.allow("s", now=100.0)              # минута прошла
    assert lim.allow("other", now=40.0)           # другой гость не страдает


def test_ip_limit_stops_new_sessions(monkeypatch):
    monkeypatch.setattr(web, "per_ip", web.RateLimiter(per_minute=3))
    codes = [say(client(), "привет").status_code for _ in range(5)]   # каждый раз новая cookie
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]


def test_bad_cookie_gets_new_session():
    c = client()
    r = c.post("/chat/api/message", json={"text": "привет"}, headers={"Cookie": f"{web.COOKIE}=bad.value"})
    assert r.status_code == 200
    new = r.cookies[web.COOKIE]
    assert new != "bad.value" and web.SESSION_RE.match(new)
