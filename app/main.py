"""Веб-сервер бота.

Запуск:  .venv/Scripts/python -m uvicorn app.main:app --port 8000
Веб-чат:  http://localhost:8000/chat   (адрес / тоже ведёт туда)
Проверка: http://localhost:8000/health , должно быть {"status": "ok"}.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import db, receipts
from app.channels import twilio, web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.connect().close()  # база меню не в git: на хостинге соберётся при старте
    yield


app = FastAPI(title="QUATATHON: AI-гид MK Family", lifespan=lifespan)
app.include_router(twilio.router)
app.include_router(web.router)
app.include_router(receipts.router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
