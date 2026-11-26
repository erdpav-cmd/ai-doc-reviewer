"""
schemas.py — контракт данных выпускного проекта (Pydantic v2).

Строгая схема рецензии по ТЗ:
  summary, risks[], missing_requirements[], questions_to_client[],
  acceptance_criteria[], confidence, needs_review.
Всё, что не прошло проверку, -> SchemaError -> INVALID_JSON + безопасный отчёт.
"""
from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.prompts import CLARIFYING_QUESTION_BANK

Severity = Literal["low", "medium", "high"]
Confidence = Literal["high", "medium", "low"]


class SchemaError(ValueError):
    """Ответ LLM не соответствует схеме рецензии."""


def _clean_str(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    value = value.strip()
    return value or None


class Risk(BaseModel):
    model_config = ConfigDict(extra="ignore")

    severity: Severity
    description: str = Field(min_length=10, max_length=500)

    @field_validator("severity", mode="before")
    @classmethod
    def _severity_lower(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("description", mode="before")
    @classmethod
    def _desc_cut(cls, value):
        cleaned = _clean_str(value)
        if cleaned is None:
            raise ValueError("пустое описание риска")
        return cleaned[:500]


class ReviewResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = Field(min_length=20, max_length=1500)
    risks: list[Risk] = Field(default_factory=list)
    missing_requirements: list[str] = Field(default_factory=list)
    questions_to_client: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    confidence: Confidence
    needs_review: bool = False

    @field_validator("summary", mode="before")
    @classmethod
    def _summary_cut(cls, value):
        cleaned = _clean_str(value)
        if cleaned is None:
            raise ValueError("пустое summary")
        return cleaned[:1500]

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence_lower(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator(
        "missing_requirements", "questions_to_client", "acceptance_criteria",
        mode="before",
    )
    @classmethod
    def _clean_lists(cls, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("ожидался список строк")
        cleaned = []
        for item in value:
            text = _clean_str(item)
            if text:
                cleaned.append(text[:500])
        return cleaned

    @field_validator("risks", mode="before")
    @classmethod
    def _risks_not_null(cls, value):
        return [] if value is None else value


def _extract_json(raw: str) -> str:
    """Достаём JSON-объект: срезаем ``` и болтовню вокруг."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise SchemaError("в ответе нет JSON-объекта")
    return text[start : end + 1]


def _format_errors(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err["loc"]) or "(корень)"
        parts.append(f"{loc}: {err['msg']}")
    return "; ".join(parts)[:500]


def parse_llm_json(raw: str) -> ReviewResult:
    """Контроль качества: строка от LLM -> валидный объект или SchemaError."""
    payload = _extract_json(raw)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise SchemaError(f"битый JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise SchemaError("ожидался JSON-объект, пришёл другой тип")
    try:
        return ReviewResult.model_validate(data)
    except ValidationError as exc:
        raise SchemaError(_format_errors(exc)) from exc


def safe_report(reason: str) -> ReviewResult:
    """
    Безопасный отчёт для ручной проверки.
    Не выдумываем содержание документа, честно просим человека
    и даём минимум 3 вопроса заказчику (требование ТЗ).
    """
    return ReviewResult(
        summary=f"Требуется ручная проверка: {reason}",
        risks=[],
        missing_requirements=[],
        questions_to_client=list(CLARIFYING_QUESTION_BANK[:3]),
        acceptance_criteria=[],
        confidence="low",
        needs_review=True,
    )


if __name__ == "__main__":
    good = (
        '{"summary":"Документ описывает разработку формы заявки на ремонт и '
        'таблицы результатов для менеджеров. Цель - автоматизировать приём обращений.",'
        '"risks":[{"severity":"high","description":"Не указаны сроки выполнения работ"},'
        '{"severity":"medium","description":"Не описаны роли пользователей и права доступа"},'
        '{"severity":"low","description":"Не указан ожидаемый объём заявок в сутки"}],'
        '"missing_requirements":["Список обязательных полей формы"],'
        '"questions_to_client":["Какие поля обязательны в форме?"],'
        '"acceptance_criteria":["Заявка сохраняется в базу и видна в таблице"],'
        '"confidence":"high","needs_review":false}'
    )
    cases = [
        ("валидный JSON", good, True),
        ("JSON в обёртке ```", f"```json\n{good}\n```", True),
        ("битый JSON", '{"summary":', False),
        ("неверный severity", good.replace('"high"', '"critical"', 1), False),
        ("нет confidence", good.replace('"confidence":"high",', "", 1), False),
        ("пустой ответ", "", False),
    ]
    print("САМОПРОВЕРКА СХЕМЫ РЕЦЕНЗИИ (без LLM, 0 руб.)")
    for name, raw, should_pass in cases:
        try:
            res = parse_llm_json(raw)
            passed, detail = True, f"risks={len(res.risks)}, confidence={res.confidence}"
        except SchemaError as exc:
            passed, detail = False, f"SchemaError: {exc}"
        mark = "OK  " if passed == should_pass else "FAIL"
        print(f"{mark} | {name} | {detail}")

    print("\nБезопасный отчёт при ручной проверке:")
    print(json.dumps(safe_report("INVALID_JSON").model_dump(),
                     ensure_ascii=False, indent=2))