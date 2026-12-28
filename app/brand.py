"""Общее оформление всех страниц (CLAUDE.md 7.10): tokens.css, шрифты Rubik (заголовки) и Onest, картинки, логотип.

Файлы лежат в design/ рядом с макетами и отдаются как есть, без копий: /brand/tokens.css,
/brand/fonts/<файл>, /brand/img/<файл>, /brand/logo/<файл> (логотип нарисовала команда для демо). В tokens.css шрифты подключены относительными путями
(url(fonts/…)), поэтому они находятся сами. Отдаём только файлы из списка разрешённых
расширений и только из этих двух папок: макеты home.html и panel.html наружу не попадают.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

router = APIRouter()

DESIGN = Path(__file__).resolve().parent.parent / "design"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
TYPES = {".woff2": "font/woff2", ".ttf": "font/ttf", ".webp": "image/webp", ".jpg": "image/jpeg",
         ".png": "image/png", ".svg": "image/svg+xml"}
CACHE = "public, max-age=86400"


def _file(folder: str, name: str) -> FileResponse:
    path = DESIGN / folder / name
    kind = TYPES.get(path.suffix.lower())
    if not NAME.match(name) or ".." in name or not kind or not path.is_file():
        raise HTTPException(404, "Файл не найден")
    response = FileResponse(path, media_type=kind)
    response.headers["Cache-Control"] = CACHE
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@router.get("/brand/tokens.css", include_in_schema=False)
def tokens() -> FileResponse:
    response = FileResponse(DESIGN / "tokens.css", media_type="text/css; charset=utf-8")
    response.headers["Cache-Control"] = CACHE
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@router.get("/brand/fonts/{name}", include_in_schema=False)
def font(name: str) -> FileResponse:
    return _file("fonts", name)


@router.get("/brand/img/{name}", include_in_schema=False)
def image(name: str) -> FileResponse:
    return _file("img", name)


@router.get("/brand/logo/{name}", include_in_schema=False)
def logo(name: str) -> FileResponse:
    """logo.svg — на жёлтом фоне, logo-dark.svg — на тёмно-зелёном, icon.svg и icon-dark.svg — на узком экране и в чате."""
    return _file("logo", name)
