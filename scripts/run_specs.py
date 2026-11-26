"""
scripts/run_specs.py — прогон 10 тестовых ТЗ из tests_data/specs.jsonl.

Запуск из корня проекта:
    python scripts/run_specs.py

Для каждого теста создаёт документ и рецензию (как это делает API),
сверяет результат с ожиданиями ТЗ и сохраняет outputs/specs_results.json.
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.database import init_db, insert_document, insert_review, stats  # noqa: E402
from app.reviewer import review_document  # noqa: E402

SPECS_PATH = ROOT / "tests_data" / "specs.jsonl"
OUT_DIR = ROOT / "outputs"

# Ориентир по наблюдениям; точную цифру сверим по балансу ProxyApi
COST_PER_REQUEST_RUB = 0.04


def load_specs() -> list[dict]:
    specs = []
    for line in SPECS_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            specs.append(json.loads(line))
    return specs


def verdict_for(index: int, outcome) -> tuple[str, str]:
    """Ожидания ТЗ: 1-6 нормальные, 7-8 сырые, 9-10 противоречивые."""
    review = outcome.review
    reasons = outcome.reasons

    if index <= 6:
        problems = []
        if len(review.risks) < 3:
            problems.append(f"рисков {len(review.risks)} < 3")
        if len(review.acceptance_criteria) < 5:
            problems.append(f"критериев {len(review.acceptance_criteria)} < 5")
        if review.needs_review:
            problems.append("needs_review=True: " + ", ".join(reasons))
        return ("PASS" if not problems else "CHECK", "; ".join(problems))

    if index in (7, 8):
        ok = (
            review.needs_review
            and len(review.questions_to_client) >= 3
            and "TOO_VAGUE_INPUT" in reasons
        )
        return ("PASS" if ok else "FAIL", "" if ok else f"status={outcome.status}")

    ok = (
        (review.needs_review or review.confidence == "low")
        and any(r.severity == "high" for r in review.risks)
    )
    return ("PASS" if ok else "FAIL", "" if ok else f"conf={review.confidence}")


def main() -> None:
    init_db()
    specs = load_specs()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print(f"Модель: {settings.model} | тестов: {len(specs)}")
    print("=" * 106)
    print(f"{'N':<3}{'Заголовок':<32}{'Статус':<14}{'Ручная':<8}"
          f"{'Риски':<7}{'Крит':<6}{'Вопр':<6}{'мс':<7}{'Итог'}")
    print("-" * 106)

    rows: list[dict] = []
    verdicts: Counter = Counter()
    paid = total_prompt = total_completion = 0
    latencies: list[int] = []
    started = time.perf_counter()

    for i, spec in enumerate(specs, start=1):
        document_id = insert_document(spec["title"], spec["text"])
        outcome = review_document(spec["text"], source="testrun")
        insert_review(
            document_id=document_id,
            review_json=outcome.review.model_dump_json(),
            needs_review=outcome.review.needs_review,
            error=", ".join(outcome.reasons) or None,
        )
        verdict, problem = verdict_for(i, outcome)
        verdicts[verdict] += 1

        tokens = outcome.tokens or {}
        pt, ct = tokens.get("prompt"), tokens.get("completion")
        if pt is not None:
            paid += 1
            total_prompt += pt
            total_completion += ct or 0
        if outcome.latency_ms is not None:
            latencies.append(outcome.latency_ms)

        print(f"{i:<3}{spec['title'][:31]:<32}{outcome.status:<14}"
              f"{'да' if outcome.review.needs_review else 'нет':<8}"
              f"{len(outcome.review.risks):<7}{len(outcome.review.acceptance_criteria):<6}"
              f"{len(outcome.review.questions_to_client):<6}"
              f"{str(outcome.latency_ms or '-'):<7}{verdict}")
        if problem:
            print(f"    -> {problem}")

        rows.append({
            "n": i,
            "title": spec["title"],
            "status": outcome.status,
            "needs_review": outcome.review.needs_review,
            "reasons": list(outcome.reasons),
            "risks": len(outcome.review.risks),
            "criteria": len(outcome.review.acceptance_criteria),
            "questions": len(outcome.review.questions_to_client),
            "latency_ms": outcome.latency_ms,
            "verdict": verdict,
        })

    elapsed = time.perf_counter() - started
    avg = sum(latencies) // len(latencies) if latencies else 0
    print("=" * 106)
    print(f"Вердикты: {dict(verdicts)}")
    print(f"Платных запросов: {paid} | токены: {total_prompt} вход / {total_completion} выход")
    print(f"Средняя задержка: {avg} мс | время прогона: {elapsed:.1f} c")
    if paid:
        print(f"Стоимость прогона: ~{paid * COST_PER_REQUEST_RUB:.2f} руб. (сверь по балансу)")
    print(f"Счётчики базы: {stats()}")

    out = OUT_DIR / "specs_results.json"
    out.write_text(
        json.dumps(
            {
                "summary": {
                    "verdicts": dict(verdicts),
                    "paid_requests": paid,
                    "prompt_tokens": total_prompt,
                    "completion_tokens": total_completion,
                    "avg_latency_ms": avg,
                    "elapsed_sec": round(elapsed, 1),
                },
                "results": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Сохранено: {out}")


if __name__ == "__main__":
    main()