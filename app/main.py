"""Веб-сервер бота.

Запуск:  .venv/Scripts/python -m uvicorn app.main:app --port 8000
Главная:  http://localhost:8000/
Веб-чат:  http://localhost:8000/chat
Меню:     http://localhost:8000/menu
Панель:   http://localhost:8000/panel   (пароль PANEL_PASSWORD из .env)
Проверка: http://localhost:8000/health , должно быть {"status": "ok"}.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware

from app import brand, db, legal, panel, pay_page, receipts, site, table_page
from app.channels import meta, twilio, web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.connect().close()  # база меню не в git: на хостинге соберётся при старте
    yield


app = FastAPI(title="QUATATHON: AI-гид MK Family", lifespan=lifespan)
# Сжатие текста (HTML, CSS, JS, JSON, SVG): меню 399 КБ → 61 КБ, логотипы втрое меньше.
# Картинки PNG/WebP и шрифты уже сжаты, их Starlette не трогает. Уровень 6: почти как 9, но быстрее на слабом CPU.
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=6)
app.include_router(meta.router)      # WhatsApp: официальный Cloud API, тестовый номер Meta
app.include_router(twilio.router)    # выключен, пока TWILIO_AUTH_TOKEN пустой (отвечает 503)
app.include_router(web.router)
app.include_router(receipts.router)
app.include_router(site.router)
app.include_router(table_page.router)     # «Общий стол» /table/<код>
app.include_router(panel.router)          # панель менеджера /panel (нужен PANEL_PASSWORD)
app.include_router(legal.router)          # /privacy и /terms: нужны Meta для публикации
app.include_router(pay_page.router)       # имитация оплаты /pay/<код>, деньги не списываются
app.include_router(brand.router)          # оформление: tokens.css, шрифты и картинки из design/


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
