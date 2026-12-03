from __future__ import annotations

import os


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _asyncpg_url(url: str) -> str:
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    return url


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


class Settings:
    telegram_bot_token: str
    database_url: str
    openai_api_key: str | None
    price_drop_min_czk: int
    price_drop_min_percent: float
    search_interval_sec: int
    watch_interval_sec: int
    max_pages: int
    first_pass_pages: int
    first_send_limit: int
    admin_telegram_id: int | None

    def __init__(self) -> None:
        self.telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.database_url = _asyncpg_url(
            os.getenv(
                "DATABASE_URL",
                "postgresql+asyncpg://bot:bot@localhost:5432/bot",
            )
        )
        key = os.getenv("OPENAI_API_KEY", "").strip()
        self.openai_api_key = key or None
        self.price_drop_min_czk = _int("PRICE_DROP_MIN_CZK", 500)
        self.price_drop_min_percent = _float("PRICE_DROP_MIN_PERCENT", 1.0)
        self.search_interval_sec = _int("SEARCH_INTERVAL_SEC", 900)
        self.watch_interval_sec = _int("WATCH_INTERVAL_SEC", 14400)
        self.max_pages = _int("MAX_PAGES", 0)
        # Первый проход нового поиска: не больше стольких страниц списка и сообщений.
        self.first_pass_pages = _int("FIRST_PASS_PAGES", 10)
        self.first_send_limit = _int("FIRST_SEND_LIMIT", 20)
        admin = os.getenv("ADMIN_TELEGRAM_ID", "").strip()
        self.admin_telegram_id = int(admin) if admin.lstrip("-").isdigit() else None


settings = Settings()