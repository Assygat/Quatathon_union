"""Проверка общей корзины 28.12: лимиты за одним Wi-Fi, «подбери мне» разное, 8 ресторанов,
кнопки в веб-чате, «Заказ оформлен» на странице стола, аллергия и точное название."""

import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db, menu, storage, table, table_page  # noqa: E402
from app.channels import web  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_table import BASE, Guest, runtime_db  # noqa: E402,F401


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch):
    table_page.per_ip.clear()
    table_page.per_member.clear()
    web.per_ip.clear()
    web.per_session.clear()


def request_from(peer: str, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "client": (peer, 5555), "headers": headers})


# --- 1. лимиты: 20 человек в одном Wi-Fi --------------------------------------------------

def test_20_participants_from_one_ip_poll_without_429():
    t = table.create("Wok Point", 40000, 20)
    c = TestClient(app)                                       # все запросы с одного адреса
    secrets = [c.post(f"/api/table/{t.code}/join", json={"name": f"Гость {i}"}).json()["member"] for i in range(20)]
    for _ in range(20):                                       # минута опроса раз в 3 секунды
        for s in secrets:
            r = c.get(f"/api/table/{t.code}", headers={"X-Member": s})
            assert r.status_code == 200, r.text


def test_one_participant_flooding_is_limited_alone():
    t = table.create("Wok Point", 40000, 2)
    c = TestClient(app)
    a = c.post(f"/api/table/{t.code}/join", json={"name": "Аня"}).json()["member"]
    b = c.post(f"/api/table/{t.code}/join", json={"name": "Бек"}).json()["member"]
    codes = [c.get(f"/api/table/{t.code}", headers={"X-Member": a}).status_code for _ in range(table_page.per_member.per_minute + 5)]
    assert codes[-1] == 429
    assert c.get(f"/api/table/{t.code}", headers={"X-Member": b}).status_code == 200    # сосед не страдает


def test_client_ip_behind_tunnel_or_hosting():
    assert web._client_ip(request_from("127.0.0.1", "203.0.113.7")) == "203.0.113.7"        # туннель
    assert web._client_ip(request_from("10.1.2.3", "6.6.6.6, 203.0.113.9")) == "203.0.113.9"  # хостинг дописал последний
    assert web._client_ip(request_from("8.8.4.4", "1.2.3.4")) == "8.8.4.4"          # без прокси заголовку не верим
    assert web._client_ip(request_from("8.8.4.4")) == "8.8.4.4"


def test_chat_20_guests_on_one_wifi():
    for i in range(20):
        c = TestClient(app)                                   # 20 разных гостей, один адрес
        r = c.post("/chat/api/message", json={"text": "привет", "id": f"wifi{i}"})
        assert r.status_code == 200
    assert web.per_ip.per_minute >= 200


def test_panel_login_limit_counts_real_guest_address():
    from app import panel
    panel.fails.clear()
    for _ in range(panel.PER_IP_FAILS):
        panel.fails.add(web._client_ip(request_from("127.0.0.1", "203.0.113.50")))
    assert panel.fails.blocked("203.0.113.50")
    assert not panel.fails.blocked(web._client_ip(request_from("127.0.0.1", "203.0.113.51")))  # другой гость за тем же туннелем
    panel.fails.clear()


# --- 2. «Подбери мне»: разные блюда и доля бюджета ---------------------------------------

def test_pick_gives_two_people_different_dishes_within_share():
    t = table.create("Wok Point", 10000, 2)
    a, b = table.join(t.code, "Аня"), table.join(t.code, "Бек")
    first = table.pick_for(t.code, a["member"])["added"]
    second = table.pick_for(t.code, b["member"])["added"]
    assert first[0] != second[0]                              # основное блюдо разное
    v = table.view(t.code)
    assert all(p["sum"] <= 5000 for p in v["members"])        # каждый уложился в свою долю
    assert v["total"] <= 10000


def test_pick_keeps_restrictions():
    t = table.create("Wok Point", 20000, 2)
    a = table.join(t.code, "Аня", "без острого")
    table.pick_for(t.code, a["member"])
    for line in table.view(t.code)["members"][0]["items"]:
        assert not menu.get(line["dish_id"]).spicy


# --- 3. все 8 ресторанов при создании стола ------------------------------------------------

def test_table_creation_offers_all_8_restaurants():
    g = Guest()
    g("нас 5, бюджет 40 000, создай ссылку")
    names = [label for label, _ in g.last.options]
    assert len(names) == 8 and set(names) == set(db.restaurant_names())
    r = g("8")
    assert names[7] in r and "/table/" in r


def test_cuisine_first_then_the_rest():
    g = Guest()
    g("нас 4, казахская кухня, создай общий стол")
    names = [label for label, _ in g.last.options]
    assert names[0] == "Sarqyt" and len(names) == 8


# --- 4. веб-чат: кнопки вместо ссылок, WhatsApp: текст -------------------------------------

def test_web_chat_gets_buttons_not_long_links(monkeypatch):
    monkeypatch.setattr(web.per_session, "allow", lambda *a, **k: True)
    c = TestClient(app)
    c.post("/chat/api/message", json={"text": "нас 3, бюджет 20 000, создай ссылку", "id": "t1"})
    r = c.post("/chat/api/message", json={"text": "Wok Point", "id": "t2"}).json()
    assert "/table/" not in r["reply"] and "Скопировать ссылку для друзей" in r["reply"]
    kinds = {link["kind"]: link for link in r["links"]}
    assert kinds["copy"]["label"] == "Скопировать ссылку для друзей" and re.search(r"/table/[\w-]+$", kinds["copy"]["url"])
    assert kinds["open"]["label"] == "Управлять столом" and "#key=" in kinds["open"]["url"]
    r = c.post("/chat/api/message", json={"text": "как там стол?", "id": "t3"}).json()
    assert "/table/" not in r["reply"] and r["links"][0]["kind"] == "copy"


def test_whatsapp_and_other_channels_keep_links_as_text():
    g = Guest()
    r = g("нас 3, создай ссылку из Wok Point")
    assert f"{BASE}/table/" in r and "#key=" in r and g.last.links == ()


# --- 5. после заказа страница стола пишет «Заказ оформлен» ----------------------------------

def test_table_page_after_order_says_ordered():
    g = Guest()
    code = re.search(r"/table/([\w-]+)\n", g("нас двое, создай общий стол из Wok Point")).group(1)
    a = table.join(code, "Аня", "аллергия на орехи")
    table.add(code, a["member"], next(d.id for d in menu.all_dishes() if d.restaurant == "Wok Point" and d.course == "основное"))
    g("закрыть стол")
    g("самовывоз")
    g("как можно скорее, наличные")
    g("да")
    r = TestClient(app).get(f"/api/table/{code}", headers={"X-Member": a["member"]})
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ordered" and "Заказ оформлен" in data["message"]
    assert data["members"] == [] and "Аня" not in r.text and "орех" not in r.text   # имена и ограничения удалены
    with pytest.raises(table.TableError):
        table.join(code, "Опоздавший")
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "table.js").read_text(encoding="utf-8")
    assert 's.status === "ordered"' in js


# --- 6. аллергия: точное название сразу не берём -------------------------------------------

def test_allergy_exact_name_is_asked_not_taken():
    g = Guest("fish")
    r = g("аллергия на рыбу, хочу том ям")
    assert "указано: рыба" in r and "Какое выбрать?" in r     # том-ямы Wok Point с лососем — предупредили
    assert storage.load_state("fish")["cart"] == []
    assert not any(label.startswith(("Том-ям чикен", "Том-ям,")) for label, _ in g.last.options)


def test_allergy_with_exact_doner_asks_first():
    r = Guest("nuts")("аллергия на орехи, донер из курицы")
    assert "Какое выбрать?" in r
    assert "Какое выбрать?" not in Guest("plain")("донер из курицы")   # без аллергии точное название — сразу
