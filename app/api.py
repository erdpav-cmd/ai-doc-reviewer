"""
api.py — HTTP-слой выпускного проекта (FastAPI).

Четыре точки доступа по ТЗ:
  POST /documents              — создать документ (сырьё)
  POST /documents/{id}/review  — запустить рецензию (ИИ + контроль качества)
  GET  /reviews/{id}           — витрина рецензии для веб-панели
  POST /ai/review              — изолированная ИИ-операция (строгий JSON)
Плюс служебный GET /health.
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.web import router as web_router
from pydantic import BaseModel, Field

from app.config import settings
from app.database import (
    get_document,
    get_review,
    init_db,
    insert_audit,
    insert_document,
    insert_review,
    stats,
)
from app.reviewer import review_document
from app.schemas import ReviewResult


class DocumentIn(BaseModel):
    """Вход точки 1: пустое и слишком длинное отсекается на границе (422)."""

    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=settings.text_max_chars)


class TextIn(BaseModel):
    """Вход точки 4: только текст документа."""

    text: str = Field(min_length=1, max_length=settings.text_max_chars)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="AI Doc Reviewer",
    version="1.0.0",
    description=(
        "ИИ-рецензент документов и ТЗ: сырой текст -> строгий JSON-отчёт "
        "-> контроль качества -> ручная проверка при неуверенности -> аудит."
    ),
    lifespan=lifespan,
)

@app.get("/", include_in_schema=False)
def root():
    """Корень ведёт в веб-панель."""
    return RedirectResponse("/ui")

app.include_router(web_router)

app.mount(
    "/static",
    StaticFiles(directory=str(settings.base_dir / "static")),
    name="static",
)

@app.post("/documents", tags=["Документы"], summary="Создать документ")
def create_document(payload: DocumentIn):
    """Точка 1 по ТЗ: сохраняем сырьё для рецензии и истории."""
    document_id = insert_document(payload.title.strip(), payload.text)
    insert_audit(
        action="create_document",
        status="ok",
        input_text=json.dumps(
            {"title": payload.title, "chars": len(payload.text)},
            ensure_ascii=False,
        ),
        output_text=json.dumps({"document_id": document_id}),
    )
    return {"status": "ok", "document_id": document_id}


@app.post(
    "/documents/{document_id}/review",
    tags=["Документы"],
    summary="Запустить рецензию",
)
def create_review(document_id: int):
    """Точка 2 по ТЗ: ИИ-операция + контроль качества + запись рецензии."""
    doc = get_document(document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="документ не найден")

    outcome = review_document(doc["text"], source="api")
    review_id = insert_review(
        document_id=document_id,
        review_json=outcome.review.model_dump_json(),
        needs_review=outcome.review.needs_review,
        error=", ".join(outcome.reasons) or None,
    )
    return {"status": "ok", "review_id": review_id}


@app.get("/reviews/{review_id}", tags=["Рецензии"], summary="Витрина рецензии")
def review_view(review_id: int):
    """Точка 3 по ТЗ: отдаём рецензию в удобном для веб-панели виде."""
    row = get_review(review_id)
    if row is None:
        raise HTTPException(status_code=404, detail="рецензия не найдена")
    return {
        "review_id": row["id"],
        "document_id": row["document_id"],
        "created_at": row["created_at"],
        "needs_review": bool(row["needs_review"]),
        "error": row["error"],
        "review_json": json.loads(row["review_json"]),
    }


@app.post(
    "/ai/review",
    response_model=ReviewResult,
    tags=["ИИ"],
    summary="ИИ-рецензия (строгий JSON)",
)
def ai_review(payload: TextIn):
    """Точка 4 по ТЗ: изолированная ИИ-операция для тестов и отладки качества."""
    outcome = review_document(payload.text, source="ai")
    return outcome.review


@app.get("/health", tags=["Служебное"], summary="Состояние сервиса")
def health():
    return {
        "status": "ok",
        "llm_ready": settings.llm_ready,
        "model": settings.model,
        "temperature": settings.temperature,
        "text_max_chars": settings.text_max_chars,
        "counts": stats(),
    }