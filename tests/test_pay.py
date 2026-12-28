"""Имитация оплаты /pay/<код> (CLAUDE.md 7.8): один раз, только принятый заказ, без полей карты и банков."""

import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import orders  # noqa: E402
from app.main import app  # noqa: E402
from tests.test_panel import BASE, delivery_order, pickup_order, runtime_db  # noqa: E402,F401

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def accepted(user="guest", fee=800) -> dict:
    oid = delivery_order(user)
    return orders.advance(oid, "accepted", fee=fee)


def test_link_and_amount_come_after_acceptance():
    row = accepted()
    note = orders.take_pending("guest")[0].text
    link = re.search(rf"{BASE}(/pay/[\w-]+)", note).group(1)
    c = TestClient(app)
    page = c.get(link)
    assert page.status_code == 200 and "ИМИТАЦИЯ ОПЛАТЫ" in page.text and "Деньги не списываются" in page.text
    info = c.get("/api" + link).json()
    assert info["to_pay"] == info["total"] + 800 == 2890 + 800 and info["fee"] == 800 and not info["paid"]
    assert "address" not in info                              # на странице оплаты нет данных гостя
    assert row["pay_token"] in link


def test_pay_once_then_second_time_refused():
    token = accepted()["pay_token"]
    c = TestClient(app)
    r = c.post(f"/api/pay/{token}")
    assert r.status_code == 200 and r.json()["paid"]
    r = c.post(f"/api/pay/{token}")
    assert r.status_code == 409 and r.json()["code"] == "already_paid"
    texts = [n.text for n in orders.take_pending("guest")]
    assert any("Оплата заказа №" in t and "(имитация)" in t for t in texts)
    assert sum("Оплата заказа" in t for t in texts) == 1        # гость получил одно уведомление


def test_rejected_order_cannot_be_paid():
    row = accepted()
    orders.advance(row["order_id"], "rejected", reason="закончилась курица")
    r = TestClient(app).post(f"/api/pay/{row['pay_token']}")
    assert r.status_code == 409 and r.json()["code"] == "rejected"
    assert TestClient(app).get(f"/api/pay/{row['pay_token']}").json()["rejected"]


def test_new_order_has_no_payment_link_yet_and_cash_never():
    oid = delivery_order()
    assert orders.get(oid)["pay_token"] is None               # до принятия ссылки нет
    cash = pickup_order()
    row = orders.advance(cash, "accepted")
    assert row["pay_token"] is None
    assert "/pay/" not in orders.take_pending("guest2")[0].text


@pytest.mark.parametrize("token", ["short", "../../etc/passwd", "a" * 100, "x" * 16])
def test_unknown_or_bad_links(token):
    c = TestClient(app)
    assert c.get(f"/api/pay/{token}").status_code == 404
    assert c.post(f"/api/pay/{token}").status_code in (404, 405)


def test_qr_points_to_the_page():
    token = accepted()["pay_token"]
    r = TestClient(app).get(f"/pay/{token}/qr.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and b"<svg" in r.content


def test_page_has_no_card_fields_and_no_bank_brands():
    text = "".join((STATIC / f).read_text(encoding="utf-8") for f in ("pay.html", "pay.css", "pay.js")).lower()
    assert "<input" not in text and "createelement(\"input" not in text
    for word in ("kaspi", "каспи", "halyk", "халык", "cvv", "cvc", "номер карты", "card number"):
        assert word not in text
    assert "имитация оплаты" in text
