"""Настройки из переменных окружения и файла .env.

Ключи вписывает человек в .env (образец: .env.example). В код и в git они не попадают.
Значения читаются при каждом вызове settings(), поэтому тесты могут их подменять.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    twilio_account_sid: str
    twilio_auth_token: str
    twilio_whatsapp_from: str   # номер песочницы, вида whatsapp:+14155238886
    public_base_url: str        # адрес туннеля или хостинга, без / в конце
    phone_hash_salt: str        # соль для хеша номера гостя
    validate_signature: bool    # проверять подпись Twilio (выключать только для отладки)
    daily_warn_at: int          # предупреждение в логе на N-м исходящем сообщении за сутки
    gemini_api_key: str         # пусто: работаем без ИИ, только правила
    gemini_model: str
    gemini_fallback_model: str  # на ошибку лимита или недоступность основной модели
    ai_timeout: float           # секунд на ответ ИИ, потом правила


def settings() -> Settings:
    env = os.environ.get
    return Settings(
        twilio_account_sid=env("TWILIO_ACCOUNT_SID", ""),
        twilio_auth_token=env("TWILIO_AUTH_TOKEN", ""),
        twilio_whatsapp_from=env("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886"),
        public_base_url=env("PUBLIC_BASE_URL", "").rstrip("/"),
        phone_hash_salt=env("PHONE_HASH_SALT", ""),
        validate_signature=env("TWILIO_VALIDATE_SIGNATURE", "true").lower() not in ("0", "false", "no"),
        daily_warn_at=int(env("DAILY_MESSAGE_WARN_AT", "40")),
        gemini_api_key=env("GEMINI_API_KEY", "").strip(),
        gemini_model=env("GEMINI_MODEL", "gemini-3.1-flash-lite").strip(),
        gemini_fallback_model=env("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash-lite").strip(),
        ai_timeout=float(env("AI_TIMEOUT_SECONDS", "8")),
    )
