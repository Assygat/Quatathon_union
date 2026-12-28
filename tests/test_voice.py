"""Голосовые (CLAUDE.md 7.2) с поддельным Gemini и поддельной Meta: сеть и лимит не тратятся.

Проверяем: длинное голосовое сначала повторяем и спрашиваем «Верно?»; «да» — разбираем сказанное,
«нет» — просим повторить; короткое («самовывоз») сразу как текст; казахский; неразборчиво; нет ключа;
адрес голосом не отправляем в ИИ; не больше двух запросов к ИИ; аудио нигде не сохраняется;
скачивание из WhatsApp по токену; веб-чат /chat/api/voice.
"""

import base64
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, hours, llm, speech, storage  # noqa: E402
from app.channels import meta, web  # noqa: E402
from app.channels.base import IncomingMessage, Media  # noqa: E402
from app.main import app  # noqa: E402
from app.templates import t  # noqa: E402

AT = datetime(2026, 12, 28, 13, 0, tzinfo=hours.TZ)
AUDIO = b"RIFF-fake-wav-audio-bytes"


@pytest.fixture(autouse=True)
def ai_on(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_MODEL", "main-model")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "spare-model")
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "8")


class Fake:
    """Подставные Gemini и Meta. heard — что «распознал» Gemini; разбор текста отвечает 500 (работают правила)."""

    def __init__(self, *heard, meta_size=len(AUDIO)):
        self.heard = list(heard)
        self.meta_size = meta_size
        self.requests: list[httpx.Request] = []
        mock = httpx.MockTransport(self.handle)
        speech.transport = mock
        llm.transport = mock

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url.startswith("https://graph.facebook.com/"):
            return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/media/1", "mime_type": "audio/ogg",
                                             "file_size": self.meta_size})
        if url.startswith("https://lookaside.fbsbx.com/"):
            return httpx.Response(200, content=AUDIO)
        body = json.loads(request.content)
        if "inlineData" not in body["contents"][0]["parts"][0]:
            return httpx.Response(500)
        answer = self.heard.pop(0) if len(self.heard) > 1 else self.heard[0]
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": {"code": answer}})
        text, clear = answer if isinstance(answer, tuple) else (answer, True)
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps({"text": text, "clear": clear},
                                                                       ensure_ascii=False)}]}}],
            "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 20}})

    def ai_calls(self) -> list[httpx.Request]:
        return [r for r in self.requests if "generativelanguage" in str(r.url)]


def voice(user="guest", i=0, data=AUDIO, kind="audio/ogg"):
    return engine.handle_reply(IncomingMessage("test", f"{user}-v{i}", user, "", (Media("web:voice", kind, data),)), at=AT)


def say(text, user="guest", i=0):
    return engine.handle_reply(IncomingMessage("test", f"{user}-t{i}", user, text), at=AT)


def test_long_voice_repeats_what_was_heard_and_asks():
    fake = Fake("Хочу что-нибудь азиатское, нас двое, до 7000 тенге")
    r = voice()
    assert r.text == t("ru", "voice_confirm", heard="Хочу что-нибудь азиатское, нас двое, до 7000 тенге")
    assert [label for label, _ in r.options] == ["Да, верно", "Нет, повторю"]
    assert len(fake.ai_calls()) == 1                  # одно сообщение — один запрос к ИИ
    sent = json.loads(fake.ai_calls()[0].content)["contents"][0]["parts"][0]["inlineData"]
    assert sent == {"mimeType": "audio/ogg", "data": base64.b64encode(AUDIO).decode()}


def test_yes_runs_the_spoken_order():
    Fake("Хочу что-нибудь азиатское, нас двое, до 7000 тенге")
    voice()
    r = say("да", i=1)
    assert "Wok Point" in r.text and "Итого" in r.text
    state = storage.load_state("guest")
    assert state["voice_pending"] == "" and state["people"] == 2 and state["budget"] == 7000


def test_number_button_means_yes():
    Fake("Хочу что-нибудь азиатское, нас двое, до 7000 тенге")
    voice()
    assert "Wok Point" in say("1", i=1).text


def test_no_asks_to_repeat_and_forgets():
    Fake("Хочу пиццу на троих")
    voice()
    assert say("нет", i=1).text == t("ru", "voice_again")
    assert storage.load_state("guest")["voice_pending"] == ""


def test_new_text_instead_of_answer_replaces_voice():
    Fake("Хочу пиццу на троих")
    voice()
    r = say("нас 6 человек, казахская кухня", i=1)
    assert "Sarqyt" in r.text


def test_short_voice_is_taken_as_typed():
    fake = Fake("Хочу что-нибудь азиатское, нас двое, до 7000 тенге", "самовывоз")
    voice()
    say("да", i=1)
    before = len(fake.ai_calls())
    r = voice(i=2)
    assert "Верно?" not in r.text
    assert storage.load_state("guest")["method"] == "pickup"
    assert len(fake.ai_calls()) - before == 1         # распознать; «самовывоз» разбирают правила


def test_kazakh_voice_confirms_in_kazakh():
    Fake("Маған екі адамға бірдеңе, ащы емес")
    r = voice()
    assert r.text.startswith("Былай түсіндім: «Маған екі адамға бірдеңе, ащы емес». Дұрыс па?")
    assert [label for label, _ in r.options] == ["Иә, дұрыс", "Жоқ, қайталаймын"]


def test_unclear_voice_asks_to_repeat():
    Fake(("", False))
    assert voice().text == t("ru", "voice_unclear")
    assert storage.load_state("guest")["voice_pending"] == ""


def test_without_ai_key_bot_asks_to_type(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    fake = Fake("не важно")
    assert voice().text == t("ru", "voice_off")
    assert fake.requests == []


def test_limit_uses_spare_model_then_gives_up_politely():
    fake = Fake(429, "Хочу плов на двоих")
    assert "Хочу плов на двоих" in voice().text
    assert [str(r.url).split("models/")[1].split(":")[0] for r in fake.ai_calls()] == ["main-model", "spare-model"]
    llm.reset_cooldown()
    fake = Fake(429)
    assert voice(user="other").text == t("ru", "voice_off")
    assert len(fake.ai_calls()) == 2                  # не больше двух запросов на одно сообщение


def test_address_stage_voice_is_not_sent_to_ai():
    fake = Fake("Хочу что-нибудь азиатское, нас двое, до 7000 тенге")
    voice()
    say("да", i=1)
    say("доставка", i=2)
    assert storage.load_state("guest")["status"] == "details"
    before = len(fake.ai_calls())
    assert voice(i=3).text == t("ru", "voice_private")
    assert len(fake.ai_calls()) == before


def test_too_long_voice():
    Fake("не важно")
    assert voice(data=b"x" * (speech.MAX_BYTES + 1)).text == t("ru", "voice_too_long")


def test_audio_is_not_stored(tmp_path):
    Fake("Хочу плов на двоих")
    voice()
    con = sqlite3.connect(storage.DB)
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}").fetchall():
            assert not any(isinstance(v, bytes) and AUDIO in v for v in row)
            assert not any(isinstance(v, str) and "RIFF-fake" in v for v in row)
    outcomes = [r[0] for r in con.execute("SELECT outcome FROM llm_calls")]
    assert outcomes == ["voice_ok"]                   # токены голосовых считаются для PDF


def test_whatsapp_voice_is_downloaded_with_token(monkeypatch):
    monkeypatch.setenv("META_TOKEN", "meta-test-token")
    fake = Fake("Хочу плов на двоих")
    payload = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "77000000000", "id": "wamid.1", "type": "audio", "audio": {"id": "555", "mime_type": "audio/ogg; codecs=opus"}}]}}]}]}
    (_, msg), = meta.parse(payload)
    assert msg.media[0].url == "meta:555" and msg.media[0].data == b""
    r = engine.handle_reply(msg, at=AT)
    assert "Хочу плов на двоих" in r.text
    graph, file = fake.requests[0], fake.requests[1]
    assert str(graph.url).endswith("/555") and graph.headers["Authorization"] == "Bearer meta-test-token"
    assert file.headers["Authorization"] == "Bearer meta-test-token"
    sent = json.loads(fake.ai_calls()[0].content)["contents"][0]["parts"][0]["inlineData"]
    assert sent["mimeType"] == "audio/ogg"            # без «; codecs=opus»


def test_whatsapp_huge_voice_is_not_downloaded(monkeypatch):
    monkeypatch.setenv("META_TOKEN", "meta-test-token")
    fake = Fake("не важно", meta_size=speech.MAX_BYTES + 1)
    r = engine.handle_reply(IncomingMessage("meta", "wamid.2", "guest", "", (Media("meta:556", "audio/ogg"),)), at=AT)
    assert r.text == t("ru", "voice_too_long")
    assert not any("lookaside" in str(q.url) for q in fake.requests)


def test_foreign_audio_url_is_not_downloaded():
    fake = Fake("не важно")
    r = engine.handle_reply(IncomingMessage("test", "x1", "guest", "", (Media("https://evil.example/a.ogg", "audio/ogg"),)), at=AT)
    assert r.text == t("ru", "voice_off")
    assert fake.requests == []


def test_sticker_still_asks_for_text():
    fake = Fake("не важно")
    r = engine.handle_reply(IncomingMessage("test", "s1", "guest", "", (Media("meta:1", "image/webp"),)), at=AT)
    assert r.text == t("ru", "no_text")
    assert fake.requests == []


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(web.per_session, "allow", lambda *a, **k: True)
    monkeypatch.setattr(hours, "now", lambda: AT)       # веб-чат берёт текущее время: тест не зависит от часов
    web.per_voice.clear()
    with TestClient(app) as c:
        yield c


def test_web_voice_endpoint(client):
    Fake("Хочу что-нибудь азиатское, нас двое, до 7000 тенге")
    r = client.post("/chat/api/voice", content=AUDIO, headers={"Content-Type": "audio/wav", "X-Message-Id": "v1"})
    assert r.status_code == 200
    data = r.json()
    assert data["reply"].startswith("Понял так:")
    assert [o["label"] for o in data["options"]] == ["Да, верно", "Нет, повторю"]
    again = client.post("/chat/api/voice", content=AUDIO, headers={"Content-Type": "audio/wav", "X-Message-Id": "v1"})
    assert again.json()["duplicate"] is True         # повтор того же голосового не разбираем дважды
    yes = client.post("/chat/api/message", json={"text": "да", "id": "m2"})
    assert "Wok Point" in yes.json()["reply"]


def test_web_voice_rejects_wrong_type_size_and_spam(client):
    Fake("Хочу плов")
    assert client.post("/chat/api/voice", content=b"<html>", headers={"Content-Type": "text/html"}).status_code == 415
    big = b"x" * (speech.MAX_BYTES + 1)
    assert client.post("/chat/api/voice", content=big, headers={"Content-Type": "audio/wav"}).status_code == 413
    assert client.post("/chat/api/voice", content=b"", headers={"Content-Type": "audio/wav"}).status_code == 400
    codes = [client.post("/chat/api/voice", content=AUDIO, headers={"Content-Type": "audio/wav", "X-Message-Id": f"s{i}"}).status_code
             for i in range(8)]
    assert codes.count(200) == 6 and codes[-1] == 429  # не больше 6 голосовых в минуту: каждое — запрос к ИИ


def test_voice_dish_with_allergen_is_asked_like_text():
    """Голосом — так же, как текстом: блюдо с аллергеном не добавляем без явного «да» (правка 29.12)."""
    Fake("аллергия на орехи, хочу салат сарбон")
    voice()
    r = say("да", i=1)
    assert "В описании «Салат «Сарбон»» указано: грецкий орех, а у вас аллергия на орехи. Точно добавить?" in r.text
    assert [label for label, _ in r.options] == ["Без него", "Заменить похожим", "Да, добавить"]
    assert storage.load_state("guest")["cart"] == []
