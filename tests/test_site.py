"""Сайт-меню /menu: все 763 блюда, цены из базы, часы работы, кнопка «Заказать» ведёт в чат с этим блюдом."""

import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import engine, hours, menu, site, storage  # noqa: E402
from app.channels import web  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402

RAW = json.loads((ROOT / "data/raw/MK_Family_menu_database.json").read_text(encoding="utf-8"))
DAY = datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ)
client = TestClient(app)


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setattr(hours, "now", lambda: DAY)
    monkeypatch.setattr(web, "per_session", web.RateLimiter(per_minute=1000))
    monkeypatch.setattr(web, "per_ip", web.RateLimiter(per_minute=1000))


def data():
    return client.get("/menu/api/data").json()


class Guest:
    def __init__(self, user="menu-guest"):
        self.user, self.n = user, 0

    def __call__(self, text, at=DAY):
        self.n += 1
        return engine.handle_reply(IncomingMessage("test", f"{self.user}-{self.n}", self.user, text), at=at)

    @property
    def state(self):
        return DialogState.from_dict(storage.load_state(self.user))

    def cart_ids(self):
        return [i for i, _ in self.state.cart]


def order_text(dish_id):
    r = client.get(f"/chat/api/dish/{dish_id}")
    assert r.status_code == 200
    return r.json()["text"]


# --- данные сайта ---------------------------------------------------------------

def test_all_763_dishes_with_unique_ids():
    dishes = data()["dishes"]
    assert len(dishes) == 763
    assert len({d["id"] for d in dishes}) == 763


def test_prices_names_restaurants_match_source_json():
    source = {m["id"]: m for m in RAW["menu"]}
    dishes = data()["dishes"]
    assert {d["id"] for d in dishes} == set(source)
    for d in dishes:
        s = source[d["id"]]
        assert (d["name"], d["restaurant"], d["category"], d["price"]) == \
            (s["name"], s["restaurant"], s["category"], s["price_kzt"]), d["id"]


def test_eight_restaurants_with_hours_from_source():
    rests = {r["name"]: r for r in data()["restaurants"]}
    assert set(rests) == {r["name"] for r in RAW["restaurants"]}
    assert len(rests["Traveler's Coffee"]["branches"]) == 2
    assert {r["name"] for r in rests.values() if r["kids_menu"]} == {"NAN Cakes&Bakes", "AFSONA", "Afsona Family"}


def test_incomplete_composition_says_operator():
    dishes = {d["id"]: d for d in data()["dishes"]}
    assert dishes["MK113"]["composition_note"] == "состав уточнит оператор"      # ask_operator в тегах
    empty = [d for d in dishes.values() if not d["description"]]
    assert empty and all(d["composition_note"] for d in empty)
    assert dishes["MK063"]["composition_note"] == ""


def test_not_in_description_filter_data():
    dishes = {d["id"]: d for d in data()["dishes"]}
    assert "яйца" in dishes["MK063"]["contains"]
    assert set(data()["allergens"]) >= {"орехи", "рыба", "молочное", "глютен"}


@pytest.mark.parametrize("at, open_, closed, delivery", [
    (datetime(2026, 12, 28, 0, 30, tzinfo=hours.TZ), {"NAN Cakes&Bakes", "AFSONA", "Sarqyt"}, {"Taksim Fast Food", "Wok Point"}, False),
    (datetime(2026, 12, 28, 3, 0, tzinfo=hours.TZ), set(), {"AFSONA", "Sarqyt", "Wok Point"}, False),
    (datetime(2026, 12, 28, 9, 30, tzinfo=hours.TZ), {"NAN Cakes&Bakes", "AFSONA"}, {"Taksim Fast Food", "Sarqyt"}, False),
    (DAY, {"Taksim Fast Food", "Sarqyt", "Wok Point"}, set(), True),
])
def test_open_now_by_aktobe_time(monkeypatch, at, open_, closed, delivery):
    monkeypatch.setattr(hours, "now", lambda: at)
    d = data()
    status = {r["name"]: r["open"] for r in d["restaurants"]}
    assert all(status[r] for r in open_)
    assert not any(status[r] for r in closed)
    assert d["delivery_now"] is delivery
    assert d["now"] == at.strftime("%H:%M")


def test_closed_restaurant_shows_next_order_time(monkeypatch):
    monkeypatch.setattr(hours, "now", lambda: datetime(2026, 12, 28, 3, 0, tzinfo=hours.TZ))
    taksim = next(r for r in data()["restaurants"] if r["name"] == "Taksim Fast Food")
    assert taksim["next_order"] == "сегодня в 11:00"      # открытие 10:00 + 60 минут кухни


# --- страница ---------------------------------------------------------------

def test_page_and_static_with_csp():
    for path in ("/menu", "/menu/static/menu.css", "/menu/static/menu.js"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "default-src 'self'" in r.headers["content-security-policy"]


def test_no_foreign_photos_or_external_resources():
    html = client.get("/menu").text
    css = client.get("/menu/static/menu.css").text
    js = client.get("/menu/static/menu.js").text
    # единственная картинка страницы — наш логотип; фото блюд нет
    assert re.findall(r'<img [^>]*src="([^"]+)"', html) == ["/brand/logo/logo.svg"]
    assert "<img" not in js and "url(http" not in css
    assert not re.search(r"(src|href)=\"https?://", html)
    assert "innerHTML" not in js            # текст из базы выводим только через textContent


def test_links_between_chat_and_menu():
    chat = client.get("/chat").text
    page = client.get("/menu").text
    assert chat.count('href="/menu"') >= 2       # шапка и подсказка у примеров
    assert page.count('href="/chat"') >= 2       # шапка и «Напишите гиду»


def test_order_button_leads_to_chat_with_dish():
    js = client.get("/menu/static/menu.js").text
    assert '"/chat?cart="' in js            # корзина; одно блюдо по ?dish= чат принимает как раньше
    chat_js = client.get("/chat/static/chat.js").text
    assert "/chat/api/dish/" in chat_js


# --- «Заказать» -> чат ---------------------------------------------------------

def test_dish_text_built_by_server():
    assert order_text("MK063") == "Хочу из меню: Жареный рис с курицей, Wok Point (MK063)"
    assert order_text("mk063") == order_text("MK063")
    assert client.get("/chat/api/dish/MK999").status_code == 404
    assert client.get("/chat/api/dish/<script>").status_code == 404


def test_menu_pick_goes_into_set_from_its_restaurant():
    g = Guest()
    first = g(order_text("MK063")).text
    assert "Выбрано в меню: «Жареный рис с курицей» из Wok Point, 2 790 ₸." in first
    assert g.state.restaurant == "Wok Point"
    reply = g("нас двое, до 7000").text
    assert "MK063" in g.cart_ids()
    assert "Wok Point" in reply
    assert all(menu.get(i).restaurant == "Wok Point" for i in g.cart_ids())


def test_menu_pick_drink_is_added_and_food_for_everyone():
    drink = next(d for d in menu.all_dishes() if d.restaurant == "Taksim Fast Food" and d.course == "напиток")
    g = Guest()
    g(order_text(drink.id) + ", нас двое, до 8000")
    ids = g.cart_ids()
    assert drink.id in ids
    mains = [i for i in ids if menu.get(i).course in menu.MAIN | menu.GROUP | {"суп"}]
    assert len(mains) >= 1


def test_menu_pick_from_other_restaurant_mid_order_switches():
    g = Guest()
    g("нас двое, до 9000, турецкое")
    assert g.state.cart
    g(order_text("MK063"))
    assert g.state.restaurant == "Wok Point"
    assert "MK063" in g.cart_ids()


def test_menu_pick_blocked_by_allergy_is_explained():
    g = Guest()
    g("аллергия на яйца, нас двое, до 7000")
    reply = g(order_text("MK063")).text
    assert "MK063" not in g.cart_ids()
    assert "В описании «Жареный рис с курицей» указано: яйцо, а у вас аллергия на яйца. Точно добавить?" in reply


def test_menu_pick_over_budget_is_explained():
    g = Guest()
    reply = g(order_text("MK063") + ", нас трое, до 6000").text   # 2 790 + 2 × 1 790 > 6 000
    assert "MK063" not in g.cart_ids()
    assert "! «Жареный рис с курицей» не поместился в бюджет" in reply


def test_menu_text_without_id_is_ordinary_text():
    g = Guest()
    g("Хочу из меню: плов (MK999)")
    assert g.state.want != ["MK999"]


def test_web_chat_full_order_from_menu():
    c = TestClient(app)
    texts = [order_text("MK063"), "я один, до 5000", "самовывоз", "как можно скорее, наличные, нет", "да"]
    replies = [c.post("/chat/api/message", json={"text": m}).json() for m in texts]
    assert "Выбрано в меню" in replies[0]["reply"]
    assert replies[-1]["receipt"]
    assert "Жареный рис с курицей  ×1\n2 790 ₸" in replies[-1]["reply"]
