"""Движок диалога. Пока это эхо: проверяем, что WhatsApp доходит до кода и обратно.

Движок получает IncomingMessage и возвращает текст ответа. О каналах он не знает.
Сообщения одного гостя проходят строго по очереди, состояние лежит в runtime.db.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from app import hours, storage, userqueue
from app.channels.base import IncomingMessage
from app.state import DialogState

NO_TEXT = "Пока я понимаю только текст. Напишите, пожалуйста, словами."


def respond(state: DialogState, msg: IncomingMessage, at: datetime) -> str:
    text = msg.text.strip()
    return text if text else NO_TEXT


def handle(msg: IncomingMessage, at: datetime | None = None, ticket: int | None = None,
           deliver: Callable[[str], object] | None = None) -> str:
    """Обработать сообщение в очереди гостя: прочитать состояние, ответить, сохранить.
    deliver (отправка в канал) вызывается внутри очереди, чтобы ответы
    уходили в том же порядке, в каком пришли вопросы."""
    with userqueue.turn(msg.user_id, ticket):
        state = DialogState.from_dict(storage.load_state(msg.user_id))
        state.turns += 1
        reply = respond(state, msg, at or hours.now())
        storage.save_state(msg.user_id, state.to_dict())
        if deliver:
            deliver(reply)
        return reply
