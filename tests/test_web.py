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


def test_root_is_home_page_with_chat_and_menu_buttons():
    r = client().get("/", follow_redirects=False)
    assert r.status_code == 200 and 'href="/chat"' in r.text and 'href="/menu"' in r.text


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


# --- главная / по макету design/home.html ---------------------------------------------------

def test_home_lists_all_restaurants_with_hours_from_base():
    from app import db, hours as hrs
    page = client().get("/").text
    for name in db.restaurant_names():
        assert html_escape(name) in page
        for b in hrs.branches_of(name):
            assert b.hours_text().replace("-", "–") in page


def test_home_example_prices_come_from_menu():
    from app import menu
    page = client().get("/").text
    wok = {d.name: d.price for d in menu.all_dishes() if d.restaurant == "Wok Point"}
    total = wok["Краб-крем ролл"] * 2 + wok["Сомян"] + wok["Жареный рис с курицей"]
    assert f"{total:,}".replace(",", " ") + " ₸" in page and "Например" in page


def test_home_page_is_safe_and_uses_brand():
    r = client().get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "<script" not in r.text and "style=" not in r.text and "<style" not in r.text
    assert "/brand/tokens.css" in r.text and "/home/static/home.css" in r.text and "{{" not in r.text
    assert client().get("/home/static/home.css").status_code == 200
    assert "0B4F5C" not in r.text.upper()


def html_escape(s):
    import html
    return html.escape(s)


# --- пункт 5: все страницы в одном оформлении (CLAUDE.md 7.10) ----------------------------

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
TEAL = ("0B4F5C", "083B45", "E8F3F4", "C9E1E4", "FF8A3D", "--TEAL", "--ORANGE")


@pytest.mark.parametrize("page", ["chat", "menu", "table", "pay"])
def test_pages_use_brand_tokens_and_no_teal(page):
    html = (STATIC / f"{page}.html").read_text(encoding="utf-8")
    css = (STATIC / f"{page}.css").read_text(encoding="utf-8")
    assert html.index("/brand/tokens.css") < html.index(f"{page}.css")   # сначала общие цвета, потом страница
    assert 'name="theme-color" content="#FFC72E"' in html
    for word in TEAL:
        assert word not in (html + css).upper(), (page, word)
    assert "onest.ttf" not in css                    # шрифты только из tokens.css
    assert "var(--serif)" in css and "var(--nori)" in css


@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_legal_pages_use_brand_tokens_and_no_teal(path):
    text = client().get(path).text
    assert "/brand/tokens.css" in text and "var(--serif)" in text
    for word in TEAL:
        assert word not in text.upper(), (path, word)


def test_brand_files_for_pages_are_served():
    c = client()
    assert c.get("/brand/tokens.css").status_code == 200
    assert c.get("/brand/img/icon.jpg").status_code == 200


# --- 29.12, мелочи ------------------------------------------------------------------------------

def test_manager_note_in_chat_is_calm_not_error():
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "chat.js").read_text(encoding="utf-8")
    css = (Path(__file__).resolve().parent.parent / "app" / "static" / "chat.css").read_text(encoding="utf-8")
    assert 'who: "info", text: r.data.note' in js                   # «Сообщение передано менеджеру»
    info = css.split(".msg.info {", 1)[1].split("}", 1)[0]
    assert "FBE3E6" not in info and "--error" not in info and "var(--muted)" in info


def test_fields_focus_frame_is_nori_not_red():
    tokens = (Path(__file__).resolve().parent.parent / "design" / "tokens.css").read_text(encoding="utf-8")
    assert "input:focus-visible,textarea:focus-visible,select:focus-visible{outline-color:var(--nori)}" in tokens
    assert "--nori:#12302A" in tokens
