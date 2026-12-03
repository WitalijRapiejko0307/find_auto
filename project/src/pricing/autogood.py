from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from pricing.customs import age_code  # noqa: F401  (общая функция возраста)

NBRB_CZK_URL = "https://api.nbrb.by/exrates/rates/CZK?parammode=2"
NBRB_EUR_URL = "https://api.nbrb.by/exrates/rates/EUR?parammode=2"
CALC_URL = "https://autogood.by/calc/calc-tax.php"

_USD_TOTAL = re.compile(
    r"(\d[\d\s]*)\s*(?:&nbsp;)?\$",
    re.IGNORECASE,
)


@dataclass
class PriceQuote:
    usd_net: int | None
    usd_gross: int | None
    note: str


def parse_usd_total(html: str) -> int | None:
    query = re.search(r"total_usd=([0-9]+(?:\.[0-9]+)?)", html)
    if query:
        return int(round(float(query.group(1))))
    tagged = re.search(
        r"<strong>\s*([0-9][0-9\s]*)\s*</strong>(?:&nbsp;|\s)*"
        r"<span[^>]*>\s*\$\s*</span>",
        html,
        re.IGNORECASE,
    )
    if tagged:
        return int(re.sub(r"\s+", "", tagged.group(1)))
    for m in _USD_TOTAL.finditer(html):
        raw = re.sub(r"\s+", "", m.group(1))
        if raw.isdigit():
            return int(raw)
    return None


def _czk_to_eur(price_czk: int, czk: dict, eur: dict) -> float:
    czk_rate = float(czk["Cur_OfficialRate"])
    czk_scale = int(czk["Cur_Scale"])
    eur_rate = float(eur["Cur_OfficialRate"])
    eur_scale = int(eur["Cur_Scale"])
    return price_czk * (czk_rate / czk_scale) / (eur_rate / eur_scale)


def _fuel_flags(fuel: str | None) -> tuple[bool, bool, bool, bool, bool]:
    if fuel == "electric":
        return True, False, False, False, False
    if fuel == "erev":
        return False, False, False, False, True
    # Для бензина, дизеля и нераспознанного ДВС пошлина одна и та же.
    # Пустые переключатели AutoGood считает как пошлину 0.
    return False, True, True, False, False


def _build_calc_offer(
    eur_price: float,
    volume_cc: int | None,
    year: int,
    fuel: str | None,
) -> str:
    electro, fuel_radio, petrol, diesel, erev = _fuel_flags(fuel)
    volume = 0 if volume_cc is None else volume_cc
    parts = [
        f"{eur_price:.2f}",
        str(electro).lower(),
        str(fuel_radio).lower(),
        "true",
        "false",
        str(petrol).lower(),
        str(diesel).lower(),
        str(volume),
        str(age_code(year)),
        "true",
        str(erev).lower(),
    ]
    return "&".join(parts)


async def quote_usd(
    price_czk: int,
    year: int | None,
    volume_cc: int | None,
    fuel: str | None,
    client: httpx.AsyncClient | None = None,
) -> PriceQuote:
    if year is None:
        return PriceQuote(None, None, "year is missing")

    # Эталонный калькулятор: в боте больше не используется для расчёта, только для
    # еженедельной сверки (см. pricing/autocheck.py).
    electric_or_erev = fuel in ("electric", "erev")
    if not electric_or_erev and volume_cc is None:
        return PriceQuote(None, None, "volume is missing")

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(timeout=30.0)

    try:
        czk_resp = await client.get(NBRB_CZK_URL)
        eur_resp = await client.get(NBRB_EUR_URL)
        if czk_resp.status_code != 200 or eur_resp.status_code != 200:
            return PriceQuote(None, None, "exchange rate request failed")

        czk = czk_resp.json()
        eur = eur_resp.json()
        eur_price = _czk_to_eur(price_czk, czk, eur)
        calc_offer = _build_calc_offer(eur_price, volume_cc, year, fuel)

        form = {"calc_offer": calc_offer}
        calc_resp = await client.post(CALC_URL, data=form)
        if calc_resp.status_code != 200:
            return PriceQuote(None, None, "autogood calculator request failed")

        usd_gross = parse_usd_total(calc_resp.text)
        if usd_gross is None:
            return PriceQuote(None, None, "USD total not found in response")

        usd_net = usd_gross - 1000
        return PriceQuote(usd_net, usd_gross, "")
    except httpx.HTTPError as exc:
        return PriceQuote(None, None, f"http error: {exc}")
    finally:
        if owns_client:
            await client.aclose()