"""Собственный расчёт цены «под ключ» в Беларуси.

Формула восстановлена по ответам AutoGood и сверена с ними (см. tests/test_customs.py
и docs/postanovka-kalkulyator.md). Допущения постоянные: физлицо, льгота 50% по указу
№140, из итога в USD вычитается 1000.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import httpx

logger = logging.getLogger(__name__)

NBRB_URL = "https://api.nbrb.by/exrates/rates/{code}?parammode=2"

# Постоянные суммы. Задаются здесь одним местом: если AutoGood поменяет услуги
# или доставку, правится одно значение.
DELIVERY_EUR = 1500.0
CUSTOMS_FEE_BYN = 120.0
# декларант, склад, ЭПТС
SERVICES_BASE_BYN = 350.0 + 110.0 + 170.0
# Услуги AutoGood: 870 BYN для авто дешевле 14 000 €, 1120 BYN — от 14 000 €.
AUTOGOOD_FEE_BYN = 870.0
AUTOGOOD_FEE_HIGH_BYN = 1120.0
AUTOGOOD_FEE_THRESHOLD_EUR = 14_000
UTIL_FEE_BYN_UNDER_3 = 624.92
UTIL_FEE_BYN_OVER_3 = 1282.02
DISCOUNT = 0.5
USD_DEDUCTION = 1000
MIN_REAL_PRICE_CZK = 10_000
STALE_RATES_DAYS = 5

# Пошлина старше 3 лет: €/см³ по верхней границе объёма.
_RATES_3_5 = ((1000, 1.5), (1500, 1.7), (1800, 2.5), (2300, 2.7), (3000, 3.0))
_RATE_3_5_ABOVE = 3.6
_RATES_5_PLUS = ((1000, 3.0), (1500, 3.2), (1800, 3.5), (2300, 4.8), (3000, 5.0))
_RATE_5_PLUS_ABOVE = 5.7
# Младше 3 лет: (верхняя граница стоимости €, процент, минимум €/см³).
_NEW_BRACKETS = (
    (8_500, 0.54, 2.5),
    (16_700, 0.48, 3.5),
    (42_300, 0.48, 5.5),
    (84_500, 0.48, 7.5),
    (169_000, 0.48, 15.0),
)
_NEW_LAST = (0.48, 20.0)
# Гибрид EREV: по ответам AutoGood пошлина 15% от стоимости (до льготы), плюс НДС 20%
# с базы «половина цены + пошлина».
EREV_DUTY_PERCENT = 0.15
VAT_PERCENT = 0.20


@dataclass
class PriceQuote:
    usd_net: int | None
    usd_gross: int | None
    note: str
    # True, если расчёт не вышел из-за временной причины (курсы недоступны).
    transient: bool = False


@dataclass
class Rates:
    czk_byn: float  # BYN за 1 CZK
    eur_byn: float
    usd_byn: float
    fetched_on: date


def age_code(year: int, now_year: int | None = None) -> int:
    """0 — младше 3 лет, 1 — от 3 до 5, 2 — старше 5."""
    if now_year is None:
        now_year = datetime.now(timezone.utc).year
    age = now_year - year
    if age < 3:
        return 0
    if age <= 5:
        return 1
    return 2


def duty_eur(price_eur: float, volume_cc: int | None, age: int, fuel: str | None) -> float:
    """Пошлина в евро после льготы 50%."""
    if fuel == "electric":
        return 0.0
    if fuel == "erev":
        return price_eur * EREV_DUTY_PERCENT * DISCOUNT
    volume = volume_cc or 0
    if age == 0:
        percent, minimum = _NEW_LAST
        for limit, pct, per_cc in _NEW_BRACKETS:
            if price_eur <= limit:
                percent, minimum = pct, per_cc
                break
        base = max(price_eur * percent, minimum * volume)
        return base * DISCOUNT
    table, above = (
        (_RATES_3_5, _RATE_3_5_ABOVE) if age == 1 else (_RATES_5_PLUS, _RATE_5_PLUS_ABOVE)
    )
    per_cc = above
    for limit, rate in table:
        if volume <= limit:
            per_cc = rate
            break
    return per_cc * volume * DISCOUNT


def total_usd(
    price_eur: float,
    volume_cc: int | None,
    year: int,
    fuel: str | None,
    rates: Rates,
    now_year: int | None = None,
) -> int:
    """Итог «под ключ» в USD до вычета 1000, округлённый до целого."""
    age = age_code(year, now_year)
    util = UTIL_FEE_BYN_UNDER_3 if age == 0 else UTIL_FEE_BYN_OVER_3
    autogood = (
        AUTOGOOD_FEE_HIGH_BYN
        if price_eur >= AUTOGOOD_FEE_THRESHOLD_EUR
        else AUTOGOOD_FEE_BYN
    )
    customs_fee = 0.0 if fuel == "electric" else CUSTOMS_FEE_BYN
    fixed_byn = util + customs_fee + SERVICES_BASE_BYN + autogood
    duty = duty_eur(price_eur, volume_cc, age, fuel)
    vat = 0.0
    if fuel == "erev":
        vat = (price_eur * DISCOUNT + duty) * VAT_PERCENT
    eur_total = price_eur + DELIVERY_EUR + duty + vat + fixed_byn / rates.eur_byn
    return int(round(eur_total * rates.eur_byn / rates.usd_byn))


def czk_to_eur(price_czk: int, rates: Rates) -> float:
    return price_czk * rates.czk_byn / rates.eur_byn


# --- курсы НБРБ с суточным кэшем ---------------------------------------------

_cache: Rates | None = None
_lock = asyncio.Lock()


def _today() -> date:
    return datetime.now(timezone.utc).date()


async def _fetch_one(client: httpx.AsyncClient, code: str) -> float:
    response = await client.get(NBRB_URL.format(code=code))
    response.raise_for_status()
    data = response.json()
    return float(data["Cur_OfficialRate"]) / int(data["Cur_Scale"])


async def get_rates(client: httpx.AsyncClient) -> Rates | None:
    """Курсы на сегодня. При сбое — последние известные не старше STALE_RATES_DAYS."""
    global _cache
    today = _today()
    if _cache is not None and _cache.fetched_on == today:
        return _cache
    async with _lock:
        if _cache is not None and _cache.fetched_on == today:
            return _cache
        try:
            czk = await _fetch_one(client, "CZK")
            eur = await _fetch_one(client, "EUR")
            usd = await _fetch_one(client, "USD")
            _cache = Rates(czk_byn=czk, eur_byn=eur, usd_byn=usd, fetched_on=today)
            return _cache
        except (httpx.HTTPError, KeyError, ValueError):
            logger.exception("NBRB rates request failed")
            if _cache is not None and today - _cache.fetched_on <= timedelta(
                days=STALE_RATES_DAYS
            ):
                return _cache
            return None


def reset_rates_cache() -> None:
    global _cache
    _cache = None


async def quote_usd(
    price_czk: int | None,
    year: int | None,
    volume_cc: int | None,
    fuel: str | None,
    client: httpx.AsyncClient | None = None,
) -> PriceQuote:
    if price_czk is None or price_czk < MIN_REAL_PRICE_CZK:
        return PriceQuote(None, None, "price is missing")
    if year is None:
        return PriceQuote(None, None, "year is missing")
    no_volume_needed = fuel in ("electric", "erev")
    if not no_volume_needed and volume_cc is None:
        return PriceQuote(None, None, "volume is missing")

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(timeout=30.0)
    try:
        rates = await get_rates(client)
    finally:
        if owns_client:
            await client.aclose()
    if rates is None:
        return PriceQuote(None, None, "exchange rate unavailable", transient=True)

    gross = total_usd(czk_to_eur(price_czk, rates), volume_cc, year, fuel, rates)
    return PriceQuote(gross - USD_DEDUCTION, gross, "")
