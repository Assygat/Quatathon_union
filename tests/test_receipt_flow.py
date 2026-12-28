"""Чек после подтверждения: картинка по секретной ссылке, итог = корзина = текст бота."""

import io
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, menu, receipts, storage  # noqa: E402
from app.channels import twilio, web  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402
from receipt import receipt  # noqa: E402

AT = datetime(2026, 12, 28, 17, 0, tzinfo=hours.TZ)
CASE = ["Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸", "А без острого?", "Ок, доставка к 19:00",
        "ул. Тестовая 10, кв 5, по городу, наличные, да", "да"]
PICKUP = ["нас трое, до 9 000, турецкое", "самовывоз", "к 19:00, картой, нет", "да"]


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setattr(hours, "now", lambda: AT)
    monkeypatch.setattr(web, "per_session", web.RateLimiter(per_minute=1000))
    monkeypatch.setattr(web, "per_ip", web.RateLimiter(per_minute=1000))
    receipts.png.cache_clear()


def run(messages, user="guest"):
    replies = [engine.handle_reply(IncomingMessage("test", f"{user}-{i}", user, m), at=AT)
               for i, m in enumerate(messages)]
    return replies, DialogState.from_dict(storage.load_state(user))


def text_total(text: str) -> int:
    return int(re.search(r"Итого: ([\d ]+) ₸", text).group(1).replace(" ", ""))


def test_receipt_only_after_confirmation():
    replies, state = run(CASE)
    assert state.status == "done"
    assert all(r.receipt_url is None for r in replies[:-1])
    last = replies[-1]
    assert last.order_id == state.order_id and last.receipt_url


def test_done_text_repeats_order_data():
    replies, state = run(CASE)
    text = replies[-1].text
    assert f"№{state.order_id:04d}" in text
    for dish, _ in [(menu.get(i), q) for i, q in state.cart]:
        assert dish.name in text
    assert "ул. Тестовая 10" in text and "19:00" in text and "Оплата: карта (имитация)" in text


@pytest.mark.parametrize("messages", [CASE, PICKUP], ids=["delivery", "pickup"])
def test_receipt_total_equals_cart_and_text(messages):
    replies, state = run(messages)
    assert state.status == "done", replies[-1].text
    cart_total = sum(menu.get(i).price * q for i, q in state.cart)
    order = storage.get_order(state.order_id)
    _, receipt_total = receipt.totals(receipts.receipt_order(state.order_id, order))
    assert receipt_total == cart_total == order["total"] == text_total(replies[-1].text)


def test_receipt_png_served_by_secret_link():
    replies, state = run(CASE)
    url = replies[-1].receipt_url
    token = re.fullmatch(r"/receipt/([A-Za-z0-9_-]+)\.png", url).group(1)
    assert len(token) >= 22                          # 128 бит случайности
    r = TestClient(app).get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert "noindex" in r.headers["x-robots-tag"]
    img = Image.open(io.BytesIO(r.content))
    assert img.width == 1080 and img.height > 800


def test_guessing_receipts_does_not_work():
    run(CASE)
    c = TestClient(app)
    for guess in ("/receipt/1.png", "/receipt/0001.png", "/receipt/" + "A" * 22 + ".png", "/receipt/..%2Fruntime.db.png"):
        assert c.get(guess).status_code == 404, guess


def test_each_order_gets_different_link():
    first, _ = run(CASE, user="a")
    second, _ = run(CASE, user="b")
    assert first[-1].receipt_url != second[-1].receipt_url


def test_web_chat_shows_receipt():
    c = TestClient(app)
    replies = [c.post("/chat/api/message", json={"text": m}).json() for m in CASE]
    assert all(r["receipt"] is None for r in replies[:-1])
    assert replies[-1]["receipt"].startswith("/receipt/")
    assert c.get(replies[-1]["receipt"]).status_code == 200


def test_twilio_sends_receipt_in_same_message(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.trycloudflare.com")
    sent = []
    monkeypatch.setattr(twilio.channel, "send_image", lambda to, url, caption="": sent.append(("image", url, caption)))
    monkeypatch.setattr(twilio.channel, "send_text", lambda to, text: sent.append(("text", text)))
    for i, m in enumerate(CASE):
        twilio._answer("whatsapp:+77000000000", IncomingMessage("twilio", f"SM{i}", "tw-user", m), ticket=None)
    assert [s[0] for s in sent] == ["text"] * 4 + ["image"]
    kind, url, caption = sent[-1]
    assert url.startswith("https://example.trycloudflare.com/receipt/") and "Итого" in caption
