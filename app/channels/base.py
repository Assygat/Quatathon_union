"""Общий интерфейс канала. Движок знает только его и ничего не знает о Twilio.

Twilio нужен только на время хакатона. Для настоящего запуска добавится
channels/meta.py (WhatsApp Cloud API) с теми же методами, остальной код не меняется.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Media:
    url: str
    content_type: str  # image/webp — стикер, audio/ogg — голосовое, image/jpeg — фото


@dataclass(frozen=True)
class IncomingMessage:
    channel: str        # "twilio", "web", "simulator"
    message_id: str     # для отсева повторов
    user_id: str        # хеш номера, а не сам номер
    text: str
    media: tuple[Media, ...] = field(default_factory=tuple)


class Channel(Protocol):
    name: str

    def send_text(self, to: str, text: str) -> bool:
        """Отправить текст. False, если не получилось (лимит, сеть): бот не падает."""

    def send_image(self, to: str, image_url: str, caption: str = "") -> bool:
        """Отправить картинку по публичной ссылке с подписью."""
