from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from dotenv import load_dotenv

load_dotenv()

from aiogram import Bot
from sqlalchemy import text

from app.bot import create_dispatcher
from app.config import settings
from app.db import engine
from app.jobs import scan_searches_loop, scan_watches_loop
from app.models import Base

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

NO_TOKEN_MESSAGE = (
    "TELEGRAM_BOT_TOKEN не задан. Скопируйте .env.example в .env и укажите токен бота."
)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text("ALTER TABLE searches ADD COLUMN IF NOT EXISTS exclude_brands TEXT")
        )
        await conn.execute(
            text("ALTER TABLE searches ADD COLUMN IF NOT EXISTS volume_from INTEGER")
        )
        await conn.execute(
            text("ALTER TABLE searches ADD COLUMN IF NOT EXISTS volume_to INTEGER")
        )
        await conn.execute(
            text("ALTER TABLE searches ADD COLUMN IF NOT EXISTS anchor_ids TEXT")
        )
        await conn.execute(
            text(
                "ALTER TABLE listings ADD COLUMN IF NOT EXISTS section_slug VARCHAR(64)"
            )
        )
        await conn.execute(
            text(
                "ALTER TABLE search_hits ADD COLUMN IF NOT EXISTS telegram_message_id BIGINT"
            )
        )
        await conn.execute(
            text(
                "ALTER TABLE watches ADD COLUMN IF NOT EXISTS telegram_message_id BIGINT"
            )
        )
        if os.getenv("WIPE_DB", "").strip() == "1":
            await conn.execute(
                text(
                    "TRUNCATE notifications, watches, search_hits, listings, "
                    "searches, users RESTART IDENTITY CASCADE"
                )
            )
            logger.warning("WIPE_DB: все строки бота удалены")
    logger.info(
        "Таблицы созданы через metadata.create_all (для продакшена: alembic upgrade head)"
    )


async def run_bot() -> None:
    bot = Bot(token=settings.telegram_bot_token)
    dp = create_dispatcher(bot)

    await init_db()

    asyncio.create_task(scan_searches_loop(bot), name="scan_searches")
    asyncio.create_task(scan_watches_loop(bot), name="scan_watches")

    logger.info("Бот запущен (long polling)")
    await dp.start_polling(bot)


def main() -> None:
    if not settings.telegram_bot_token:
        logger.error(NO_TOKEN_MESSAGE)
        print(NO_TOKEN_MESSAGE)
        raise SystemExit(0)

    asyncio.run(run_bot())


if __name__ == "__main__":
    main()