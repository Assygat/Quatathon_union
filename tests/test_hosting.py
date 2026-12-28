"""Подготовка к хостингу: запуск одной командой, порт от хостинга, ключи не попадают в git и образ."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_start_script_uses_port_from_hosting():
    start = read("start.sh")
    assert '--port "${PORT:-8000}"' in start
    assert "--host 0.0.0.0" in start
    assert "web: sh start.sh" in read("Procfile")
    assert 'CMD ["sh", "start.sh"]' in read("Dockerfile")


def test_secrets_and_databases_stay_out():
    ignore = read(".gitignore").splitlines()
    docker_ignore = read(".dockerignore").splitlines()
    for rules in (ignore, docker_ignore):
        assert ".env" in rules
        assert "data/*.db" in rules
    assert ".venv/" in docker_ignore


def test_menu_database_builds_from_files_in_git(tmp_path):
    """data/*.db нет в git: на хостинге база меню собирается при старте из JSON в репозитории."""
    from scripts import import_menu
    from app import db
    target = tmp_path / "menu.db"
    import_menu.build(db=target)
    old = db.DB
    try:
        db.DB = target
        con = db.connect()
        assert con.execute("SELECT COUNT(*) FROM menu").fetchone()[0] == 763
        assert con.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 763
        con.close()
    finally:
        db.DB = old


def test_health_answers():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}


def test_readme_names_sources_and_sleeping_hosting():
    readme = read("README.md")
    for must in ("MK_Family_menu_database.json", "OFL", "засыпает", "PANEL_PASSWORD", "python -m app.reviews",
                 "sh start.sh", "/meta/webhook"):
        assert must in readme, must
