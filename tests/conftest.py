"""Общие настройки тестов: настоящий ИИ в тестах не вызывается никогда.

Даже если в .env вписан GEMINI_API_KEY, тесты работают без сети и не тратят лимит.
Тесты ИИ (test_llm.py) подставляют поддельный ответ модели через llm.transport.
"""

import pytest

from app import llm, speech


@pytest.fixture(autouse=True)
def no_real_ai(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    for key in ("META_TOKEN", "META_PHONE_NUMBER_ID", "META_APP_SECRET", "META_VERIFY_TOKEN", "PANEL_PASSWORD"):
        monkeypatch.setenv(key, "")      # ключи Meta из .env в тестах не используются: сеть не трогаем
    monkeypatch.setattr(llm, "transport", None)
    monkeypatch.setattr(speech, "transport", None)
    llm.reset_cooldown()
