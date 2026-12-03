from __future__ import annotations

import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from bazos import BazosClient, parse_detail_html, parse_list_html

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def list_html() -> str:
    return (FIXTURES / "list.html").read_text(encoding="utf-8")


@pytest.fixture
def detail_html() -> str:
    return (FIXTURES / "detail.html").read_text(encoding="utf-8")


def test_parse_list_html_offline(list_html: str) -> None:
    cards = parse_list_html(list_html)
    assert len(cards) >= 2

    priced = [c for c in cards if c.price_czk is not None]
    assert priced, "expected at least one card with a parsed price"

    card = priced[0]
    assert isinstance(card.bazos_id, int)
    assert card.bazos_id > 0
    assert card.title
    assert card.price_czk is not None and card.price_czk > 0
    assert card.url.startswith("https://auto.bazos.cz/inzerat/")
    assert "226928065" in card.url or any(c.bazos_id == 226928065 for c in cards)


def test_parse_detail_html_offline(detail_html: str) -> None:
    url = (
        "https://auto.bazos.cz/inzerat/226928065/"
        "skoda-fabia-4-10tsi-ambition-70kw-cz-1maj-2022.php"
    )
    detail = parse_detail_html(detail_html, url)

    assert detail.bazos_id == 226928065
    assert not detail.removed
    assert "Fabia" in detail.title
    assert detail.price_czk == 249_999
    assert "Vozidlo je po prvním majiteli" in detail.description
    assert detail.city == "Blansko"
    assert detail.zip_code == "680 01"
    assert detail.section_slug == "skoda"
    assert detail.photo_urls
    assert all("/img/" in u for u in detail.photo_urls)


def test_bazos_client_parse_methods_match_module(list_html: str, detail_html: str) -> None:
    client = BazosClient()
    url = (
        "https://auto.bazos.cz/inzerat/226928065/"
        "skoda-fabia-4-10tsi-ambition-70kw-cz-1maj-2022.php"
    )
    assert client.parse_list_html(list_html) == parse_list_html(list_html)
    assert client.parse_detail_html(detail_html, url) == parse_detail_html(detail_html, url)


def test_parse_price_czk() -> None:
    from bazos.client import parse_price_czk

    assert parse_price_czk("  184 800 Kč") == 184_800
    assert parse_price_czk("Dohodou") is None