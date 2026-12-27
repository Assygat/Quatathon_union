"""Сообщения одного гостя по очереди; состояние переживает перезапуск."""

import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import engine, storage, userqueue  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.state import DialogState  # noqa: E402


@pytest.fixture(autouse=True)
def runtime_db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB", tmp_path / "runtime.db")


def msg(text, user="guest-1", mid=None):
    return IncomingMessage(channel="test", message_id=mid or text, user_id=user, text=text)


@pytest.fixture
def slow_respond(monkeypatch):
    """Движок «думает» 0,15 с и записывает, в каком порядке шли сообщения."""
    order = []

    def slow(state, m, at):
        order.append(m.text)
        time.sleep(0.15)
        state.budget = (state.budget or 0) + 1   # каждое сообщение меняет состояние
        return m.text

    monkeypatch.setattr(engine, "respond", slow)
    return order


def test_two_messages_in_a_row_are_processed_in_order(slow_respond):
    user = "guest-order"
    t1 = userqueue.take_ticket(user)   # «нас трое» пришло первым
    t2 = userqueue.take_ticket(user)   # «без острого» сразу следом
    delivered = []
    second = threading.Thread(target=engine.handle, args=(msg("без острого", user),),
                              kwargs={"ticket": t2, "deliver": delivered.append})
    first = threading.Thread(target=engine.handle, args=(msg("нас трое", user),),
                             kwargs={"ticket": t1, "deliver": delivered.append})
    second.start()                      # второй поток стартует раньше...
    time.sleep(0.05)
    first.start()
    first.join(5)
    second.join(5)
    assert slow_respond == ["нас трое", "без острого"]     # ...но ждёт своей очереди
    assert delivered == ["нас трое", "без острого"]        # и ответы уходят в том же порядке
    state = DialogState.from_dict(storage.load_state(user))
    assert state.turns == 2 and state.budget == 2           # ни одно изменение не потерялось


def test_simultaneous_messages_without_tickets_do_not_lose_updates(slow_respond):
    user = "guest-race"
    threads = [threading.Thread(target=engine.handle, args=(msg(f"m{i}", user),)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    state = DialogState.from_dict(storage.load_state(user))
    assert state.turns == 3 and state.budget == 3


def test_different_guests_do_not_wait_for_each_other(slow_respond):
    started = time.monotonic()
    threads = [threading.Thread(target=engine.handle, args=(msg("привет", f"guest-{i}"),)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert time.monotonic() - started < 0.5   # 4 гостя по 0,15 с параллельно, а не 0,6 с подряд


def test_state_survives_restart(monkeypatch):
    monkeypatch.setattr(engine, "respond", lambda state, m, at: "ok")
    user = "guest-restart"
    engine.handle(msg("первое", user))
    state = DialogState.from_dict(storage.load_state(user))
    state.budget, state.people, state.cart = 7000, 2, [["MK068", 1]]
    storage.save_state(user, state.to_dict())

    userqueue._lines.clear()           # «перезапуск»: память процесса пуста, база осталась
    engine.handle(msg("второе", user))
    after = DialogState.from_dict(storage.load_state(user))
    assert (after.budget, after.people, after.cart, after.turns) == (7000, 2, [["MK068", 1]], 2)


def test_state_ignores_unknown_fields():
    assert DialogState.from_dict({"budget": 5000, "old_field": 1}).budget == 5000


def test_failed_message_releases_queue(monkeypatch):
    user = "guest-crash"
    monkeypatch.setattr(engine, "respond", lambda *a: 1 / 0)
    assert engine.handle(msg("сломай", user)) == engine.t("ru", "error")   # бот не молчит
    assert storage.load_state(user) is None                                  # и не пишет сломанное состояние
    monkeypatch.setattr(engine, "respond", lambda state, m, at: "дальше")
    assert engine.handle(msg("дальше", user)) == "дальше"   # очередь не зависла
