# Бот поиска авто на Bazos.cz

Telegram-бот (aiogram 3) ищет объявления по сохранённым фильтрам, переводит описание и оценивает цену в USD.

Код лежит в каталоге `project`. Команды ниже выполняются из него. Постановка — в `docs/postanovka.md`.

## Быстрый старт

1. Скопируйте переменные окружения:

   ```bash
   cp .env.example .env
   ```

   Укажите `TELEGRAM_BOT_TOKEN` (токен от [@BotFather](https://t.me/BotFather)).

2. Поднимите PostgreSQL:

   ```bash
   docker compose up -d postgres
   ```

3. Примените миграции:

   ```bash
   export DATABASE_URL=postgresql+psycopg2://bot:bot@localhost:5433/bot
   alembic upgrade head
   ```

4. Запустите бота локально:

   ```bash
   export PYTHONPATH=src
   python -m app.main
   ```

   Или целиком в Docker: `docker compose up --build`.

## Проверка без токена

```bash
PYTHONPATH=src python -m app.healthcheck
```

## Команды бота

`/start`, `/find`, `/searches`, `/off`, `/watches`, `/unwatch`