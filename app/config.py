"""
config.py — единая точка настроек AI Doc Reviewer.
Читает .env из корня проекта. Секреты наружу не печатаем.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _as_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _as_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _resolve(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else BASE_DIR / path


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    db_path: Path
    api_key: str
    base_url: str
    model: str
    temperature: float
    timeout_seconds: float
    text_max_chars: int
    vague_max_lines: int

    @property
    def llm_ready(self) -> bool:
        key = self.api_key.strip()
        return bool(key) and not key.lower().startswith("ваш_")

    def masked_key(self) -> str:
        key = self.api_key.strip()
        if not key:
            return "(пусто)"
        if len(key) <= 10:
            return key[:2] + "***"
        return f"{key[:5]}...{key[-4:]}"

    def describe(self) -> str:
        return "\n".join([
            f"BASE_DIR       : {self.base_dir}",
            f"DB_PATH        : {self.db_path}",
            f"LLM_BASE_URL   : {self.base_url}",
            f"LLM_MODEL      : {self.model}",
            f"TEMPERATURE    : {self.temperature}",
            f"TIMEOUT        : {self.timeout_seconds} c",
            f"TEXT_MAX_CHARS : {self.text_max_chars}",
            f"VAGUE_MAX_LINES: {self.vague_max_lines}",
            f"API_KEY        : {self.masked_key()}",
            f"LLM_READY      : {'да' if self.llm_ready else 'НЕТ - проверь .env'}",
        ])


settings = Settings(
    base_dir=BASE_DIR,
    db_path=_resolve(os.getenv("DB_PATH", "data/app.db")),
    api_key=os.getenv("LLM_API_KEY", ""),
    base_url=os.getenv("LLM_BASE_URL", "https://api.proxyapi.ru/openai/v1"),
    model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
    temperature=_as_float("LLM_TEMPERATURE", 0.2),
    timeout_seconds=_as_float("LLM_TIMEOUT_SECONDS", 60.0),
    text_max_chars=_as_int("TEXT_MAX_CHARS", 20000),
    vague_max_lines=_as_int("VAGUE_MAX_LINES", 3),
)


if __name__ == "__main__":
    print(settings.describe())