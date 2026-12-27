"""Симулятор: сообщения из командной строки и время --now."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import simulator  # noqa: E402
from app import storage  # noqa: E402


def test_messages_with_fixed_time(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(storage, "DB", storage.DB)   # вернуть путь после теста
    code = simulator.main(["--now", "03:00", "--date", "2026-12-28", "--db", str(tmp_path / "sim.db"),
                           "-m", "кто сейчас открыт?", "-m", "хочу плов, нас двое, до 8000"])
    out = capsys.readouterr().out
    assert code == 0
    assert "[28.12 03:00] Гость: кто сейчас открыт?" in out
    assert "все рестораны закрыты" in out and "предзаказ" in out
    assert "Ответов бота: 2" in out


def test_parse_now():
    t = simulator.parse_now("23:30", "2026-12-29")
    assert (t.year, t.month, t.day, t.hour, t.minute) == (2026, 12, 29, 23, 30)
    assert t.utcoffset().total_seconds() == 5 * 3600
    assert simulator.parse_now(None, None) is None


def test_new_run_starts_fresh_dialog(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(storage, "DB", storage.DB)
    db = str(tmp_path / "sim.db")
    simulator.main(["--now", "13:00", "--db", db, "-m", "нас двое, до 7000"])
    capsys.readouterr()
    simulator.main(["--now", "13:00", "--db", db, "-m", "самовывоз"])
    out = capsys.readouterr().out
    assert "Самовывоз из" not in out          # прошлый диалог не продолжился без --keep
    simulator.main(["--now", "13:00", "--db", db, "-m", "нас двое, до 7000"])
    capsys.readouterr()
    simulator.main(["--now", "13:00", "--db", db, "--keep", "-m", "самовывоз"])
    assert "Самовывоз из" in capsys.readouterr().out
