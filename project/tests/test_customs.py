import asyncio
import json
import sys
from datetime import date
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pricing import customs
from pricing.customs import Rates, age_code, duty_eur, quote_usd, total_usd

GRID = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "autogood_grid.json").read_text()
)
YEAR_FOR_AGE = {0: 2026, 1: 2022, 2: 2018}  # при now_year=2026


@pytest.mark.parametrize("point", GRID, ids=lambda p: f"{p['fuel']}-{p['price_eur']}-{p['volume']}-a{p['age']}")
def test_matches_autogood_grid(point):
    """Свой расчёт совпадает с эталонными ответами AutoGood."""
    assert duty_eur(point["price_eur"], point["volume"], point["age"], point["fuel"]) == pytest.approx(
        point["duty"], abs=0.5
    )
    rates = Rates(0.0, point["eur_byn"], point["usd_byn"], date.today())
    mine = total_usd(
        point["price_eur"],
        point["volume"],
        YEAR_FOR_AGE[point["age"]],
        point["fuel"],
        rates,
        now_year=2026,
    )
    assert abs(mine - round(point["total_usd"])) <= 1


def test_age_code_groups():
    assert age_code(2024, now_year=2026) == 0
    assert age_code(2023, now_year=2026) == 1  # ровно 3 года
    assert age_code(2021, now_year=2026) == 1  # ровно 5 лет
    assert age_code(2020, now_year=2026) == 2


def test_age_code_follows_current_year():
    assert age_code(2030, now_year=2031) == 0
    assert age_code(2030, now_year=2034) == 1
    assert age_code(2030, now_year=2036) == 2


def test_duty_independent_of_price_for_older_cars():
    assert duty_eur(5000, 1600, 1, "petrol") == duty_eur(50000, 1600, 1, "petrol") == 2000


def test_new_car_takes_larger_of_percent_and_minimum():
    # до 8500 €: 54% против 2,5 €/см³
    assert duty_eur(8000, 1000, 0, "petrol") == pytest.approx(8000 * 0.54 * 0.5)
    assert duty_eur(5000, 3000, 0, "petrol") == pytest.approx(3000 * 2.5 * 0.5)


def test_petrol_and_diesel_same_duty():
    assert duty_eur(10000, 2000, 1, "petrol") == duty_eur(10000, 2000, 1, "diesel")


def test_electric_has_no_duty():
    assert duty_eur(30000, None, 0, "electric") == 0


def _rates():
    return Rates(czk_byn=0.1414, eur_byn=3.2878, usd_byn=2.997, fetched_on=date.today())


def _patch_rates(monkeypatch, rates):
    async def fake(client):
        return rates

    monkeypatch.setattr(customs, "get_rates", fake)


def test_quote_usd_needs_year(monkeypatch):
    _patch_rates(monkeypatch, _rates())
    q = asyncio.run(quote_usd(250_000, None, 1600, "petrol", client=object()))
    assert q.usd_net is None and "year" in q.note and not q.transient


def test_quote_usd_needs_volume_for_ice_only(monkeypatch):
    _patch_rates(monkeypatch, _rates())
    q = asyncio.run(quote_usd(250_000, 2020, None, "petrol", client=object()))
    assert q.usd_net is None and "volume" in q.note
    ev = asyncio.run(quote_usd(900_000, 2022, None, "electric", client=object()))
    assert ev.usd_net is not None


def test_quote_usd_ignores_fake_prices(monkeypatch):
    _patch_rates(monkeypatch, _rates())
    q = asyncio.run(quote_usd(1, 2020, 1600, "petrol", client=object()))
    assert q.usd_net is None and "price" in q.note
    q = asyncio.run(quote_usd(None, 2020, 1600, "petrol", client=object()))
    assert q.usd_net is None


def test_quote_usd_subtracts_1000(monkeypatch):
    _patch_rates(monkeypatch, _rates())
    q = asyncio.run(quote_usd(250_000, 2022, 1600, "petrol", client=object()))
    assert q.usd_net == q.usd_gross - 1000


def test_quote_usd_rates_down_is_transient(monkeypatch):
    _patch_rates(monkeypatch, None)
    q = asyncio.run(quote_usd(250_000, 2020, 1600, "petrol", client=object()))
    assert q.usd_net is None and q.transient


class _Resp:
    def __init__(self, rate, scale):
        self._d = {"Cur_OfficialRate": rate, "Cur_Scale": scale}

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


class _Client:
    def __init__(self):
        self.calls = 0
        self.fail = False

    async def get(self, url):
        import httpx

        self.calls += 1
        if self.fail:
            raise httpx.ConnectError("down")
        code = url.split("?")[0].rsplit("/", 1)[1]
        return {"CZK": _Resp(14.0, 100), "EUR": _Resp(3.2878, 1), "USD": _Resp(2.997, 1)}[code]


def test_rates_are_cached_for_the_day():
    customs.reset_rates_cache()
    client = _Client()
    first = asyncio.run(customs.get_rates(client))
    second = asyncio.run(customs.get_rates(client))
    assert first is second
    assert client.calls == 3  # CZK, EUR, USD один раз за сутки
    assert first.czk_byn == pytest.approx(0.14)


def test_stale_rates_are_used_when_nbrb_is_down():
    customs.reset_rates_cache()
    client = _Client()
    rates = asyncio.run(customs.get_rates(client))
    from datetime import timedelta

    customs._cache = Rates(
        rates.czk_byn, rates.eur_byn, rates.usd_byn, date.today() - timedelta(days=2)
    )
    client.fail = True
    assert asyncio.run(customs.get_rates(client)).eur_byn == rates.eur_byn
    customs._cache = Rates(
        rates.czk_byn, rates.eur_byn, rates.usd_byn, date.today() - timedelta(days=30)
    )
    assert asyncio.run(customs.get_rates(client)) is None
    customs.reset_rates_cache()
