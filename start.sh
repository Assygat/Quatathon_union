#!/bin/sh
# Запуск бота на Linux одной командой: sh start.sh
# Хостинг сам задаёт PORT; локально будет 8000. База меню data/menu.db собирается при первом старте.
# Ключи берутся из переменных окружения хостинга или из файла .env рядом (в git его нет).
set -e
cd "$(dirname "$0")"
exec python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
