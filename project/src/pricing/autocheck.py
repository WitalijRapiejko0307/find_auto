"""Еженедельная сверка своего расчёта с AutoGood (эталон)."""

from __future__ import annotations

import asyncio
import logging

import httpx

from pricing import autogood, customs

logger = logging.getLogger(__name__)

# (цена Kč, год, объём, топливо)
SAMPLES = (
    (250_000, 2020, 1600, "petrol"),
    (400_000, 2018, 2000, "diesel"),
    (180_000, 2012, 1400, "petrol"),
    (600_000, 2024, 1500, "petrol"),
    (350_000, 2021, 1998, "diesel"),
    (900_000, 2023, None, "electric"),
)
MAX_REL_DIFF = 0.01
MAX_ABS_DIFF = 50


async def compare_with_autogood(http: httpx.AsyncClient) -> list[str]:
    """Возвращает список расхождений; пустой список — всё сходится."""
    problems: list[str] = []
    for price_czk, year, volume, fuel in SAMPLES:
        mine = await customs.quote_usd(price_czk, year, volume, fuel, client=http)
        await asyncio.sleep(1.5)
        theirs = await autogood.quote_usd(price_czk, year, volume, fuel, client=http)
        await asyncio.sleep(1.5)
        if mine.usd_gross is None or theirs.usd_gross is None:
            problems.append(f"{price_czk} Kč {year}: нет расчёта ({mine.note or theirs.note})")
            continue
        diff = abs(mine.usd_gross - theirs.usd_gross)
        if diff > MAX_ABS_DIFF and diff / theirs.usd_gross > MAX_REL_DIFF:
            problems.append(
                f"{price_czk} Kč {year} {volume} {fuel}: свой {mine.usd_gross} USD, "
                f"AutoGood {theirs.usd_gross} USD"
            )
    return problems
