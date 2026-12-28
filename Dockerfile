# Образ для любого хостинга с Docker. Сборка и запуск:
#   docker build -t mk-guide .
#   docker run -p 8000:8000 --env-file .env mk-guide
# Ключи передаются при запуске (--env-file или настройки хостинга), в образ они не попадают.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# база меню собирается заранее, чтобы первый гость не ждал
RUN python -c "from app import db; db.connect().close()"

EXPOSE 8000
CMD ["sh", "start.sh"]
