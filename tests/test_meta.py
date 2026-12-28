"""Канал WhatsApp Cloud API (Meta) с поддельной Meta: проверка webhook, подпись, повторы, statuses,
кнопки и списки, картинка чека, ошибки отправки. Сеть не используется."""

import hashlib
import hmac
import json
import logging
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from datetime import datetime  # noqa: E402

from app import engine, hours, storage, userqueue  # noqa: E402
from app.channels import meta  # noqa: E402
from app.main import app  # noqa: E402

SECRET = "test-app-secret"
TOKEN = "test-meta-token-SECRET123"
VERIFY = "test-verify"
BASE = "https://example.trycloudflare.com"
GUEST = "77000000000"            # тестовый номер, не настоящий


class FakeMeta:
    """Поддельный Graph API: запоминает, что бот отправил."""

    def __init__(self, status=200, body=None):
        self.sent, self.status, self.body = [], status, body or {"messages": [{"id": "wamid.out"}]}
        self.auth = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(json.loads(request.content))
        self.auth.append(request.headers.get("Authorization"))
        return httpx.Response(self.status, json=self.body)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("META_TOKEN", TOKEN)
    monkeypatch.setenv("META_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("META_APP_SECRET", SECRET)
    monkeypatch.setenv("META_VERIFY_TOKEN", VERIFY)
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE)
    monkeypatch.setenv("PHONE_HASH_SALT", "salt")
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setattr(userqueue, "_lines", {})      # очередь гостя своя в каждом тесте
    monkeypatch.setattr(hours, "now", lambda: datetime(2026, 12, 28, 13, 0, tzinfo=hours.TZ))   # не зависеть от часов
    f = FakeMeta()
    monkeypatch.setattr(meta, "channel", meta.MetaChannel(transport=httpx.MockTransport(f.handler)))
    return f


@pytest.fixture
def client(fake):
    with TestClient(app) as c:
        yield c


def event(*messages, statuses=()):
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "1234567890"},
             "contacts": [{"profile": {"name": "Тест"}, "wa_id": GUEST}]}
    if messages:
        value["messages"] = list(messages)
    if statuses:
        value["statuses"] = list(statuses)
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": value}]}]}


def text_msg(body, mid="wamid.1"):
    return {"from": GUEST, "id": mid, "timestamp": "1767000000", "type": "text", "text": {"body": body}}


def post(client, payload, secret=SECRET, signature=None):
    raw = json.dumps(payload).encode()
    sig = signature if signature is not None else "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(meta.PATH, content=raw, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})


# --- проверка адреса --------------------------------------------------------------

def test_verify_returns_challenge_for_right_token(client):
    r = client.get(meta.PATH, params={"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "42abc"})
    assert r.status_code == 200 and r.text == "42abc"


def test_verify_rejects_wrong_token(client):
    r = client.get(meta.PATH, params={"hub.mode": "subscribe", "hub.verify_token": "чужой", "hub.challenge": "1"})
    assert r.status_code == 403


# --- подпись ------------------------------------------------------------------------

def test_signed_message_gets_200_and_one_reply(client, fake):
    r = post(client, event(text_msg("Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸")))
    assert r.status_code == 200
    assert len(fake.sent) == 1
    out = fake.sent[0]
    assert out["to"] == GUEST and out["messaging_product"] == "whatsapp"
    body = out["interactive"]["body"]["text"] if out["type"] == "interactive" else out["text"]["body"]
    assert "Wok Point" in body
    assert fake.auth[0] == f"Bearer {TOKEN}"


def test_bad_or_missing_signature_rejected(client, fake):
    assert post(client, event(text_msg("привет")), signature="sha256=00").status_code == 403
    assert post(client, event(text_msg("привет")), signature="").status_code == 403
    assert post(client, event(text_msg("привет")), secret="другой").status_code == 403
    assert fake.sent == []


def test_post_without_app_secret_is_503_not_crash(client, monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", "")
    assert post(client, event(text_msg("привет"))).status_code == 503


# --- повторы и statuses ----------------------------------------------------------------

def test_duplicate_message_id_answered_once(client, fake):
    post(client, event(text_msg("нас двое, до 7000", mid="wamid.same")))
    post(client, event(text_msg("нас двое, до 7000", mid="wamid.same")))
    assert len(fake.sent) == 1


def test_statuses_are_not_messages(client, fake, monkeypatch):
    called = []
    monkeypatch.setattr(engine, "handle_reply", lambda *a, **k: called.append(a))
    r = post(client, event(statuses=[{"id": "wamid.out", "status": "delivered", "recipient_id": GUEST}]))
    assert r.status_code == 200 and called == [] and fake.sent == []


def test_phone_is_hashed_not_stored(client, fake):
    post(client, event(text_msg("нас двое, до 7000")))
    raw = Path(storage.DB).read_bytes()
    assert GUEST.encode() not in raw


# --- как уходит ответ: кнопки, список, текст ----------------------------------------------

def reply(text, options=(), numbered=True, receipt_url=None):
    return engine.Reply(text, None, receipt_url, tuple(options), numbered)


def test_up_to_three_options_are_buttons(fake):
    meta.deliver(GUEST, reply("Доставка или самовывоз?", [("Доставка", "доставка"), ("Самовывоз", "самовывоз")]))
    out = fake.sent[0]
    assert out["interactive"]["type"] == "button"
    assert [b["reply"] for b in out["interactive"]["action"]["buttons"]] == [
        {"id": "доставка", "title": "Доставка"}, {"id": "самовывоз", "title": "Самовывоз"}]


def test_four_to_ten_options_are_list_with_short_titles(fake):
    opts = [(f"Очень длинное название блюда номер {i}", f"блюдо {i}") for i in range(5)]
    meta.deliver(GUEST, reply("Какое выбрать?", opts))
    inter = fake.sent[0]["interactive"]
    assert inter["type"] == "list"
    rows = inter["action"]["sections"][0]["rows"]
    assert len(rows) == 5 and all(len(r["title"]) <= meta.ROW_TITLE for r in rows)
    assert rows[0]["id"] == "блюдо 0" and rows[0]["description"].startswith("Очень длинное")


def test_long_text_goes_as_text_with_numbers(fake):
    meta.deliver(GUEST, reply("х" * 1500, [("Да", "да"), ("Нет", "нет")]))
    out = fake.sent[0]
    assert out["type"] == "text" and out["text"]["body"].endswith("1 - Да\n2 - Нет")


def test_more_than_ten_options_numbered_text(fake):
    meta.deliver(GUEST, reply("Выберите", [(str(i), str(i)) for i in range(12)]))
    assert fake.sent[0]["type"] == "text" and "12 - 11" in fake.sent[0]["text"]["body"]


def test_button_reply_comes_back_as_text(client, fake, monkeypatch):
    seen = []
    monkeypatch.setattr(engine, "handle_reply", lambda msg, **k: seen.append(msg.text))
    msg = {"from": GUEST, "id": "wamid.b", "type": "interactive",
           "interactive": {"type": "button_reply", "button_reply": {"id": "самовывоз", "title": "Самовывоз"}}}
    lst = {"from": GUEST, "id": "wamid.l", "type": "interactive",
           "interactive": {"type": "list_reply", "list_reply": {"id": "стол №5", "title": "№5"}}}
    post(client, event(msg, lst))
    assert seen == ["самовывоз", "стол №5"]


def test_receipt_after_confirmation_is_image_with_text(fake):
    meta.deliver(GUEST, reply("Готово! Заказ №0001 передан оператору.", receipt_url="/receipt/abc.png"))
    out = fake.sent[0]
    assert out["type"] == "image"
    assert out["image"]["link"] == BASE + "/receipt/abc.png"
    assert out["image"]["caption"].startswith("Готово!")


def test_long_receipt_text_sent_as_text_then_image(fake):
    meta.deliver(GUEST, reply("Готово! " + "х" * 1500, receipt_url="/receipt/abc.png"))
    assert [m["type"] for m in fake.sent] == ["text", "image"]


def test_whole_order_over_meta_ends_with_receipt_image(client, fake):
    steps = ["Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸", "самовывоз", "нет",
             "как можно скорее, наличные", "да"]
    for i, s in enumerate(steps):
        post(client, event(text_msg(s, mid=f"wamid.o{i}")))
    assert fake.sent[-1]["type"] == "image"
    assert fake.sent[-1]["image"]["link"].startswith(BASE + "/receipt/")
    text = fake.sent[-1]["image"]["caption"] if fake.sent[-1]["image"]["caption"] != "Чек заказа" \
        else fake.sent[-2]["text"]["body"]
    assert "Заказ №" in text                     # данные заказа текстом: картинка может не дойти


# --- ошибки: бот не падает, ключ в лог не пишется -------------------------------------------

def test_send_error_logged_without_token(monkeypatch, fake, caplog):
    bad = FakeMeta(status=400, body={"error": {"code": 131030, "message": "Recipient phone number not in allowed list"}})
    monkeypatch.setattr(meta, "channel", meta.MetaChannel(transport=httpx.MockTransport(bad.handler)))
    with caplog.at_level(logging.ERROR, logger="quatathon.meta"):
        assert meta.channel.send_text(GUEST, "привет") is False
    assert "131030" in caplog.text
    assert TOKEN not in caplog.text and GUEST not in caplog.text


def test_network_error_does_not_crash(monkeypatch, fake, caplog):
    def broken(request):
        raise httpx.ConnectError("нет сети")
    monkeypatch.setattr(meta, "channel", meta.MetaChannel(transport=httpx.MockTransport(broken)))
    with caplog.at_level(logging.ERROR, logger="quatathon.meta"):
        assert meta.channel.send_text(GUEST, "привет") is False
    assert TOKEN not in caplog.text


def test_no_meta_keys_no_send_no_crash(monkeypatch, fake):
    monkeypatch.setenv("META_TOKEN", "")
    assert meta.channel.send_text(GUEST, "привет") is False
    assert fake.sent == []


# --- сервер запускается без ключей Twilio и Meta ---------------------------------------------

def test_server_starts_without_twilio_and_meta_keys(monkeypatch, tmp_path):
    for key in ("TWILIO_AUTH_TOKEN", "TWILIO_ACCOUNT_SID", "META_TOKEN", "META_APP_SECRET", "META_VERIFY_TOKEN"):
        monkeypatch.setenv(key, "")
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    with TestClient(app) as c:
        assert c.get("/health").json() == {"status": "ok"}
        assert c.post("/twilio/whatsapp", data={"MessageSid": "SM1", "Body": "привет"}).status_code == 503


# --- запасная запись номера +7 (alt_number): кабинет Meta иногда хранит номер с восьмёркой -----------

def test_alt_number_only_for_kazakh_numbers():
    assert meta.alt_number("77011234567") == "787011234567"
    assert meta.alt_number("787011234567") == ""            # уже запасной вид: дальше не меняем
    assert meta.alt_number("14155238886") == ""             # не +7
    assert meta.alt_number("7701123456") == ""              # короткий
    assert meta.alt_number("7701123456x") == ""


class ByNumber:
    """Meta принимает только номера из allowed, остальным 131030."""

    def __init__(self, allowed):
        self.allowed, self.to = set(allowed), []

    def handler(self, request):
        to = json.loads(request.content)["to"]
        self.to.append(to)
        if to in self.allowed:
            return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
        return httpx.Response(400, json={"error": {"code": 131030, "message": "not in allowed list"}})


def test_131030_retries_alt_number_and_remembers_it(monkeypatch, fake):
    monkeypatch.setattr(meta, "_alt_format", set())
    m = ByNumber({"787011234567"})
    monkeypatch.setattr(meta, "channel", meta.MetaChannel(transport=httpx.MockTransport(m.handler)))
    assert meta.channel.send_text("77011234567", "привет") is True
    assert m.to == ["77011234567", "787011234567"]
    assert meta.channel.send_text("77011234567", "ещё") is True
    assert m.to[2:] == ["787011234567"]                      # второй раз сразу в запасном виде
    assert "77011234567" not in str(meta._alt_format)       # в памяти только хеш номера


def test_alt_number_failure_is_one_retry_only(monkeypatch, fake):
    monkeypatch.setattr(meta, "_alt_format", set())
    m = ByNumber(set())
    monkeypatch.setattr(meta, "channel", meta.MetaChannel(transport=httpx.MockTransport(m.handler)))
    assert meta.channel.send_text("77011234567", "привет") is False
    assert m.to == ["77011234567", "787011234567"]
    assert meta._alt_format == set()


def test_no_retry_for_other_countries(monkeypatch, fake):
    monkeypatch.setattr(meta, "_alt_format", set())
    m = ByNumber(set())
    monkeypatch.setattr(meta, "channel", meta.MetaChannel(transport=httpx.MockTransport(m.handler)))
    assert meta.channel.send_text("14155238886", "hi") is False
    assert m.to == ["14155238886"]
