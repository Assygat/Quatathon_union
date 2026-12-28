"""Страницы для Meta (/privacy, /terms) и иконка сайта на всех страницах."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.main import app  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("CONTACT_EMAIL", raising=False)
    with TestClient(app) as c:
        yield c


def test_privacy_page_says_what_bot_really_does(client):
    r = client.get("/privacy")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    page = r.text
    for must in ("Политика конфиденциальности", "хеш", "забудь меня", "Google Gemini", "Meta", "вымышленный адрес"):
        assert must in page, must
    assert "Почта для связи" not in page          # CONTACT_EMAIL не задан — адреса нет


def test_terms_page_is_demo_and_links_privacy(client):
    r = client.get("/terms")
    assert r.status_code == 200
    assert "не настоящий сервис" in r.text and "деньги не списываются" in r.text
    assert 'href="/privacy"' in r.text


def test_contact_email_is_escaped(client, monkeypatch):
    monkeypatch.setenv("CONTACT_EMAIL", "<b>team@example.com</b>")
    page = client.get("/privacy").text
    assert "&lt;b&gt;team@example.com&lt;/b&gt;" in page and "<b>team@example.com</b>" not in page


@pytest.mark.parametrize("path, kind", [("/favicon.ico", "image/x-icon"), ("/favicon-32.png", "image/png"),
                                        ("/apple-touch-icon.png", "image/png")])
def test_icons_are_served(client, path, kind):
    r = client.get(path)
    assert r.status_code == 200 and r.headers["content-type"] == kind and len(r.content) > 500


def test_icons_are_made_from_app_icon():
    from PIL import Image
    assert (ROOT / "docs" / "app-icon.png").exists()
    assert Image.open(ROOT / "app" / "static" / "favicon-32.png").size == (32, 32)
    assert Image.open(ROOT / "app" / "static" / "apple-touch-icon.png").size == (180, 180)


@pytest.mark.parametrize("path", ["/chat", "/menu", "/privacy", "/terms"])
def test_pages_link_the_icon(client, path):
    page = client.get(path).text
    assert 'href="/favicon.ico"' in page and 'href="/apple-touch-icon.png"' in page


@pytest.mark.parametrize("name", ["chat", "menu", "panel", "pay", "table"])
def test_every_html_page_links_the_icon(name):
    page = (ROOT / "app" / "static" / f"{name}.html").read_text(encoding="utf-8")
    assert 'href="/favicon.ico"' in page and 'href="/favicon-32.png"' in page
