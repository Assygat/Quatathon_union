"""Панель по макету design/panel.html (CLAUDE.md 7.10): оформление, «Посмотреть чек», «Отправить чек»."""

import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, orders, panel, storage, userqueue  # noqa: E402
from app.channels import meta, web  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
AT = datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ)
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


def order(user="guest", channel="test") -> int:
    for n, text in enumerate(("донер из курицы 1 шт", "самовывоз", "как можно скорее, нет", "да")):
        engine.handle_reply(IncomingMessage(channel, f"{user}-{n}", user, text), at=AT)
    state = DialogState.from_dict(storage.load_state(user))
    assert state.status == "done"
    return state.order_id


def manager() -> TestClient:
    c = TestClient(app)
    assert c.post("/api/panel/login", json={"password": PASSWORD}, headers=H).status_code == 200
    return c


# --- оформление ---------------------------------------------------------------------------

def test_brand_files_are_served():
    c = TestClient(app)
    css = c.get("/brand/tokens.css")
    assert css.status_code == 200 and "text/css" in css.headers["content-type"] and "--sun:#FFC72E" in css.text
    font = c.get("/brand/fonts/playfair-cyrillic-standard-normal.woff2")
    assert font.status_code == 200 and font.headers["content-type"] == "font/woff2"
    assert c.get("/brand/fonts/Onest.ttf").status_code == 200
    assert c.get("/brand/img/icon.jpg").headers["content-type"] == "image/jpeg"
    for url in re.findall(r"url\((fonts/[^)]+)\)", css.text):
        assert c.get("/brand/" + url).status_code == 200, url


@pytest.mark.parametrize("path", ["/brand/img/../panel.html", "/brand/fonts/..%2Fhome.html", "/brand/img/panel.html",
                                  "/brand/fonts/OFL-Playfair.txt", "/brand/img/nope.webp", "/brand/home.html"])
def test_brand_does_not_serve_mockups_or_other_files(path):
    assert TestClient(app).get(path).status_code == 404


def test_panel_page_uses_new_design():
    html = (STATIC / "panel.html").read_text(encoding="utf-8")
    assert "/brand/tokens.css" in html and "/brand/img/icon.jpg" in html
    assert 'id="stages"' in html and 'id="queue"' in html and 'id="talk"' in html


def test_no_teal_and_no_mark_paid_button():
    for name in ("panel.html", "panel.css", "panel.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert "0B4F5C" not in text.upper(), name
        assert "Отметить оплату" not in text, name


def test_panel_js_never_builds_html_from_data():
    js = (STATIC / "panel.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js


def test_panel_page_has_strict_csp():
    r = TestClient(app).get("/panel")
    assert r.status_code == 200 and "script-src 'self'" in r.headers["content-security-policy"]


# --- чек ----------------------------------------------------------------------------------

def test_card_has_receipt_link_that_opens_the_image():
    oid = order()
    c = manager()
    card = c.get("/api/panel/orders").json()["orders"][0]
    assert card["id"] == oid and re.fullmatch(r"/receipt/[\w-]+\.png", card["receipt"])
    img = c.get(card["receipt"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"


def test_send_receipt_reaches_web_chat(monkeypatch):
    monkeypatch.setattr(web.per_session, "allow", lambda *a, **k: True)
    c = TestClient(app)
    for i, text in enumerate(("донер из курицы 1 шт", "самовывоз", "как можно скорее, нет", "да")):
        c.post("/chat/api/message", json={"text": text, "id": f"m{i}"})
    uid = web.user_id(c.cookies.get(web.COOKIE))
    oid = DialogState.from_dict(storage.load_state(uid)).order_id
    r = manager().post(f"/api/panel/orders/{oid}/receipt", headers=H)
    assert r.status_code == 200 and r.json() == {"sent": False}        # веб-чат заберёт сам
    receipt = [n for n in c.get("/chat/api/updates").json()["notices"] if n.get("receipt")]
    assert receipt and receipt[0]["receipt"].startswith("/receipt/") and f"№{oid:04d}" in receipt[0]["text"]
    assert "не фискальный" in receipt[0]["text"]


def test_send_receipt_goes_to_whatsapp_as_image(monkeypatch):
    sent = []
    monkeypatch.setattr(meta.channel, "send_image", lambda to, url, caption="": sent.append((to, url, caption)) or True)
    oid = order("wa-guest", channel="meta")
    meta.remember("wa-guest", "77000000000")
    r = manager().post(f"/api/panel/orders/{oid}/receipt", headers=H)
    assert r.json() == {"sent": True}
    assert sent[0][0] == "77000000000" and sent[0][1].startswith("https://demo.example/receipt/")
    assert f"№{oid:04d}" in sent[0][2]
    assert orders.take_pending("wa-guest") == []                     # уже доставлено


def test_receipt_waits_for_whatsapp_guest_outside_window():
    oid = order("wa-late", channel="meta")
    assert orders.send_receipt(oid) is False
    reply = engine.handle_reply(IncomingMessage("meta", "x1", "wa-late", "спасибо"), at=AT)
    assert reply.receipt_url and reply.receipt_url.startswith("/receipt/") and f"Чек заказа №{oid:04d}" in reply.text


def test_send_receipt_needs_panel_and_right_restaurant():
    oid = order()
    assert TestClient(app).post(f"/api/panel/orders/{oid}/receipt", headers=H).status_code == 401
    m = manager()
    assert m.post(f"/api/panel/orders/{oid}/receipt").status_code == 403
    r = m.post(f"/api/panel/orders/{oid}/receipt", params={"restaurant": "Wok Point"}, headers=H)
    assert r.status_code == 404
    assert m.post("/api/panel/orders/999/receipt", headers=H).status_code == 404


def test_kazakh_receipt_text():
    texts = ("маган еки адамга бирдене керек, бес мын тенгеге дейин, ащы емес", "ұнайды", "өзім алып кетемін",
             "тезірек", "иә")
    for n, text in enumerate(texts):
        engine.handle_reply(IncomingMessage("test", f"kk-{n}", "kk", text), at=AT)
    oid = DialogState.from_dict(storage.load_state("kk")).order_id
    orders.send_receipt(oid)
    assert orders.take_pending("kk")[-1].text.startswith(f"№{oid:04d} тапсырыстың чегі")


def test_old_notifications_table_gets_image_column(tmp_path, monkeypatch):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, order_id INTEGER, "
                "at TEXT, text TEXT, options TEXT, delivered INTEGER NOT NULL DEFAULT 0)")
    con.execute("INSERT INTO notifications (user_id, order_id, at, text, options) VALUES ('u', 1, 'x', 'старое', '[]')")
    con.commit()
    con.close()
    monkeypatch.setattr(storage, "DB", db)
    notices = orders.take_pending("u")
    assert notices[0].text == "старое" and notices[0].image is None


def test_last_stage_is_called_finished_and_cancel_is_called_cancelled():
    js = (STATIC / "panel.js").read_text(encoding="utf-8")
    assert '"В пути", "Завершены"]' in js and '"Готово"]' not in js
    assert orders.LABELS[orders.CANCELLED] == "Отменён"
