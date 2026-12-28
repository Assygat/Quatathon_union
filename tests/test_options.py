"""Кнопки быстрых ответов: список отдаёт движок, кнопка шлёт обычный текст, в WhatsApp — цифры."""

import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import delivery, engine, hours, rules, storage  # noqa: E402
from app.channels import twilio, web  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402
from app.templates import OPTIONS  # noqa: E402

AT = datetime(2026, 12, 28, 17, 0, tzinfo=hours.TZ)
CASE = "Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸"


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setattr(hours, "now", lambda: AT)
    monkeypatch.setattr(web, "per_session", web.RateLimiter(per_minute=1000))
    monkeypatch.setattr(web, "per_ip", web.RateLimiter(per_minute=1000))


def send(text, user="guest", n=[0]):
    n[0] += 1
    return engine.handle_reply(IncomingMessage("test", f"m{n[0]}", user, text), at=AT)


def state(user="guest"):
    return DialogState.from_dict(storage.load_state(user))


def labels(reply):
    return [label for label, _ in reply.options]


EXPECT = {
    "delivery": lambda p, z: p.method == "delivery", "pickup": lambda p, z: p.method == "pickup",
    "no_spicy": lambda p, z: p.spicy_ok is False, "spicy": lambda p, z: p.spicy_ok is True,
    "city": lambda p, z: z == delivery.CITY, "suburb": lambda p, z: z == delivery.SUBURB,
    "asap": lambda p, z: p.time is not None and p.time.kind == "asap",
    "cash": lambda p, z: p.payment == "cash", "card": lambda p, z: p.payment == "card",
    "yes_add": lambda p, z: p.yes is True, "no_add": lambda p, z: p.yes is False,
    "yes_time": lambda p, z: p.yes is True, "yes_confirm": lambda p, z: p.yes is True,
    "change": lambda p, z: p.yes is False,
    "yes_remember": lambda p, z: p.yes is True, "no_remember": lambda p, z: p.yes is False,
}


@pytest.mark.parametrize("lang", ["ru", "kk"])
@pytest.mark.parametrize("key", list(EXPECT))
def test_every_button_text_is_understood_by_rules(lang, key):
    label, text = OPTIONS[lang][key]
    assert label and text
    assert EXPECT[key](rules.parse(text), delivery.stated_zone(text)), (lang, key, text)


def test_buttons_follow_the_order():
    r = send(CASE)
    assert labels(r) == ["Подходит", "Поменять"]                   # два шага (CLAUDE.md 5.1)
    r = send("поменять")
    # острое не просили — в наборе неострое, поэтому кнопки «Без острого» нет (она только при остром в наборе)
    assert labels(r) == ["Дешевле", "Сытнее", "Заменить блюдо"]
    r = send("без острого")
    assert "Без острого" not in labels(r) and labels(r) == ["Подходит", "Поменять"]
    r = send("подходит")
    assert labels(r) == ["Доставка", "Самовывоз"]
    r = send("доставка")
    assert {"Да, добавить", "Нет, не надо"} <= set(labels(r))      # сначала один вопрос: допродажа
    r = send("нет")
    assert {"По городу", "За город", "Как можно скорее"} <= set(labels(r))
    assert not {"Наличные", "Карта"} & set(labels(r))              # про оплату не спрашиваем: только карта
    for _, text in r.options:
        if text in ("по городу", "как можно скорее"):
            r = send(text)
    assert state().status == "details"                              # адрес кнопкой не выбрать
    r = send("ул. Тестовая 10, кв 5")
    assert state().status == "confirm" and labels(r) == ["Всё верно", "Изменить адрес", "Изменить заказ"]
    r = send("да")
    assert state().status == "done" and r.options == () and r.receipt_url


def test_change_button_opens_question():
    send(CASE); send("самовывоз"); send("нет"); send("как можно скорее, наличные")
    assert state().status == "confirm"
    send("изменить")
    assert state().status == "details"


def test_digit_means_button_from_last_answer():
    send(CASE)
    send("1")                                                       # «Подходит»
    assert state().set_step == "method" and state().method is None
    send("1")
    assert state().method == "delivery"
    r = send("2")                                                   # «Нет, не надо» на допродажу
    assert state().upsell_declined and "Да, добавить" not in labels(r)


def test_digit_is_people_when_question_is_about_people():
    r = send("что-нибудь до 5 000")
    assert labels(r) and not r.numbered                             # «Можно острое / Без острого»
    send("2")
    assert state().people == 2


def test_kazakh_guest_gets_kazakh_buttons():
    r = send("маган еки адамга бирдене керек, бес мын тенгеге дейин, ащы емес")
    assert state().lang == "kk"
    assert labels(r) == ["Ұнайды", "Өзгерту"]
    r = send("ұнайды")
    assert labels(r) == ["Жеткізу", "Өзім алып кетемін"]


def test_whatsapp_numbers_options():
    send(CASE)
    r = send("доставка")
    text = r.whatsapp_text
    assert "1 - Да, добавить" in text and "2 - Нет, не надо" in text
    first = send(CASE, user="other")
    assert first.whatsapp_text.count("1 - ") == 1                   # «1 - доставка» уже есть в тексте


def test_twilio_sends_numbered_text(monkeypatch):
    sent = []
    monkeypatch.setattr(twilio.channel, "send_text", lambda to, text: sent.append(text))
    for i, m in enumerate([CASE, "доставка"]):
        twilio._answer("whatsapp:+77000000000", IncomingMessage("twilio", f"SM{i}", "tw", m), ticket=None)
    assert "1 - Да, добавить" in sent[-1]


def test_web_returns_buttons():
    c = TestClient(app)
    data = c.post("/chat/api/message", json={"text": CASE}).json()
    assert {"label": "Подходит", "text": "подходит"} in data["options"]
    data = c.post("/chat/api/message", json={"text": "привет, как дела"}).json()
    assert isinstance(data["options"], list)
