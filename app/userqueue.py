"""Очередь сообщений одного гостя: строго по одному и в порядке прихода.

Люди пишут по два-три сообщения подряд («нас трое» и сразу «без острого»).
Если обрабатывать их одновременно, оба прочитают старое состояние, и одно
изменение потеряется, а ответы придут в перепутанном порядке.

Как работает: в момент прихода сообщение получает номер (take_ticket),
а обработчик ждёт своей очереди (turn). Внутри одного процесса этого хватает;
сервер запускаем одним процессом.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager

log = logging.getLogger("quatathon.queue")
WAIT_SECONDS = 60  # если предыдущее сообщение зависло, не ждём вечно


class _Line:
    def __init__(self):
        self.cond = threading.Condition(threading.RLock())
        self.next_ticket = 0
        self.serving = 0


_lines: dict[str, _Line] = {}
_guard = threading.Lock()


def _line(user_id: str) -> _Line:
    with _guard:
        return _lines.setdefault(user_id, _Line())


def take_ticket(user_id: str) -> int:
    """Номер в очереди. Вызывать в момент прихода сообщения."""
    line = _line(user_id)
    with line.cond:
        ticket = line.next_ticket
        line.next_ticket += 1
        return ticket


@contextmanager
def turn(user_id: str, ticket: int | None = None):
    """Дождаться своей очереди и держать её, пока идёт обработка.
    Без номера: просто взять следующий (для симулятора и тестов)."""
    line = _line(user_id)
    if ticket is None:
        ticket = take_ticket(user_id)
    with line.cond:
        if not line.cond.wait_for(lambda: line.serving >= ticket, timeout=WAIT_SECONDS):
            log.error("Сообщение %d гостя %s ждало очередь %d с, обрабатываем без очереди",
                      ticket, user_id, WAIT_SECONDS)
    try:
        yield ticket
    finally:
        with line.cond:
            line.serving = max(line.serving, ticket + 1)
            line.cond.notify_all()
