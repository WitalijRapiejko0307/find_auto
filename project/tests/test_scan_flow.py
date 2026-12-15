"""Сквозная проверка обхода поисков на настоящем Postgres.

Запускается только если задан TEST_DATABASE_URL, например
postgresql+asyncpg://bot:bot@localhost:55432/bot. Таблицы пересоздаются.
"""

import asyncio
import os
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

TEST_DB = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL is not set")

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import jobs
from app.models import Base, Listing, Search, SearchHit, User, Watch
from bazos.client import BazosBlocked, ListingCard, ListingDetail
from pricing import customs


class FakeBot:
    def __init__(self):
        self.sent = []
        self.deleted = []
        self._next = 100

    async def _send(self, kind, chat_id, text):
        self._next += 1
        self.sent.append((kind, chat_id, text))
        return SimpleNamespace(message_id=self._next)

    async def send_message(self, chat_id, text, **kw):
        return await self._send("message", chat_id, text)

    async def send_photo(self, chat_id, photo, caption="", **kw):
        return await self._send("photo", chat_id, caption)

    async def delete_message(self, chat_id, message_id):
        self.deleted.append(message_id)


class FakeBazos:
    def __init__(self, ads, blocked=False):
        self.ads = ads  # bazos_id -> dict(title, description, price)
        self.blocked = blocked
        self.detail_calls = []
        self.search_kwargs = None

    def _card(self, bazos_id):
        ad = self.ads[bazos_id]
        return ListingCard(
            bazos_id=bazos_id,
            url=f"https://auto.bazos.cz/inzerat/{bazos_id}/auto.php",
            title=ad["title"],
            snippet=ad["description"][:50],
            price_czk=ad["price"],
            city="Brno",
            zip_code="625 00",
            thumbnail_url=None,
            published_label=None,
        )

    async def search(self, brand_slug, **kwargs):
        self.search_kwargs = kwargs
        if self.blocked:
            raise BazosBlocked("429")
        return [self._card(i) for i in sorted(self.ads, reverse=True)], False

    async def fetch_detail(self, bazos_id, url=None):
        self.detail_calls.append(bazos_id)
        ad = self.ads[bazos_id]
        return ListingDetail(
            bazos_id=bazos_id, url=f"https://auto.bazos.cz/inzerat/{bazos_id}/auto.php",
            title=ad["title"], description=ad["description"], price_czk=ad["price"],
            city="Brno", zip_code="625 00", photo_urls=[], removed=False,
        )


GOOD = {"title": "Škoda Octavia 1.6 TDI", "description": "rok výroby 2018, najeto 120000 km", "price": 250_000}
OLD = {"title": "Škoda Fabia 1.2", "description": "rok výroby 2005, benzin", "price": 50_000}


@pytest.fixture(autouse=True)
def _rates(monkeypatch):
    rates = customs.Rates(0.14, 3.2878, 2.997, date.today())

    async def fake(client):
        return rates

    monkeypatch.setattr(customs, "get_rates", fake)


def _run(scenario):
    async def main():
        engine = create_async_engine(TEST_DB)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        original = jobs.async_session_factory
        jobs.async_session_factory = factory
        try:
            async with factory() as s:
                user = User(telegram_id=777)
                s.add(user)
                await s.flush()
                s.add(Search(user_id=user.id, brand_slug="skoda", year_from=2015, fuel="any", active=True))
                await s.commit()
            return await scenario(factory)
        finally:
            jobs.async_session_factory = original
            await engine.dispose()

    return asyncio.run(main())


async def _hits(factory):
    async with factory() as s:
        rows = (await s.execute(select(SearchHit))).scalars().all()
        return {h.bazos_id: h for h in rows}


def test_first_pass_sends_only_matching_and_second_pass_does_not_repeat():
    bot, bazos = FakeBot(), FakeBazos({1001: GOOD, 1002: OLD})

    async def scenario(factory):
        assert await jobs.scan_searches_once(bot, bazos, None) is True
        assert len(bot.sent) == 1
        assert "Octavia" in bot.sent[0][2]
        hits = await _hits(factory)
        assert hits[1001].notified and not hits[1002].notified
        sent_after_first = len(bot.sent)
        assert await jobs.scan_searches_once(bot, bazos, None) is True
        assert len(bot.sent) == sent_after_first
        async with factory() as s:
            assert (await s.get(Search, 1)).anchor_ids is not None

    _run(scenario)
    assert "hlokalita" not in (bazos.search_kwargs or {})


async def _watch(factory, bazos_id, price):
    async with factory() as s:
        user = (await s.execute(select(User))).scalars().first()
        s.add(Watch(user_id=user.id, bazos_id=bazos_id, last_price_czk=price, active=True))
        await s.commit()


async def _active_watches(factory):
    async with factory() as s:
        return (await s.execute(select(Watch).where(Watch.active.is_(True)))).scalars().all()


def test_price_change_of_unwatched_card_is_not_resent():
    bot, bazos = FakeBot(), FakeBazos({1001: dict(GOOD)})

    async def scenario(factory):
        await jobs.scan_searches_once(bot, bazos, None)
        assert len(bot.sent) == 1
        bazos.ads[1001]["price"] = 230_000
        calls = len(bazos.detail_calls)
        await jobs.scan_searches_once(bot, bazos, None)
        assert len(bot.sent) == 1
        assert len(bazos.detail_calls) == calls

    _run(scenario)


def test_watched_card_price_change_up_or_down_sends_update_with_two_buttons():
    bot, bazos = FakeBot(), FakeBazos({1001: dict(GOOD)})

    async def scenario(factory):
        await jobs.scan_searches_once(bot, bazos, None)
        await _watch(factory, 1001, 250_000)
        bazos.ads[1001]["price"] = 260_000  # рост тоже показываем
        await jobs.scan_watches_once(bot, bazos, None)
        assert len(bot.sent) == 2
        assert "250000 → 260000" in bot.sent[1][2]
        assert bot.deleted == [101]
        bazos.ads[1001]["price"] = 259_900  # даже небольшое снижение
        await jobs.scan_watches_once(bot, bazos, None)
        assert len(bot.sent) == 3
        await jobs.scan_watches_once(bot, bazos, None)  # без изменений тишина
        assert len(bot.sent) == 3

    _run(scenario)


def test_watched_card_text_change_and_removal():
    bot, bazos = FakeBot(), FakeBazos({1001: dict(GOOD)})

    async def scenario(factory):
        await jobs.scan_searches_once(bot, bazos, None)
        await _watch(factory, 1001, 250_000)
        bazos.ads[1001]["description"] = GOOD["description"] + ", nové rozvody"
        await jobs.scan_watches_once(bot, bazos, None)
        assert len(bot.sent) == 2
        assert "заголовок или описание" in bot.sent[1][2]
        assert len(await _active_watches(factory)) == 1

    _run(scenario)


def test_translation_is_kept_when_text_is_unchanged():
    bot, bazos = FakeBot(), FakeBazos({1001: dict(GOOD)})

    async def scenario(factory):
        await jobs.scan_searches_once(bot, bazos, None)
        await _watch(factory, 1001, 250_000)
        async with factory() as s:
            first = (await s.get(Listing, 1001)).translation
        assert first
        bazos.ads[1001]["price"] = 240_000  # цена другая, текст тот же
        calls = []
        real = jobs.translate_cs_ru
        jobs.translate_cs_ru = lambda *a, **k: calls.append(1) or real(*a, **k)
        try:
            await jobs.scan_watches_once(bot, bazos, None)
        finally:
            jobs.translate_cs_ru = real
        assert calls == []

    _run(scenario)


def test_first_pass_limit(monkeypatch):
    monkeypatch.setattr(jobs.settings, "first_send_limit", 2)
    ads = {2000 + i: dict(GOOD, title=f"Škoda Octavia 1.6 TDI #{i}") for i in range(5)}
    bot, bazos = FakeBot(), FakeBazos(ads)

    async def scenario(factory):
        await jobs.scan_searches_once(bot, bazos, None)
        assert len(bot.sent) == 2

    _run(scenario)


def test_blocked_site_stops_pass_and_reports_failure():
    bot, bazos = FakeBot(), FakeBazos({1001: GOOD}, blocked=True)

    async def scenario(factory):
        assert await jobs.scan_searches_once(bot, bazos, None) is False
        assert bot.sent == []

    _run(scenario)


def test_rates_down_with_max_usd_does_not_lose_the_listing(monkeypatch):
    bot, bazos = FakeBot(), FakeBazos({1001: GOOD})

    async def down(client):
        return None

    async def scenario(factory):
        async with factory() as s:
            row = await s.get(Search, 1)
            row.max_usd = 30000
            await s.commit()
        monkeypatch.setattr(customs, "get_rates", down)
        await jobs.scan_searches_once(bot, bazos, None)
        assert bot.sent == []
        assert await _hits(factory) == {}  # хит не создан: объявление разберём позже

    _run(scenario)
