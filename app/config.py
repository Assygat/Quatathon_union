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
    meta_token: str             # WhatsApp Cloud API: токен доступа (пусто — канал Meta выключен)
    meta_phone_number_id: str   # id тестового номера отправителя
    meta_app_secret: str        # секрет приложения: проверка подписи X-Hub-Signature-256
    meta_verify_token: str      # любая строка: её же вписать в кабинете Meta при подключении webhook
    meta_graph_version: str
    panel_password: str         # вход в панель менеджера /panel для всей сети; пусто — этот вход выключен
    panel_passwords: tuple      # ((ключ, пароль), ...): ALL — вся сеть, TAKSIM, AFSONA... — один ресторан; пустые не входят
    meta_display_number: str    # номер бота для ссылки wa.me (корзина из /menu?from=wa); пусто — корзина идёт в веб-чат


# Вход в панель (CLAUDE.md 7.8, блок 5): общий пароль видит всю сеть, у каждого ресторана свой.
# Ключ идёт в cookie, поэтому только латиница; название — точно как в базе меню.
PANEL_SCOPES = (("ALL", None), ("TAKSIM", "Taksim Fast Food"), ("WOK_POINT", "Wok Point"), ("FRIDAY", "Friday"),
                ("NAN", "NAN Cakes&Bakes"), ("AFSONA", "AFSONA"), ("AFSONA_FAMILY", "Afsona Family"),
                ("SARQYT", "Sarqyt"), ("TRAVELERS", "Traveler's Coffee"))
MAX_AI_SECONDS = 6.5     # потолок AI_TIMEOUT_SECONDS: ответ гостю не позже 8 секунд даже при медленном ИИ
PANEL_VARS = tuple((key, "PANEL_PASSWORD" if key == "ALL" else f"PANEL_PASSWORD_{key}") for key, _ in PANEL_SCOPES)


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
        # гость ждёт ответ не дольше 8 секунд: на ИИ не больше 6,5, остальное на код и сеть
        ai_timeout=min(float(env("AI_TIMEOUT_SECONDS", "6")), MAX_AI_SECONDS),
        meta_token=env("META_TOKEN", "").strip(),
        meta_phone_number_id=env("META_PHONE_NUMBER_ID", "").strip(),
        meta_app_secret=env("META_APP_SECRET", "").strip(),
        meta_verify_token=env("META_VERIFY_TOKEN", "").strip(),
        meta_graph_version=env("META_GRAPH_VERSION", "v23.0").strip(),
        panel_password=env("PANEL_PASSWORD", "").strip(),
        panel_passwords=tuple((key, env(var, "").strip()) for key, var in PANEL_VARS if env(var, "").strip()),
        meta_display_number="".join(ch for ch in env("META_DISPLAY_NUMBER", "") if ch.isdigit()),
    )
