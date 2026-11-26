"""
web.py — веб-панель выпускного проекта (Jinja2, серверный рендеринг).

Три раздела по ТЗ: документы, рецензии с меткой «требует проверки»,
просмотр рецензии с экспортом JSON/CSV. JavaScript не используется.
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.config import settings
from app.database import (
    get_document,
    get_review,
    insert_document,
    insert_review,
    list_documents,
    list_reviews,
)
from app.reviewer import review_document

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter()


@router.get("/ui", response_class=HTMLResponse)
def ui_documents(request: Request):
    """Раздел 1: список документов + форма добавления."""
    return templates.TemplateResponse(
        request, "documents.html", {"documents": list_documents()}
    )


@router.post("/ui/documents")
def ui_create_document(
    title: str = Form(min_length=1, max_length=200),
    text: str = Form(min_length=1, max_length=settings.text_max_chars),
):
    document_id = insert_document(title.strip(), text)
    return RedirectResponse("/ui", status_code=303)


@router.post("/ui/documents/{document_id}/review")
def ui_create_review(document_id: int):
    """Кнопка «создать рецензию»: прогоняем документ через процесс."""
    doc = get_document(document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="документ не найден")
    outcome = review_document(doc["text"], source="web")
    review_id = insert_review(
        document_id=document_id,
        review_json=outcome.review.model_dump_json(),
        needs_review=outcome.review.needs_review,
        error=", ".join(outcome.reasons) or None,
    )
    return RedirectResponse(f"/ui/reviews/{review_id}", status_code=303)


@router.get("/ui/reviews", response_class=HTMLResponse)
def ui_reviews(request: Request):
    """Раздел 2: список рецензий с меткой ручной проверки."""
    return templates.TemplateResponse(
        request, "reviews.html", {"reviews": list_reviews()}
    )


@router.get("/ui/reviews/{review_id}", response_class=HTMLResponse)
def ui_review(request: Request, review_id: int):
    """Раздел 3: карточка рецензии с блоками отчёта и экспортом."""
    row = get_review(review_id)
    if row is None:
        raise HTTPException(status_code=404, detail="рецензия не найдена")
    review = json.loads(row["review_json"])
    return templates.TemplateResponse(
        request, "review.html", {"row": row, "review": review}
    )


@router.get("/reviews/{review_id}/export.json")
def export_json(review_id: int):
    row = get_review(review_id)
    if row is None:
        raise HTTPException(status_code=404, detail="рецензия не найдена")
    payload = {
        "review_id": row["id"],
        "document_id": row["document_id"],
        "created_at": row["created_at"],
        "needs_review": bool(row["needs_review"]),
        "error": row["error"],
        "review": json.loads(row["review_json"]),
    }
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="review_{review_id}.json"'},
    )


@router.get("/reviews/{review_id}/export.csv")
def export_csv(review_id: int):
    """CSV с BOM и точкой с запятой — чтобы Excel открыл кириллицу без кракозябр."""
    row = get_review(review_id)
    if row is None:
        raise HTTPException(status_code=404, detail="рецензия не найдена")
    review = json.loads(row["review_json"])

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["раздел", "severity", "содержание"])
    writer.writerow(["summary", "", review.get("summary", "")])
    for risk in review.get("risks", []):
        writer.writerow(["риск", risk.get("severity", ""), risk.get("description", "")])
    for question in review.get("questions_to_client", []):
        writer.writerow(["вопрос заказчику", "", question])
    for criterion in review.get("acceptance_criteria", []):
        writer.writerow(["критерий приёмки", "", criterion])
    for missing in review.get("missing_requirements", []):
        writer.writerow(["не хватает", "", missing])

    return Response(
        content="\ufeff" + buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="review_{review_id}.csv"'},
    )