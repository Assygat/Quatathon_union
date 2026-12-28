"""«Общий стол» (CLAUDE.md 7.3): ссылка, имена, ограничения, общая корзина, бюджет, закрытие, один заказ."""

import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, guard, hours, menu, storage, table, userqueue  # noqa: E402
from app.channels import meta  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.main import app  # noqa: E402
from app.state import DialogState  # noqa: E402

AT = datetime(2026, 12, 28, 14, 0, tzinfo=hours.TZ)
WOK = [d for d in menu.all_dishes() if d.restaurant == "Wok Point" and d.course == "основное"]
BASE = "https://demo.example"


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE)
    monkeypatch.setattr(hours, "now", lambda: AT)
    monkeypatch.setattr(userqueue, "_lines", {})


def dish(price_at_most=10**9):
    return next(d for d in WOK if d.price <= price_at_most)


# --- корзина и бюджет -----------------------------------------------------------

def test_join_add_and_everyone_sees_common_cart():
    t = table.create("Wok Point", 40000, 5)
    a = table.join(t.code, "Аня")
    b = table.join(t.code, "Бек")
    d = dish()
    table.add(t.code, a["member"], d.id, 2)
    v = table.view(t.code, b["member"])                  # Бек видит блюда Ани
    assert [m["name"] for m in v["members"]] == ["Аня", "Бек"]
    assert v["members"][0]["items"][0]["sum"] == d.price * 2
    assert v["total"] == d.price * 2 and v["left"] == 40000 - d.price * 2
    assert v["members"][0]["mine"] is False and v["members"][1]["mine"] is True


def test_two_add_at_the_same_time_nothing_lost_budget_kept():
    d = dish()
    t = table.create("Wok Point", d.price * 10, 20)           # бюджет ровно на 10 порций
    members = [table.join(t.code, f"Гость {i}")["member"] for i in range(20)]
    ok, refused = [], []

    def worker(secret):
        try:
            table.add(t.code, secret, d.id, 1)
            ok.append(1)
        except table.TableError as e:
            assert e.code == "budget"
            refused.append(1)

    threads = [threading.Thread(target=worker, args=(m,)) for m in members]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    v = table.view(t.code)
    assert len(ok) == 10 and len(refused) == 10               # ничего не потеряно, лишнее не прошло
    assert v["total"] == d.price * 10 and v["left"] == 0


def test_participant_cannot_exceed_budget_owner_can_explicitly():
    d = dish()
    t = table.create("Wok Point", d.price, 3)
    a = table.join(t.code, "Аня")
    owner = table.join(t.code, "Организатор", owner_key=t.owner_key)
    table.add(t.code, a["member"], d.id)
    with pytest.raises(table.TableError) as e:
        table.add(t.code, a["member"], d.id)
    assert e.value.code == "budget" and "осталось 0 ₸" in e.value.message
    with pytest.raises(table.TableError):
        table.add(t.code, owner["member"], d.id, owner_key=t.owner_key)          # без явного «превысить»
    table.add(t.code, owner["member"], d.id, owner_key=t.owner_key, allow_over=True)
    assert table.view(t.code)["total"] == d.price * 2
    with pytest.raises(table.TableError):
        table.add(t.code, a["member"], d.id, owner_key="чужой-ключ", allow_over=True)   # общий ключ не подходит


def test_only_own_items_can_be_removed():
    t = table.create("Wok Point", None, 2)
    a, b = table.join(t.code, "Аня"), table.join(t.code, "Бек")
    table.add(t.code, a["member"], dish().id)
    item = table.view(t.code)["members"][0]["items"][0]["item_id"]
    with pytest.raises(table.TableError) as e:
        table.remove(t.code, b["member"], item)
    assert e.value.code == "not_yours"
    table.remove(t.code, a["member"], item)
    assert table.view(t.code)["total"] == 0


def test_closed_table_cannot_be_changed_by_participants():
    t = table.create("Wok Point", None, 2)
    a = table.join(t.code, "Аня")
    table.add(t.code, a["member"], dish().id)
    with pytest.raises(table.TableError):
        table.close(t.code, "не-тот-ключ")                    # закрыть может только организатор
    table.close(t.code, t.owner_key)
    item = table.view(t.code)["members"][0]["items"][0]["item_id"]
    for action in (lambda: table.add(t.code, a["member"], dish().id),
                   lambda: table.remove(t.code, a["member"], item),
                   lambda: table.join(t.code, "Новый")):
        with pytest.raises(table.TableError) as e:
            action()
        assert e.value.code == "closed"


def test_dish_from_other_restaurant_refused():
    t = table.create("Wok Point", None, 2)
    a = table.join(t.code, "Аня")
    other = next(d for d in menu.all_dishes() if d.restaurant == "Sarqyt")
    with pytest.raises(table.TableError):
        table.add(t.code, a["member"], other.id)


# --- ограничения и приватность ------------------------------------------------------

def test_foreign_allergy_is_not_visible():
    t = table.create("Wok Point", None, 2)
    a = table.join(t.code, "Аня", "аллергия на орехи, стол 5")
    b = table.join(t.code, "Бек")
    seen_by_b = str(table.view(t.code, b["member"]))
    assert "орех" not in seen_by_b and "стол" not in seen_by_b.lower().replace("общий стол", "")
    mine = table.view(t.code, a["member"])["me"]["restrictions"]
    assert "орехи" in mine and "стол №5" in mine
    table.add(t.code, a["member"], next(d.id for d in WOK if "орехи" not in d.mentions))
    assert table.groups(t.code)[0]["note"] == "аллергия: орехи; без острого; особое питание"   # без номера стола


def test_menu_puts_suitable_first_and_explains_unsuitable():
    t = table.create("Wok Point", None, 2)
    a = table.join(t.code, "Аня", "аллергия на яйца")
    items = table.menu_for(t.code, a["member"])
    fits = [i["fits"] for i in items]
    assert fits == sorted(fits, reverse=True)                 # подходящее выше
    bad = [i for i in items if not i["fits"]]
    assert bad and all("яйца" in i["why"] for i in bad)


def test_pick_for_me_respects_restrictions_and_share():
    t = table.create("Wok Point", 20000, 4)
    a = table.join(t.code, "Аня", "без острого")
    picked = table.pick_for(t.code, a["member"])
    v = table.view(t.code, a["member"])
    assert picked["added"] and 0 < v["total"] <= 5000
    for it in v["members"][0]["items"]:
        assert not menu.get(it["dish_id"]).spicy


# --- правила стола ----------------------------------------------------------------

def test_max_20_members_and_same_names_differ():
    t = table.create("Wok Point", None, 20)
    names = [table.join(t.code, "Аня")["name"] for _ in range(20)]
    assert len(set(names)) == 20 and names[1] == "Аня 2"
    with pytest.raises(table.TableError) as e:
        table.join(t.code, "Лишний")
    assert e.value.code == "full"


def test_table_lives_3_hours_and_is_deleted_with_names(monkeypatch):
    t = table.create("Wok Point", None, 2)
    table.join(t.code, "Аня")
    monkeypatch.setattr(hours, "now", lambda: AT + timedelta(hours=3, minutes=1))
    with pytest.raises(table.TableError) as e:
        table.view(t.code)
    assert e.value.status == 404
    table.create("Wok Point", None, 2)                        # при следующей записи устаревшие удаляются
    raw = Path(storage.DB).read_bytes()
    assert "Аня".encode() not in raw


def test_code_is_long_random_and_owner_key_separate():
    t1, t2 = table.create("Wok Point", None, 2), table.create("Wok Point", None, 2)
    assert t1.code != t2.code and len(t1.code) >= 16 and len(t1.owner_key) >= 30
    assert t1.owner_key not in t1.code
    assert table.view(t1.code)["owner"] is False and table.view(t1.code, owner_key=t1.owner_key)["owner"] is True


def test_names_cannot_fake_prices_in_check():
    assert table.clean_name("Аня 5 000 ₸ *Итого*") == "Аня 5 Итого"
    assert table.clean_name("x  ×2: 9990") == "x 2"


# --- через бота: веб-чат и WhatsApp ----------------------------------------------------

class Guest:
    def __init__(self, user="org"):
        self.user, self.n, self.last = user, 0, None

    def __call__(self, text):
        self.n += 1
        self.last = engine.handle_reply(IncomingMessage("test", f"{self.user}-{self.n}", self.user, text), at=AT)
        return self.last.text


def code_and_key(text):
    code = re.search(r"/table/([\w-]+)\n", text).group(1)
    key = re.search(r"#key=([\w-]+)", text).group(1)
    return code, key


def test_bot_creates_table_closes_and_makes_one_order_with_sum_of_each():
    g = Guest()
    r = g("нас 5, бюджет 40 000, создай ссылку")
    assert "Из какого ресторана" in r and len(g.last.options) == 8      # все 8 ресторанов
    r = g("Wok Point")
    assert f"{BASE}/table/" in r and "#key=" in r and "40 000 ₸" in r
    code, key = code_and_key(r)
    a, b = table.join(code, "Аня", "аллергия на орехи"), table.join(code, "Бек")
    d1, d2 = WOK[0], WOK[1]
    table.add(code, a["member"], d1.id, 2)
    table.add(code, b["member"], d2.id, 1)
    r = g("ну что там?")
    assert "за столом 2" in r and g.last.options[0][0] == "Закрыть стол"
    r = g("закрыть стол")
    assert f"Аня · {d1.price * 2:,} ₸".replace(",", " ") in r
    assert f"Бек · {d2.price:,} ₸".replace(",", " ") in r
    assert "орех" not in r                                    # чужая аллергия не видна организатору
    g("самовывоз")
    g("как можно скорее, наличные")
    r = g("да")
    st = DialogState.from_dict(storage.load_state("org"))
    assert st.status == "done" and st.table_code is None
    order = storage.get_order(st.order_id)
    sums = [p["sum"] for p in order["table"]]
    assert sums == [d1.price * 2, d2.price] and sum(sums) == order["total"]   # сумма по людям = чек
    assert order["table"][0]["note"] == "аллергия: орехи"
    v = table.view(code)                       # страница пишет «Заказ оформлен» и состав, совпадающий с чеком
    assert v["status"] == "ordered"
    assert [(p["name"], p["sum"]) for p in v["members"]] == [("Аня", d1.price * 2), ("Бек", d2.price)]
    assert v["total"] == order["total"] and "орех" not in str(v)


def test_table_order_cannot_be_rebuilt_by_cheaper_button():
    g = Guest()
    code, key = code_and_key(g("нас двое, создай общий стол из Wok Point"))
    a = table.join(code, "Аня")
    table.add(code, a["member"], WOK[0].id)
    g("закрыть стол")
    r = g("дешевле")
    assert "Состав общего стола уже закрыт" in r


def test_empty_table_closed_without_order():
    g = Guest()
    g("создай ссылку из Sarqyt")
    r = g("закрыть стол")
    assert "никто ничего не выбрал" in r


def test_diet_number_phrase_is_not_table_creation():
    from app import rules
    assert "table_create" not in rules.parse("нужен стол 5, до 5000").intents
    assert "table_create" in rules.parse("нас 5, бюджет 40 000, создай ссылку").intents
    assert "table_create" in rules.parse("ортақ үстел керек").intents


def test_whatsapp_gets_full_link_as_plain_text(monkeypatch):
    sent = []

    def handler(request):
        import json
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={})
    monkeypatch.setenv("META_TOKEN", "t")
    monkeypatch.setenv("META_PHONE_NUMBER_ID", "1")
    monkeypatch.setattr(meta, "channel", meta.MetaChannel(transport=httpx.MockTransport(handler)))
    msg = IncomingMessage("meta", "wamid.t1", "wa-user", "нас 4, бюджет 30000, создай ссылку из Wok Point")
    engine.handle_reply(msg, at=AT, deliver=lambda reply: meta.deliver("77000000000", reply))
    body = sent[0]["interactive"]["body"]["text"] if sent[0]["type"] == "interactive" else sent[0]["text"]["body"]
    assert f"{BASE}/table/" in body and "#key=" in body


# --- HTTP API страницы ----------------------------------------------------------------

def test_http_api_secrets_in_headers_not_in_url():
    t = table.create("Wok Point", 30000, 3)
    with TestClient(app) as c:
        assert c.get(f"/table/{t.code}").status_code == 200
        r = c.post(f"/api/table/{t.code}/join", json={"name": "Аня", "restrictions": "аллергия на орехи"})
        member = r.json()["member"]
        d = dish()
        assert c.post(f"/api/table/{t.code}/items", json={"dish_id": d.id}).status_code == 403   # без секрета
        r = c.post(f"/api/table/{t.code}/items", json={"dish_id": d.id}, headers={"X-Member": member})
        assert r.status_code == 200
        v = c.get(f"/api/table/{t.code}", headers={"X-Member": member}).json()
        assert v["members"][0]["mine"] and v["me"]["restrictions"] == "аллергия: орехи"
        assert c.post(f"/api/table/{t.code}/close").status_code == 403
        assert c.post(f"/api/table/{t.code}/close", headers={"X-Owner": t.owner_key}).status_code == 200
        assert c.get("/api/table/нет-такого-стола-123").status_code == 404
        assert c.get("/table/x").status_code == 404
