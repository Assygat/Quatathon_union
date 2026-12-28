"""Отзывы (CLAUDE.md 7.8): только ссылки на 2ГИС и Google Maps, без пересказа и рейтингов."""

import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db, reviews, rules  # noqa: E402
from app.channels import web  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_table import Guest, runtime_db  # noqa: E402,F401

GOOGLE = re.compile(r"^https://www\.google\.com/maps/search/\?api=1&query=\S+$")
TWOGIS = re.compile(r"^https://2gis\.kz/aktobe/search/\S+$")


@pytest.mark.parametrize("text", ["какие отзывы?", "что пишут плохого?", "рейтинг Wok Point", "Sarqyt туралы пікірлер",
                                  "Отзывы"])
def test_review_questions_are_recognised(text):
    assert "reviews" in rules.parse(text).intents


def test_every_branch_has_both_links():
    for name in db.restaurant_names():
        buttons = reviews.buttons(name)
        assert TWOGIS.match(buttons[0]["url"]) and all(GOOGLE.match(b["url"]) for b in buttons[1:])
    assert len(reviews.buttons("Traveler's Coffee")) == 3                 # 2ГИС + два филиала в Google


def test_without_restaurant_bot_asks_which_with_8_buttons():
    g = Guest("r1")
    r = g("какие отзывы?")
    assert "о каком ресторане" in r and len(g.last.options) == 8
    r = g("2")
    assert f"Отзывы о {db.restaurant_names()[1]}" in r


def test_restaurant_from_order_context():
    g = Guest("r2")
    g("хочу плов из AFSONA, двое")
    r = g("что пишут о них плохого?")
    assert "Отзывы о AFSONA" in r and "2gis.kz/aktobe/search/AFSONA" in r


def test_no_retold_reviews_or_invented_rating():
    r = Guest("r3")("какие отзывы у Wok Point?")
    text = r.split("http")[0]
    assert not re.search(r"\d[,.]\d|★|из 5|\d+ отзыв", text)                 # ни рейтинга, ни числа отзывов
    assert "не пересказываю" in text


def test_web_chat_gets_buttons(monkeypatch):
    monkeypatch.setattr(web.per_session, "allow", lambda *a, **k: True)
    data = TestClient(app).post("/chat/api/message", json={"text": "отзывы о Sarqyt", "id": "rv"}).json()
    assert "http" not in data["reply"]
    labels = [link["label"] for link in data["links"]]
    assert labels == ["Открыть в 2ГИС", "Открыть в Google Maps"]


def test_whatsapp_gets_links_as_text():
    r = Guest("r4")("отзывы о Friday")
    assert "Открыть в 2ГИС: https://2gis.kz/aktobe/search/Friday" in r and "Открыть в Google Maps: https://www.google.com/maps/" in r


def test_menu_site_shows_review_links():
    data = TestClient(app).get("/menu/api/data").json()
    for r in data["restaurants"]:
        urls = [link["url"] for link in r["reviews"]]
        assert any(TWOGIS.match(u) for u in urls) and any(GOOGLE.match(u) for u in urls)


def test_menu_review_labels_are_short_but_keep_branch():
    """На /menu адрес уже в карточке: подписи «2ГИС» и «Google Maps · 52а», ссылки те же."""
    full = reviews.buttons("Traveler's Coffee")
    short = reviews.buttons("Traveler's Coffee", "2ГИС", "Google Maps", short=True)
    assert [b["label"] for b in short] == ["2ГИС", "Google Maps · 67", "Google Maps · 52а"]
    assert [b["url"] for b in short] == [b["url"] for b in full]
