"""
reviewer.py — сердце контроля качества выпускного проекта.

Порядок решений:
  1. сырой вход (<=3 строк)      -> TOO_VAGUE_INPUT, без вызова LLM (0 руб.)
  2. ошибка LLM                  -> LLM_ERROR + безопасный отчёт
  3. битый JSON / не по схеме    -> INVALID_JSON + безопасный отчёт
  4. confidence=low              -> LOW_CONFIDENCE
  5. противоречие (детектор входа и/или риск high) -> CONTRADICTORY_INPUT
  6. модель просит проверку      -> MODEL_REQUESTED_REVIEW

Инварианты ТЗ:
  - при ручной проверке needs_review=true и вопросов заказчику >= 3;
  - каждый запуск фиксируется в audit_runs (status, error, duration_ms).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.config import settings
from app.database import insert_audit
from app.llm import LLMError, analyze
from app.prompts import CLARIFYING_QUESTION_BANK
from app.schemas import Risk, ReviewResult, SchemaError, parse_llm_json, safe_report

REASON_LOW_CONFIDENCE = "LOW_CONFIDENCE"
REASON_TOO_VAGUE = "TOO_VAGUE_INPUT"
REASON_CONTRADICTION = "CONTRADICTORY_INPUT"
REASON_INVALID_JSON = "INVALID_JSON"
REASON_LLM_ERROR = "LLM_ERROR"
REASON_MODEL_REVIEW = "MODEL_REQUESTED_REVIEW"

STATUS_OK = "ok"
STATUS_NEEDS_REVIEW = "needs_review"
STATUS_INVALID_JSON = "invalid_json"
STATUS_LLM_ERROR = "llm_error"
STATUS_TOO_VAGUE = "too_vague"

CONTRADICTION_MARKERS = ("противореч", "взаимоисключа", "несовместим")

VAGUE_MIN_CHARS_ANY = 60     # короче этого — пусто при любой разметке
VAGUE_MAX_CHARS_SHORT = 200  # 1-3 строки и короче этого — «нет сути» по ТЗ


@dataclass(frozen=True)
class ReviewOutcome:
    review: ReviewResult
    status: str
    reasons: tuple[str, ...]
    llm_raw: str | None
    latency_ms: int | None
    tokens: dict[str, int | None] | None
    audit_id: int


def _is_too_vague(text: str) -> bool:
    """
    Сырой вход по ТЗ: 1-3 строки без сути.
    Короткий текст отсекаем при любой разметке;
    1-3 строки суммарно короче 200 символов — тоже сырьё.
    Многострочные мини-ТЗ (5+ строк) всегда уходят в LLM.
    """
    stripped = text.strip()
    if len(stripped) < VAGUE_MIN_CHARS_ANY:
        return True
    lines = [ln for ln in stripped.splitlines() if ln.strip()]
    return len(lines) <= settings.vague_max_lines and len(stripped) < VAGUE_MAX_CHARS_SHORT


def detect_input_contradictions(text: str) -> list[str]:
    """
    Детерминированный детектор противоречий во входном тексте.
    Не зависит от настроения модели: работает по самим требованиям.
    """
    lines = [ln.strip().lower() for ln in text.splitlines() if ln.strip()]
    findings: list[str] = []

    # 1) «X не нужна» + утвердительное требование про тот же X
    for i, line in enumerate(lines):
        match = re.search(r"([а-яё]{4,})\s+не\s+(?:нужн|требуется|обязательн)", line)
        if not match:
            continue
        stem = match.group(1)[:6]
        for j, other in enumerate(lines):
            if j == i or stem not in other:
                continue
            affirmative = re.search(r"(нужн|только|обязательн|вход|доступ)", other)
            negated = re.search(r"не\s+(?:нужн|требуется)", other)
            if affirmative and not negated:
                findings.append(f"взаимоисключающие требования про «{match.group(1)}»")
                break

    # 2) две и более строки со «срок» и разными значениями
    deadline_lines = [ln for ln in lines if "срок" in ln]
    if len(deadline_lines) >= 2:
        values = {
            re.split(r"[-—:]", ln, maxsplit=1)[-1].strip()
            for ln in deadline_lines
        }
        if len(values) >= 2:
            findings.append("разные сроки сдачи: " + " / ".join(sorted(values)))

    return findings


def _detect_contradiction(review: ReviewResult) -> bool:
    """Страховка со стороны модели: противоречие в описании высокого риска."""
    for risk in review.risks:
        if risk.severity == "high":
            low = risk.description.lower()
            if any(marker in low for marker in CONTRADICTION_MARKERS):
                return True
    return False


def _pad_questions(review: ReviewResult) -> ReviewResult:
    """ТЗ: при ручной проверке вопросов заказчику должно быть минимум 3."""
    questions = list(review.questions_to_client)
    for candidate in CLARIFYING_QUESTION_BANK:
        if len(questions) >= 3:
            break
        if candidate not in questions:
            questions.append(candidate)
    return review.model_copy(update={"questions_to_client": questions})


def _finalize(
    text: str,
    review: ReviewResult,
    status: str,
    reasons: tuple[str, ...],
    *,
    llm_raw: str | None = None,
    latency_ms: int | None = None,
    error_suffix: str | None = None,
    tokens: dict[str, int | None] | None = None,
) -> ReviewOutcome:
    """Действие + аудит: единая точка выхода из процесса."""
    error = ", ".join(reasons)
    if error_suffix:
        error = f"{error} ({error_suffix})" if error else error_suffix
    audit_id = insert_audit(
        action="review",
        status=status,
        input_text=text,
        output_text=review.model_dump_json(),
        error=error or None,
        duration_ms=latency_ms,
    )
    return ReviewOutcome(
        review=review,
        status=status,
        reasons=reasons,
        llm_raw=llm_raw,
        latency_ms=latency_ms,
        tokens=tokens,
        audit_id=audit_id,
    )


def review_document(text: str, *, source: str = "api") -> ReviewOutcome:
    """Полный цикл рецензии: вход -> решение -> отчёт -> аудит."""
    cleaned = (text or "").strip()
    input_contradictions = detect_input_contradictions(cleaned)

    # 1. сырой вход отсекаем до платного вызова
    if _is_too_vague(cleaned):
        review = _pad_questions(safe_report("документ слишком сырой для авторецензии"))
        return _finalize(cleaned, review, STATUS_TOO_VAGUE, (REASON_TOO_VAGUE,))

    # 2. вызов LLM
    try:
        llm_resp = analyze(cleaned)
    except LLMError as exc:
        review = _pad_questions(safe_report(f"LLM недоступна ({exc.kind})"))
        return _finalize(
            cleaned, review, STATUS_LLM_ERROR, (REASON_LLM_ERROR,),
            error_suffix=exc.kind,
        )

    tokens = {"prompt": llm_resp.prompt_tokens, "completion": llm_resp.completion_tokens}

    # 3. валидация строгого JSON
    try:
        parsed = parse_llm_json(llm_resp.raw)
    except SchemaError:
        review = _pad_questions(safe_report("ответ модели не прошёл проверку формата"))
        return _finalize(
            cleaned, review, STATUS_INVALID_JSON, (REASON_INVALID_JSON,),
            llm_raw=llm_resp.raw, latency_ms=llm_resp.latency_ms, tokens=tokens,
        )

    # 4-6. правила ручной проверки
    reasons: list[str] = []
    if parsed.confidence == "low":
        reasons.append(REASON_LOW_CONFIDENCE)
    if input_contradictions or _detect_contradiction(parsed):
        reasons.append(REASON_CONTRADICTION)
    if parsed.needs_review:
        reasons.append(REASON_MODEL_REVIEW)

    if reasons:
        review = parsed.model_copy(update={"needs_review": True})
        has_contradiction_risk = any(
            r.severity == "high"
            and any(m in r.description.lower() for m in CONTRADICTION_MARKERS)
            for r in review.risks
        )
        if input_contradictions and not has_contradiction_risk:
            extra = Risk(
                severity="high",
                description="Противоречие во входных требованиях: "
                + "; ".join(input_contradictions),
            )
            review = review.model_copy(update={"risks": [*review.risks, extra]})
        review = _pad_questions(review)
        status = STATUS_NEEDS_REVIEW
    else:
        review = parsed.model_copy(update={"needs_review": False})
        status = STATUS_OK

    return _finalize(
        cleaned, review, status, tuple(reasons),
        llm_raw=llm_resp.raw, latency_ms=llm_resp.latency_ms, tokens=tokens,
    )


if __name__ == "__main__":
    from app.database import list_audit, stats

    cases = [
        ("нормальное мини-ТЗ",
         "Нужен сервис учёта оплат.\n"
         "Бухгалтер загружает список оплат в CSV.\n"
         "Система хранит оплаты в базе данных.\n"
         "В конце месяца строится отчёт по суммам.\n"
         "Отчёт можно скачать в XLSX.\n"
         "Доступ к сервису только у роли бухгалтер.",
         None),
        ("сырой вход (1 строка, 0 руб.)",
         "Сделайте сайт для компании.",
         STATUS_TOO_VAGUE),
        ("противоречивое ТЗ",
         "Нужен личный кабинет пользователя.\n"
         "Вход только по авторизации с логином и паролем.\n"
         "Авторизация не нужна, все разделы открыты без входа.\n"
         "Срок сдачи проекта - завтра.\n"
         "Окончательный срок сдачи - через два месяца.",
         None),
    ]

    print("ПРОГОН ПРОЦЕССА (2 платных запроса, ~0.15 руб.)")
    for name, text, expected in cases:
        outcome = review_document(text, source="selftest")
        mark = "OK  " if expected is None or outcome.status == expected else "FAIL"
        print("-" * 72)
        print(f"{mark} | {name}")
        print(f"  status={outcome.status} | needs_review={outcome.review.needs_review}")
        print(f"  причины: {', '.join(outcome.reasons) or '-'}")
        print(f"  risks={len(outcome.review.risks)} | "
              f"questions={len(outcome.review.questions_to_client)} | "
              f"criteria={len(outcome.review.acceptance_criteria)}")
        print(f"  latency={outcome.latency_ms} ms | audit_id={outcome.audit_id}")

    print("=" * 72)
    print(f"Счётчики базы: {stats()}")
    print("Последние 3 записи аудита:")
    for row in list_audit(3):
        print(f"  #{row['id']} {row['action']} | {row['status']} | "
              f"error={row['error']} | {row['duration_ms']} ms")