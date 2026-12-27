"""Движок диалога. Пока это эхо: проверяем, что WhatsApp доходит до кода и обратно.

Движок получает IncomingMessage и возвращает текст ответа. О каналах он не знает.
"""

from __future__ import annotations

from app.channels.base import IncomingMessage

NO_TEXT = "Пока я понимаю только текст. Напишите, пожалуйста, словами."


def reply(msg: IncomingMessage) -> str:
    text = msg.text.strip()
    return text if text else NO_TEXT
