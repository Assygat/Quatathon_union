"""Логотип и шрифт (29.12, блок 3).

11. logo.svg в шапках на жёлтом фоне (главная, панель и вход, /menu, /table, /pay, /privacy), alt="MK Family";
    на узком экране — icon.svg. logo-dark.svg — на тёмно-зелёном (низ главной).
12. icon.svg — шапка чата и аватар бота.
13. favicon, apple-touch-icon, docs/app-icon.png, design/img/icon.jpg, receipt/icon.jpg — из app-icon.png.
15. Заголовки — Rubik 900 (OFL, файл в репозитории), без курсива и без цветного слова; текст — Onest.
16. Оговорка про логотип внизу главной и в README.
"""

import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.main import app  # noqa: E402

STATIC = ROOT / "app" / "static"
DISCLAIMER = "Логотип нарисован командой для демо и не является официальным логотипом MK Family."


@pytest.mark.parametrize("name, kind", [("logo.svg", "image/svg+xml"), ("logo-dark.svg", "image/svg+xml"),
                                        ("icon.svg", "image/svg+xml"), ("icon-dark.svg", "image/svg+xml"),
                                        ("app-icon.png", "image/png")])
def test_logo_files_are_served(name, kind):
    r = TestClient(app).get(f"/brand/logo/{name}")
    assert r.status_code == 200 and r.headers["content-type"] == kind


@pytest.mark.parametrize("path", ["/brand/logo/..%2Ftokens.css", "/brand/logo/nope.svg", "/brand/logo/logo.txt"])
def test_logo_route_serves_nothing_else(path):
    assert TestClient(app).get(path).status_code == 404


@pytest.mark.parametrize("page", ["home.html", "panel.html", "menu.html", "table.html", "pay.html"])
def test_yellow_headers_use_logo_with_alt_and_icon_on_narrow_screen(page):
    html = (STATIC / page).read_text(encoding="utf-8")
    assert '<img class="logo-img" src="/brand/logo/logo.svg" alt="MK Family"' in html
    assert re.search(r'<source media="\(max-width: \d+px\)" srcset="/brand/logo/icon.svg">', html)
    assert "logo-mark\" aria-hidden" not in html and "brand-mark\" aria-hidden" not in html


def test_text_mk_family_replaced_by_logo_in_headers():
    for page in ("menu.html", "chat.html"):
        assert "<p>MK Family ·" not in (STATIC / page).read_text(encoding="utf-8")
    panel = (STATIC / "panel.html").read_text(encoding="utf-8")
    assert ">MK Family<" not in panel
    home = TestClient(app).get("/").text
    assert 'class="logo serif"' not in home


def test_privacy_and_terms_headers_use_logo():
    c = TestClient(app)
    for path in ("/privacy", "/terms"):
        text = c.get(path).text
        assert 'src="/brand/logo/logo.svg" alt="MK Family"' in text and "MK Family · демо" not in text


def test_chat_header_and_bot_avatar_use_icon():
    html = (STATIC / "chat.html").read_text(encoding="utf-8")
    assert '<img src="/brand/logo/icon.svg" alt="MK Family"' in html
    js = (STATIC / "chat.js").read_text(encoding="utf-8")
    assert 'face.src = "/brand/logo/icon.svg"' in js and '"bot-row"' in js


def test_home_footer_dark_logo_and_disclaimer():
    html = TestClient(app).get("/").text
    footer = html[html.index("<footer>"):]
    assert "/brand/logo/logo-dark.svg" in footer and "/brand/logo/icon-dark.svg" in footer
    assert DISCLAIMER in footer


def test_readme_disclaimer_and_sources():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert DISCLAIMER in readme
    assert "нарисовала команда" in readme and "3D-ролл" in readme and "Blender" in readme
    assert "Rubik" in readme and "Playfair" not in readme


def test_headings_are_rubik_900_without_italic_or_colour():
    css = TestClient(app).get("/brand/tokens.css").text
    assert '--serif:"Rubik"' in css and "fonts/Rubik.ttf" in css and "Playfair" not in css
    assert ".serif{font-family:var(--serif);font-weight:900" in css
    assert ".serif em{font-style:normal;font-weight:inherit;color:inherit}" in css
    assert (ROOT / "design/fonts/OFL-Rubik.txt").read_text(encoding="utf-8").count("SIL Open Font License") >= 1
    assert not list((ROOT / "design/fonts").glob("playfair*"))
    for name in ("home.css", "panel.css", "chat.css", "menu.css", "table.css", "pay.css"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert "font-weight: 800" not in text and "font-weight:800" not in text, name
        assert not re.search(r"h[12][^{]*em\{[^}]*color", text), name


def test_rubik_has_kazakh_letters_and_tenge():
    from PIL import ImageDraw, ImageFont
    font = ImageFont.truetype(str(ROOT / "design/fonts/Rubik.ttf"), 40)

    def shape(ch):
        im = Image.new("L", (80, 80))
        ImageDraw.Draw(im).text((10, 10), ch, font=font, fill=255)
        return im.tobytes()

    missing = shape("\ue000")
    assert all(shape(ch) != missing for ch in "ӘәҒғҚқҢңӨөҰұҮүҺһІі₸№")


def test_icons_are_made_from_app_icon():
    sizes = {"app/static/apple-touch-icon.png": (180, 180), "app/static/favicon-32.png": (32, 32),
             "docs/app-icon.png": (1024, 1024), "design/img/icon.jpg": (192, 192), "receipt/icon.jpg": (320, 320)}
    source = Image.open(ROOT / "design/logo/app-icon.png").convert("RGB")
    for path, size in sizes.items():
        im = Image.open(ROOT / path).convert("RGB")
        assert im.size == size, path
        # тот же рисунок: средний цвет почти как у исходника того же размера
        ref = source.resize(size)
        diff = sum(abs(a - b) for a, b in zip(im.resize((8, 8)).tobytes(), ref.resize((8, 8)).tobytes())) / 192
        assert diff < 12, (path, diff)
    ico = Image.open(ROOT / "app/static/favicon.ico")
    assert {(16, 16), (32, 32), (48, 48)} <= set(ico.info.get("sizes", ()))
