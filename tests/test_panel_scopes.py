"""Вход в панель для каждого ресторана (29.12, блок 5).

22. PANEL_PASSWORD видит всю сеть. PANEL_PASSWORD_TAKSIM, _WOK_POINT, _FRIDAY, _NAN, _AFSONA, _AFSONA_FAMILY,
    _SARQYT, _TRAVELERS видят только свой ресторан: заказы, разговор, чек, аналитика. Пустой пароль — вход выключен.
23. При входе выбор «Вся сеть» или ресторан, затем пароль. В шапке название ресторана.
24. Права проверяет сервер в каждом запросе, на чужой заказ 404. AFSONA и Afsona Family не путаются.
"""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import menu, orders, panel, storage  # noqa: E402
from app.config import PANEL_SCOPES, PANEL_VARS  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_panel import H, PASSWORD, delivery_order, runtime_db  # noqa: E402,F401

AFSONA_PW, FAMILY_PW, TAKSIM_PW = "afsona-secret-1", "family-secret-2", "taksim-secret-3"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def passwords(monkeypatch):
    monkeypatch.setenv("PANEL_PASSWORD_AFSONA", AFSONA_PW)
    monkeypatch.setenv("PANEL_PASSWORD_AFSONA_FAMILY", FAMILY_PW)
    monkeypatch.setenv("PANEL_PASSWORD_TAKSIM", TAKSIM_PW)


def order_in(restaurant: str, base: int) -> int:
    """Заказ в другом ресторане: копия настоящего заказа с блюдом этого ресторана."""
    payload = dict(storage.get_order(base))
    payload.pop("total")
    d = next(x for x in menu.all_dishes() if x.restaurant == restaurant)
    payload.update(restaurant=restaurant, items=[{"id": d.id, "name": d.name, "price": d.price, "qty": 1,
                                                  "restaurant": restaurant}])
    order_id = storage.save_order("guest", d.price, payload)
    orders.start(order_id, "guest", "test")
    return order_id


@pytest.fixture
def three():
    taksim = delivery_order()
    return {"Taksim Fast Food": taksim, "AFSONA": order_in("AFSONA", taksim),
            "Afsona Family": order_in("Afsona Family", taksim)}


def login(scope: str, password: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/panel/login", json={"password": password, "scope": scope}, headers=H)
    assert r.status_code == 200, r.text
    return c


def ids(c, query="") -> set[int]:
    r = c.get("/api/panel/orders" + query)
    assert r.status_code == 200
    return {int(o["number"]) for o in r.json()["orders"]}


# --- 22. какие пароли ------------------------------------------------------------------------------

def test_every_restaurant_has_its_variable_and_names_match_the_menu():
    names = {name for _, name in PANEL_SCOPES if name}
    from app import db
    assert names == set(db.restaurant_names())
    assert [var for _, var in PANEL_VARS] == ["PANEL_PASSWORD", "PANEL_PASSWORD_TAKSIM", "PANEL_PASSWORD_WOK_POINT",
                                              "PANEL_PASSWORD_FRIDAY", "PANEL_PASSWORD_NAN", "PANEL_PASSWORD_AFSONA",
                                              "PANEL_PASSWORD_AFSONA_FAMILY", "PANEL_PASSWORD_SARQYT",
                                              "PANEL_PASSWORD_TRAVELERS"]


def test_env_example_lists_all_panel_passwords_empty():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for _, var in PANEL_VARS:
        assert f"\n{var}=\n" in text + "\n"


def test_scopes_list_only_enabled_logins_without_passwords(monkeypatch):
    r = TestClient(app).get("/api/panel/scopes")
    assert r.status_code == 200
    scopes = r.json()["scopes"]
    assert [s["key"] for s in scopes] == ["ALL", "TAKSIM", "AFSONA", "AFSONA_FAMILY"]
    assert scopes[0]["name"] == "Вся сеть" and scopes[2]["name"] == "AFSONA" and scopes[3]["name"] == "Afsona Family"
    assert PASSWORD not in r.text and AFSONA_PW not in r.text


def test_only_restaurant_password_set_panel_works(monkeypatch):
    monkeypatch.setenv("PANEL_PASSWORD", "")
    assert TestClient(app).get("/panel").status_code == 200
    assert [s["key"] for s in TestClient(app).get("/api/panel/scopes").json()["scopes"]] == \
        ["TAKSIM", "AFSONA", "AFSONA_FAMILY"]
    r = TestClient(app).post("/api/panel/login", json={"password": "", "scope": "ALL"}, headers=H)
    assert r.status_code == 401                # пустой общий пароль: вход на всю сеть выключен


def test_all_empty_panel_is_off(monkeypatch):
    for _, var in PANEL_VARS:
        monkeypatch.setenv(var, "")
    assert TestClient(app).get("/panel").status_code == 404
    assert TestClient(app).get("/api/panel/scopes").status_code == 404


def test_disabled_restaurant_login_refused():
    r = TestClient(app).post("/api/panel/login", json={"password": "", "scope": "SARQYT"}, headers=H)
    assert r.status_code == 401
    r = TestClient(app).post("/api/panel/login", json={"password": PASSWORD, "scope": "SARQYT"}, headers=H)
    assert r.status_code == 401


def test_wrong_scope_password_refused_and_counted():
    c = TestClient(app)
    for _ in range(panel.PER_IP_FAILS):
        assert c.post("/api/panel/login", json={"password": FAMILY_PW, "scope": "AFSONA"}, headers=H).status_code == 401
    assert c.post("/api/panel/login", json={"password": AFSONA_PW, "scope": "AFSONA"}, headers=H).status_code == 429


def test_unknown_scope_refused():
    r = TestClient(app).post("/api/panel/login", json={"password": PASSWORD, "scope": "../ALL"}, headers=H)
    assert r.status_code == 401


# --- 23. что видно после входа ----------------------------------------------------------------------

def test_network_login_sees_all(three):
    c = login("ALL", PASSWORD)
    me = c.get("/api/panel/me").json()
    assert me["scope"] is None and me["title"] == "Вся сеть" and len(me["restaurants"]) == 8
    assert ids(c) == set(three.values())
    assert ids(c, "?restaurant=AFSONA") == {three["AFSONA"]}


def test_old_login_without_scope_is_network(three):
    c = TestClient(app)
    assert c.post("/api/panel/login", json={"password": PASSWORD}, headers=H).status_code == 200
    assert ids(c) == set(three.values())


@pytest.mark.parametrize("scope, pw, name", [("AFSONA", AFSONA_PW, "AFSONA"),
                                             ("AFSONA_FAMILY", FAMILY_PW, "Afsona Family"),
                                             ("TAKSIM", TAKSIM_PW, "Taksim Fast Food")])
def test_restaurant_login_sees_only_its_orders(three, scope, pw, name):
    c = login(scope, pw)
    me = c.get("/api/panel/me").json()
    assert me == {"restaurants": [name], "scope": name, "title": name}
    assert ids(c) == {three[name]}
    assert ids(c, "?restaurant=" + name.replace("&", "%26")) == {three[name]}


def test_afsona_and_afsona_family_do_not_mix(three):
    a, f = login("AFSONA", AFSONA_PW), login("AFSONA_FAMILY", FAMILY_PW)
    assert ids(a) == {three["AFSONA"]} and ids(f) == {three["Afsona Family"]}
    assert a.get("/api/panel/orders?restaurant=Afsona%20Family").status_code == 404
    assert f.get("/api/panel/orders?restaurant=AFSONA").status_code == 404


def test_password_of_one_restaurant_does_not_open_another():
    r = TestClient(app).post("/api/panel/login", json={"password": AFSONA_PW, "scope": "AFSONA_FAMILY"}, headers=H)
    assert r.status_code == 401


# --- 24. сервер проверяет каждый запрос ------------------------------------------------------------

def test_foreign_order_is_404_everywhere(three):
    c = login("AFSONA", AFSONA_PW)
    other = three["Afsona Family"]
    assert c.post(f"/api/panel/orders/{other}", json={"to": "accepted", "fee": 0}, headers=H).status_code == 404
    assert c.post(f"/api/panel/orders/{other}", json={"to": "accepted", "fee": 0, "restaurant": "Afsona Family"},
                  headers=H).status_code == 404
    assert c.get(f"/api/panel/orders/{other}/talk").status_code == 404
    assert c.post(f"/api/panel/orders/{other}/talk", json={"text": "привет"}, headers=H).status_code == 404
    assert c.post(f"/api/panel/orders/{other}/talk/release", headers=H).status_code == 404
    assert c.post(f"/api/panel/orders/{other}/receipt", headers=H).status_code == 404
    assert c.post(f"/api/panel/orders/{other}/keep", headers=H).status_code == 404
    assert orders.get(other)["status"] == orders.NEW              # чужой заказ не тронут


def test_own_order_can_be_moved(three):
    c = login("AFSONA", AFSONA_PW)
    own = three["AFSONA"]
    r = c.post(f"/api/panel/orders/{own}", json={"to": "accepted", "fee": 600}, headers=H)
    assert r.status_code == 200 and orders.get(own)["status"] == orders.ACCEPTED
    assert c.get(f"/api/panel/orders/{own}/talk").status_code == 200


def test_stats_only_own_restaurant(three):
    c = login("TAKSIM", TAKSIM_PW)
    s = c.get("/api/panel/stats").json()
    assert s["orders"] == 1 and s["network"] is False
    assert {p["restaurant"] for p in s["popular"]} == {"Taksim Fast Food"}
    assert s["not_found"] == [] and s["handoffs"] == []            # общие на сеть — только для входа на всю сеть
    assert c.get("/api/panel/stats?restaurant=AFSONA").status_code == 404
    net = login("ALL", PASSWORD).get("/api/panel/stats").json()
    assert net["orders"] == 3 and net["network"] is True


def test_handoffs_count_hidden_for_restaurant(three):
    storage.save_handoff("guest", "гость попросил оператора")
    assert login("TAKSIM", TAKSIM_PW).get("/api/panel/orders").json()["handoffs"] == 0
    assert login("ALL", PASSWORD).get("/api/panel/orders").json()["handoffs"] == 1


def test_changed_restaurant_password_ends_its_sessions(three, monkeypatch):
    c = login("AFSONA", AFSONA_PW)
    monkeypatch.setenv("PANEL_PASSWORD_AFSONA", "new-afsona-secret")
    assert c.get("/api/panel/orders").status_code == 401


def test_cookie_scope_cannot_be_swapped(three):
    c = login("AFSONA", AFSONA_PW)
    value = c.cookies.get(panel.COOKIE)
    exp, nonce, scope, sig = value.split(".")
    assert scope == "AFSONA"
    forged = TestClient(app)
    forged.cookies.set(panel.COOKIE, f"{exp}.{nonce}.ALL.{sig}")
    assert forged.get("/api/panel/orders").status_code == 401
    forged.cookies.set(panel.COOKIE, f"{exp}.{nonce}.AFSONA_FAMILY.{sig}")
    assert forged.get("/api/panel/orders").status_code == 401


def test_session_signed_by_restaurant_password():
    good = panel.make_session(AFSONA_PW, scope="AFSONA")
    assert panel.session_scope(good) == "AFSONA"
    assert panel.session_scope(panel.make_session(FAMILY_PW, scope="AFSONA")) is None
    assert panel.session_scope(panel.make_session(AFSONA_PW, scope="SARQYT")) is None      # вход выключен
    assert panel.session_scope("1.2.3") is None


# --- страница входа ----------------------------------------------------------------------------------

def test_login_page_has_scope_choice_and_header_place():
    html = (ROOT / "app/static/panel.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/panel.js").read_text(encoding="utf-8")
    assert '<label for="scope">Что открыть</label>' in html and '<select id="scope"' in html
    assert html.index('id="scope"') < html.index('id="password"')        # сначала выбор, потом пароль
    assert 'id="place"' in html
    assert "/api/panel/scopes" in js and "scope }" in js
    assert '$("place").textContent = ui.scope' in js
