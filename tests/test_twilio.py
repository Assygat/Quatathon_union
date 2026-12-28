"""Канал Twilio: подпись, повторы, нетекстовые сообщения, лимит сообщений."""

import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from twilio.base.exceptions import TwilioRestException
from twilio.request_validator import RequestValidator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, storage  # noqa: E402
from app.templates import t  # noqa: E402
from app.channels import twilio  # noqa: E402
from app.main import app  # noqa: E402

TOKEN = "test-auth-token"
BASE = "https://example.trycloudflare.com"
URL = BASE + twilio.PATH
GUEST = "whatsapp:+77000000000"  # тестовый номер, не настоящий


class FakeMessages:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    def create(self, **kw):
        if self.error:
            raise self.error
        self.sent.append(kw)


class FakeClient:
    def __init__(self, error=None):
        self.messages = FakeMessages(error)


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", TOKEN)
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "ACtest")
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE)
    monkeypatch.setenv("TWILIO_VALIDATE_SIGNATURE", "true")
    monkeypatch.setenv("PHONE_HASH_SALT", "salt")
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    fake = FakeClient()
    monkeypatch.setattr(twilio, "channel", twilio.TwilioChannel(client=fake))
    return fake


@pytest.fixture
def client(env):
    with TestClient(app) as c:
        yield c


def params(sid="SM001", body="Сәлем! Нас двое", **extra):
    return {"MessageSid": sid, "From": GUEST, "To": "whatsapp:+14155238886", "Body": body, "NumMedia": "0", **extra}


def post(client, data, signature=None):
    sig = RequestValidator(TOKEN).compute_signature(URL, data) if signature is None else signature
    return client.post(twilio.PATH, data=data, headers={"X-Twilio-Signature": sig})


def test_reply_comes_from_engine(client, env):
    r = post(client, params())
    assert r.status_code == 200 and "<Response>" in r.text
    assert len(env.messages.sent) == 1
    sent = env.messages.sent[0]
    assert sent["from_"] == "whatsapp:+14155238886" and sent["to"] == GUEST
    assert "сумму" in sent["body"]          # «нас двое» понято, бот спрашивает бюджет


def test_bad_signature_rejected(client, env):
    assert post(client, params(), signature="forged").status_code == 403
    assert env.messages.sent == []


def test_missing_signature_rejected(client, env):
    assert client.post(twilio.PATH, data=params()).status_code == 403
    assert env.messages.sent == []


def test_signature_from_other_token_rejected(client, env):
    sig = RequestValidator("other-token").compute_signature(URL, params())
    assert post(client, params(), signature=sig).status_code == 403


def test_duplicate_message_sid_answered_once(client, env):
    assert post(client, params(sid="SM777")).status_code == 200
    assert post(client, params(sid="SM777")).status_code == 200
    assert len(env.messages.sent) == 1


def test_different_messages_both_answered(client, env):
    post(client, params(sid="SM1"))
    post(client, params(sid="SM2", body="ещё"))
    assert len(env.messages.sent) == 2      # на каждое сообщение ровно один ответ


@pytest.mark.parametrize("extra, answer", [
    ({"NumMedia": "1", "MediaUrl0": "https://api.twilio.com/media/1", "MediaContentType0": "image/webp"}, "no_text"),  # стикер
    ({"NumMedia": "1", "MediaUrl0": "https://api.twilio.com/media/2", "MediaContentType0": "audio/ogg"}, "voice_off"),  # голос без ИИ
    ({}, "no_text"),                                                                                                  # пусто
])
def test_non_text_does_not_crash(client, env, extra, answer):
    data = params(body="", **extra)
    assert post(client, data).status_code == 200
    assert env.messages.sent[0]["body"] == t("ru", answer)


def test_missing_token_means_not_configured(client, env, monkeypatch):
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "")
    assert client.post(twilio.PATH, data=params()).status_code == 503


def test_limit_reached_does_not_crash(client, env, monkeypatch, caplog):
    err = TwilioRestException(429, "https://api.twilio.com", "limit", code=twilio.LIMIT_REACHED)
    monkeypatch.setattr(twilio, "channel", twilio.TwilioChannel(client=FakeClient(error=err)))
    with caplog.at_level(logging.ERROR):
        assert post(client, params()).status_code == 200
    assert "63038" in caplog.text


def test_warning_at_40_outgoing_per_day(client, env, monkeypatch, caplog):
    monkeypatch.setenv("DAILY_MESSAGE_WARN_AT", "40")
    for _ in range(38):
        storage.count_outgoing()
    with caplog.at_level(logging.WARNING):
        post(client, params(sid="SM39"))
    assert "за сутки" not in caplog.text          # 39-е: молчим
    with caplog.at_level(logging.WARNING):
        post(client, params(sid="SM40"))
    assert "Исходящих сообщений за сутки: 40" in caplog.text


def test_phone_is_stored_only_as_hash(env):
    h = storage.hash_user(GUEST)
    assert GUEST not in h and "77000000000" not in h and len(h) == 16


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
