import asyncio
import sys
from pathlib import Path

import httpx
import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from bazos import BazosBlocked, BazosClient, BazosTemporaryError
from bazos.client import PAGE_SIZE

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FORBIDDEN = ("hlokalita", "humkreis", "order")


def _client(handler) -> BazosClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    return BazosClient(client=http, pause_seconds=0)


def _list_page(first_id: int, count: int = PAGE_SIZE) -> str:
    cards = []
    for i in range(count):
        n = first_id - i
        cards.append(
            f'<div class="inzeraty inzeratyflex"><div class="inzeratynadpis">'
            f'<h2 class=nadpis><a href="/inzerat/{n}/auto-{n}.php">Auto {n}</a></h2>'
            f'<div class=popis>text</div></div>'
            f'<div class="inzeratycena"><b><span translate="no">100 000 Kč</span></b></div>'
            f'<div class="inzeratylok">Brno<br>625 00</div></div>'
        )
    return "<html><body>" + "".join(cards) + "</body></html>"


def test_search_sends_only_allowed_params():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=_list_page(1000, 5))

    client = _client(handler)
    asyncio.run(
        client.search("skoda", query="octavia", price_from=100, price_to=500, max_pages=1)
    )
    params = dict(seen[0].url.params)
    assert params["hledat"] == "octavia"
    assert params["cenaod"] == "100" and params["cenado"] == "500"
    for name in FORBIDDEN:
        assert name not in params
    assert seen[0].url.path == "/skoda/"


def test_search_url_without_brand_is_site_root():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text=_list_page(1000, 3))

    asyncio.run(_client(handler).search("", query="x", max_pages=1))
    assert seen[0].url.path == "/"


def test_search_stops_when_page_is_all_known():
    pages = []

    def handler(request):
        pages.append(request.url.params.get("crp", "0"))
        first = 5000 - len(pages) * PAGE_SIZE
        return httpx.Response(200, text=_list_page(first))

    # страница №2 целиком известна — обход должен остановиться на ней
    known = {5000 - 2 * PAGE_SIZE - i for i in range(PAGE_SIZE)}
    cards, hit_anchor = asyncio.run(_client(handler).search("skoda", max_pages=10, known_ids=known))
    assert len(pages) == 2
    assert not hit_anchor
    assert len(cards) == 2 * PAGE_SIZE


def test_search_stops_at_anchor():
    def handler(request):
        return httpx.Response(200, text=_list_page(1000, PAGE_SIZE))

    cards, hit_anchor = asyncio.run(_client(handler).search("skoda", max_pages=5, stop_ids={990}))
    assert hit_anchor
    assert [c.bazos_id for c in cards][-1] == 991


def test_search_respects_page_limit():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, text=_list_page(100000 - len(calls) * PAGE_SIZE))

    asyncio.run(_client(handler).search("skoda", max_pages=3))
    assert len(calls) == 3


@pytest.mark.parametrize("status", [403, 429, 503])
def test_search_block_statuses_raise_blocked(status):
    client = _client(lambda request: httpx.Response(status))
    with pytest.raises(BazosBlocked):
        asyncio.run(client.search("skoda", max_pages=1))


def test_server_error_is_temporary():
    client = _client(lambda request: httpx.Response(500))
    with pytest.raises(BazosTemporaryError):
        asyncio.run(client.search("skoda", max_pages=1))


URL = "https://auto.bazos.cz/inzerat/226928065/skoda-fabia.php"


@pytest.mark.parametrize("status", [404, 410])
def test_detail_gone_is_removed(status):
    detail = asyncio.run(_client(lambda r: httpx.Response(status)).fetch_detail(226928065, URL))
    assert detail.removed


@pytest.mark.parametrize("status", [403, 429, 503])
def test_detail_block_is_not_removed(status):
    with pytest.raises(BazosBlocked):
        asyncio.run(_client(lambda r: httpx.Response(status)).fetch_detail(226928065, URL))


def test_detail_page_without_markup_is_temporary_not_removed():
    client = _client(lambda r: httpx.Response(200, text="<html><body>captcha</body></html>"))
    with pytest.raises(BazosTemporaryError):
        asyncio.run(client.fetch_detail(226928065, URL))


def test_detail_ok():
    html = (FIXTURES / "detail.html").read_text(encoding="utf-8")
    detail = asyncio.run(_client(lambda r: httpx.Response(200, text=html)).fetch_detail(226928065, URL))
    assert not detail.removed and not detail.parse_failed
    assert detail.price_czk == 249_999


def test_search_continues_after_short_page():
    """Страница из 39 карточек не конец списка: Bazoš иногда отдаёт меньше 40."""
    pages = {0: _list_page(5000, 39), PAGE_SIZE: _list_page(4000, PAGE_SIZE), 2 * PAGE_SIZE: ""}

    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params.get("crp", 0) or 0) if "crp" in request.url.params else 0
        if offset == 0 and request.url.path.rstrip("/").split("/")[-1].isdigit():
            offset = int(request.url.path.rstrip("/").split("/")[-1])
        return httpx.Response(200, text=pages.get(offset, ""))

    client = _client(handler)
    cards, _ = asyncio.run(client.search("peugeot", max_pages=5))
    assert len(cards) == 39 + PAGE_SIZE


def test_absurd_price_is_dropped():
    from bazos.client import parse_price_czk

    assert parse_price_czk("99 999 999 999 999 Kč") is None
    assert parse_price_czk("129 900 Kč") == 129900


def test_search_treats_404_after_first_page_as_end_of_list():
    """Bazoš отвечает 404 на смещение за концом результата: карточки первой страницы сохраняются."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "crp" in request.url.params or request.url.path.rstrip("/").split("/")[-1].isdigit():
            return httpx.Response(404, text="")
        return httpx.Response(200, text=_list_page(5000, 12))

    cards, _ = asyncio.run(_client(handler).search("seat", query="leon", max_pages=5))
    assert len(cards) == 12


def test_search_404_on_first_page_still_raises():
    import pytest

    from bazos.client import BazosError

    with pytest.raises(BazosError):
        asyncio.run(_client(lambda r: httpx.Response(404, text="")).search("seat", max_pages=5))


def _card_html(n: int, top: bool) -> str:
    marker = '<span class="velikost10"> - <span title="TOP" class="ztop">TOP</span> - [7.12. 2026]</span>' if top else ""
    return (
        f'<div class="inzeraty inzeratyflex"><div class="inzeratynadpis">'
        f'<h2 class=nadpis><a href="/inzerat/{n}/auto-{n}.php">Auto {n}</a></h2>{marker}'
        f'<div class=popis>text</div></div>'
        f'<div class="inzeratycena"><b><span translate="no">100 000 Kč</span></b></div>'
        f'<div class="inzeratylok">Brno<br>625 00</div></div>'
    )


def test_top_cards_are_marked():
    html = "<html><body>" + _card_html(10, True) + _card_html(20, False) + "</body></html>"
    cards = BazosClient.parse_list_html(None, html)  # type: ignore[arg-type]
    assert [(c.bazos_id, c.is_top) for c in cards] == [(10, True), (20, False)]


def test_top_anchor_does_not_hide_new_cards_below_it():
    """Якорь из закреплённых (TOP) не должен останавливать обход до свежих объявлений."""
    page = "<html><body>" + "".join(
        [_card_html(1, True), _card_html(2, True), _card_html(900, False), _card_html(800, False)]
    ) + "</body></html>"
    cards, hit_anchor = asyncio.run(
        _client(lambda r: httpx.Response(200, text=page)).search("seat", max_pages=1, stop_ids={1, 2, 3})
    )
    assert not hit_anchor
    assert [c.bazos_id for c in cards] == [1, 2, 900, 800]


def test_normal_anchor_still_stops_after_top_cards():
    page = "<html><body>" + "".join(
        [_card_html(1, True), _card_html(900, False), _card_html(800, False)]
    ) + "</body></html>"
    cards, hit_anchor = asyncio.run(
        _client(lambda r: httpx.Response(200, text=page)).search("seat", max_pages=1, stop_ids={800})
    )
    assert hit_anchor
    assert [c.bazos_id for c in cards] == [1, 900]


def test_redirect_to_section_list_means_listing_removed():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/inzerat/"):
            return httpx.Response(301, headers={"location": "https://auto.bazos.cz/inzeraty/volvo-c30/"})
        return httpx.Response(200, text=_list_page(5000, 3))

    detail = asyncio.run(
        _client(handler).fetch_detail(226109397, "https://auto.bazos.cz/inzerat/226109397/volvo-c30.php")
    )
    assert detail.removed
