"""Импорт меню: база собирается полностью, теги на месте, цены из кейса верные."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts import import_menu  # noqa: E402


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    db = tmp_path_factory.mktemp("db") / "menu.db"
    assert import_menu.build(db=db, report_path=None) == 763
    c = sqlite3.connect(db)
    yield c
    c.close()


def one(con, sql, *args):
    return con.execute(sql, args).fetchone()[0]


def test_counts(con):
    assert one(con, "SELECT count(*) FROM menu") == 763
    assert one(con, "SELECT count(*) FROM restaurants") == 8
    assert one(con, "SELECT count(*) FROM tags") == 763
    assert one(con, "SELECT count(*) FROM branches WHERE restaurant = ?", "Traveler's Coffee") == 2


def test_every_dish_has_tags(con):
    orphans = one(con, "SELECT count(*) FROM menu m LEFT JOIN tags t ON t.id = m.id WHERE t.id IS NULL")
    assert orphans == 0


def test_tags_lists_are_json(con):
    proteins, mentions = con.execute("SELECT proteins, mentions FROM tags WHERE id = 'MK068'").fetchone()
    assert json.loads(proteins) == ["говядина"]
    assert "яйца" in json.loads(mentions)


@pytest.mark.parametrize("name, price, spice", [
    ("Сомян", 3190, "неострое"),
    ("Жареный рис с курицей", 2790, "неострое"),
    ("Картофель фри", 1190, "неострое"),
    ("Кимчи бейс", 3190, "острое"),
    ("Токпокки WP", 2890, "острое"),
    ("Пицца «Маргарита»", 2690, "неострое"),
])
def test_case_dishes_wok_point(con, name, price, spice):
    row = con.execute(
        "SELECT m.price_kzt, t.spice FROM menu m JOIN tags t USING (id) "
        "WHERE m.restaurant = 'Wok Point' AND m.name = ?", (name,)).fetchone()
    assert row == (price, spice)


def test_hollywood_spice_fixed_in_tags(con):
    # в исходном меню «неострое», но есть спайс соус: в тегах исправлено
    assert one(con, "SELECT spiciness FROM menu WHERE id = 'MK087'") == "неострое"
    assert one(con, "SELECT spice FROM tags WHERE id = 'MK087'") == "острое"


def test_delivery_rules_from_file(con):
    d = json.loads(one(con, "SELECT value FROM meta WHERE key = 'delivery'"))
    assert (d["free_from_city_kzt"], d["free_from_suburb_kzt"], d["courier_from_kzt"], d["min_minutes"]) == (7000, 15000, 600, 60)


def test_validate_rejects_missing_tags():
    data = import_menu.load_json(import_menu.RAW)
    tags = import_menu.load_json(import_menu.TAGS)
    tags.pop("MK001")
    with pytest.raises(import_menu.ImportError_):
        import_menu.validate(data, tags)
