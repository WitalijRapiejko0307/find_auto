import sys
from pathlib import Path
from types import SimpleNamespace

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app.bot import format_usd_line
from app.jobs import listing_excluded_by_brand, listing_matches_search


def _search(**kw):
    base = dict(
        exclude_brands=None, year_from=None, year_to=None, mileage_to=None,
        volume_from=None, volume_to=None, fuel=None, gearbox=None,
        exclude_accident=False, max_usd=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _listing(**kw):
    base = dict(
        removed=False, section_slug="skoda", url="https://auto.bazos.cz/inzerat/1/skoda-fabia.php",
        title="Škoda Fabia", year=2018, mileage_km=100000, volume_cc=1200, fuel="petrol",
        gearbox="manual", accident=None, usd_net=8000, usd_gross=9000, price_note="",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_removed_never_matches():
    assert not listing_matches_search(_listing(removed=True), _search())


def test_year_and_volume_filters_need_known_values():
    assert not listing_matches_search(_listing(year=None), _search(year_from=2015))
    assert not listing_matches_search(_listing(volume_cc=None), _search(volume_from=1000))
    assert listing_matches_search(_listing(), _search(year_from=2015, volume_from=1000, volume_to=1400))
    assert not listing_matches_search(_listing(year=2014), _search(year_from=2015))
    assert not listing_matches_search(_listing(volume_cc=1600), _search(volume_to=1400))


def test_unknown_mileage_fuel_gearbox_pass():
    assert listing_matches_search(_listing(mileage_km=None, fuel=None, gearbox=None),
                                  _search(mileage_to=150000, fuel="diesel", gearbox="auto"))
    assert not listing_matches_search(_listing(), _search(fuel="diesel"))
    assert not listing_matches_search(_listing(mileage_km=200000), _search(mileage_to=150000))


def test_max_usd_requires_known_price():
    assert not listing_matches_search(_listing(usd_net=None), _search(max_usd=10000))
    assert not listing_matches_search(_listing(usd_net=12000), _search(max_usd=10000))
    assert listing_matches_search(_listing(usd_net=9000), _search(max_usd=10000))


def test_accident_filter():
    assert not listing_matches_search(_listing(accident=True), _search(exclude_accident=True))
    assert listing_matches_search(_listing(accident=None), _search(exclude_accident=True))


def test_excluded_brand_by_section_slug_and_title():
    assert listing_excluded_by_brand(_listing(), _search(exclude_brands="skoda"))
    assert listing_excluded_by_brand(
        _listing(section_slug=None, url="https://auto.bazos.cz/inzerat/1/x.php", title="BMW 320d"),
        _search(exclude_brands="bmw"),
    )
    assert not listing_excluded_by_brand(_listing(), _search(exclude_brands="bmw,audi"))


def test_usd_line_messages():
    assert "Примерно 8000 USD" in format_usd_line(_listing())
    assert "пошлина принята 0" in format_usd_line(_listing(fuel="electric"))
    assert "объём" in format_usd_line(_listing(usd_net=None, price_note="volume is missing"))
    assert "год" in format_usd_line(_listing(usd_net=None, price_note="year is missing"))
    assert "курсы" in format_usd_line(_listing(usd_net=None, price_note="exchange rate unavailable"))
