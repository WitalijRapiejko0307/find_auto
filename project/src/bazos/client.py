from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

BASE_URL = "https://auto.bazos.cz"
PAGE_SIZE = 40
MAX_PRICE_CZK = 1_000_000_000

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

_REMOVED_MARKERS = (
    "inzerát neexistuje",
    "inzerat neexistuje",
    "inzerát byl smazán",
    "inzerat byl smazan",
    "inzerát nenalezen",
    "inzerat nenalezen",
)

_INZERAT_HREF_RE = re.compile(r"/inzerat/(\d+)/([^\"'?#]+)")

BROWSER_UA = _BROWSER_UA


class BazosError(Exception):
    """Запрос к Bazoš не удался."""


class BazosBlocked(BazosError):
    """Сайт ответил 403, 429 или 503: похоже на блокировку или перегрузку."""


class BazosTemporaryError(BazosError):
    """Временный сбой: 5xx, сеть или страница без разметки объявления."""


@dataclass
class ListingCard:
    bazos_id: int
    url: str
    title: str
    snippet: str
    price_czk: int | None
    city: str | None
    zip_code: str | None
    thumbnail_url: str | None
    published_label: str | None
    # Платное закрепление (TOP): такие объявления стоят в начале выдачи независимо от даты.
    is_top: bool = False


@dataclass
class ListingDetail:
    bazos_id: int
    url: str
    title: str
    description: str
    price_czk: int | None
    city: str | None
    zip_code: str | None
    photo_urls: list[str]
    removed: bool
    section_slug: str | None = None
    # Страница пришла, но разметки объявления в ней нет (капча, ошибка). Это не «снято».
    parse_failed: bool = False


def parse_price_czk(text: str | None) -> int | None:
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None
    value = int(digits)
    # Больше int32 в базу не пишем; такая «цена» — мусор.
    return value if value <= MAX_PRICE_CZK else None


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _absolute_url(href: str | None) -> str | None:
    if not href:
        return None
    return urljoin(BASE_URL, href)


def _parse_location(raw: str | None) -> tuple[str | None, str | None]:
    if not raw:
        return None, None
    parts = [p.strip() for p in raw.split("<br>") if p.strip()]
    if not parts:
        # BeautifulSoup get_text with newlines
        parts = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(parts) >= 2:
        return parts[0], parts[1]
    if len(parts) == 1:
        if re.fullmatch(r"\d{3}\s?\d{2}", parts[0].replace(" ", "")):
            normalized = parts[0].replace(" ", "")
            if len(normalized) == 5:
                return None, f"{normalized[:3]} {normalized[3:]}"
        return parts[0], None
    return None, None


def _extract_bazos_id_from_url(url: str) -> int | None:
    match = _INZERAT_HREF_RE.search(url)
    if not match:
        return None
    return int(match.group(1))


def _listing_path_from_href(href: str) -> str | None:
    match = _INZERAT_HREF_RE.search(href)
    if not match:
        return None
    return f"/inzerat/{match.group(1)}/{match.group(2)}"


def parse_list_html(html: str) -> list[ListingCard]:
    soup = BeautifulSoup(html, "html.parser")
    cards: list[ListingCard] = []
    seen: set[int] = set()

    for block in soup.select("div.inzeraty.inzeratyflex"):
        link = block.select_one(
            "h2.nadpis a[href*='/inzerat/'], span.nadpis a[href*='/inzerat/']"
        )
        if link is None:
            thumb_link = block.select_one("a[href*='/inzerat/']")
            if thumb_link is None:
                continue
            link = thumb_link

        href = link.get("href", "")
        bazos_id = _extract_bazos_id_from_url(href)
        if bazos_id is None or bazos_id in seen:
            continue
        seen.add(bazos_id)

        path = _listing_path_from_href(href)
        url = _absolute_url(path or href)
        if not url:
            continue

        title = _normalize_whitespace(link.get_text(" ", strip=True))
        popis = block.select_one("div.popis")
        snippet = _normalize_whitespace(popis.get_text(" ", strip=True)) if popis else ""

        price_el = block.select_one("div.inzeratycena")
        price_czk = parse_price_czk(price_el.get_text() if price_el else None)

        loc_el = block.select_one("div.inzeratylok")
        loc_html = str(loc_el) if loc_el else ""
        city, zip_code = _parse_location(loc_html if loc_el else None)
        if loc_el and not city and not zip_code:
            loc_text = loc_el.get_text("\n", strip=True)
            city, zip_code = _parse_location(loc_text)

        img = block.select_one("img.obrazek")
        thumbnail_url = img.get("src") if img and img.get("src") else None
        if thumbnail_url and thumbnail_url.startswith("/"):
            thumbnail_url = urljoin(BASE_URL, thumbnail_url)

        published_el = block.select_one("span.velikost10")
        published_label = (
            _normalize_whitespace(published_el.get_text(" ", strip=True))
            if published_el
            else None
        )

        cards.append(
            ListingCard(
                bazos_id=bazos_id,
                url=url,
                title=title,
                snippet=snippet,
                price_czk=price_czk,
                city=city,
                zip_code=zip_code,
                thumbnail_url=thumbnail_url,
                published_label=published_label,
                is_top=block.select_one("span.ztop") is not None,
            )
        )

    return cards


def _detail_photos(soup: BeautifulSoup) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    carousel = soup.select_one("div.fliobal div.carousel")
    if carousel is None:
        return urls
    for img in carousel.select("img.carousel-cell-image"):
        src = img.get("data-flickity-lazyload") or img.get("src")
        if not src or "/img/" not in src:
            continue
        full = re.sub(r"/img/\d+t/", "/img/", src)
        if full not in seen:
            seen.add(full)
            urls.append(full)
    return urls


def _detail_location(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    for row in soup.select("table tr"):
        cells = row.find_all("td", recursive=False)
        if len(cells) < 2:
            continue
        label = cells[0].get_text(" ", strip=True).lower().rstrip(":")
        if label != "lokalita":
            continue
        zip_code: str | None = None
        city: str | None = None
        for cell in cells[1:]:
            for link in cell.find_all("a", href=True):
                text = _normalize_whitespace(link.get_text())
                href = link["href"]
                if "inzeraty" in href and text:
                    city = text
                elif re.fullmatch(r"\d{3}\s\d{2}", text):
                    zip_code = text
        return city, zip_code
    return None, None


_SECTION_SKIP = frozenset({"", "inzerat", "inzeraty", "img"})


def _detail_section(soup: BeautifulSoup) -> str | None:
    """Current brand section. Bazos marks it with id=zvyraznenikat."""
    link = soup.select_one("a#zvyraznenikat[href]")
    if link is None:
        return None
    href = (link.get("href") or "").strip()
    match = re.fullmatch(r"/([a-z0-9][a-z0-9-]*)/?", href, re.IGNORECASE)
    if not match:
        return None
    slug = match.group(1).lower()
    if slug in _SECTION_SKIP:
        return None
    return slug


def _page_indicates_removed(html: str) -> bool:
    lowered = html.lower()
    return any(marker in lowered for marker in _REMOVED_MARKERS)


def parse_detail_html(html: str, url: str) -> ListingDetail:
    bazos_id = _extract_bazos_id_from_url(url) or 0
    if _page_indicates_removed(html):
        return ListingDetail(
            bazos_id=bazos_id,
            url=url,
            title="",
            description="",
            price_czk=None,
            city=None,
            zip_code=None,
            photo_urls=[],
            removed=True,
        )

    soup = BeautifulSoup(html, "html.parser")
    title_el = soup.select_one("h1.nadpisdetail")
    if title_el is None:
        title_el = soup.select_one("div.inzeratydetnadpis h1, h1.nadpis")

    title = _normalize_whitespace(title_el.get_text(" ", strip=True)) if title_el else ""

    desc_el = soup.select_one("div.popisdetail")
    if desc_el is None:
        desc_el = soup.select_one("div.maincontent div.popisdetail")
    description = ""
    if desc_el:
        description = desc_el.get_text("\n", strip=True)

    price_czk: int | None = None
    for row in soup.select("table tr"):
        cells = row.find_all("td")
        if cells and cells[0].get_text(strip=True).lower().startswith("cena"):
            if len(cells) > 1:
                price_czk = parse_price_czk(cells[-1].get_text())
            break
    if price_czk is None:
        price_el = soup.select_one("div.inzeratycena span[translate='no']")
        if price_el is None:
            price_el = soup.select_one("div.inzeratycena")
        price_czk = parse_price_czk(price_el.get_text() if price_el else None)

    city, zip_code = _detail_location(soup)
    photo_urls = _detail_photos(soup)
    section_slug = _detail_section(soup)

    parse_failed = not title and not description
    removed = False

    return ListingDetail(
        bazos_id=bazos_id,
        url=url,
        title=title,
        description=description,
        price_czk=price_czk,
        city=city,
        zip_code=zip_code,
        photo_urls=photo_urls,
        removed=removed,
        section_slug=section_slug,
        parse_failed=parse_failed,
    )


_BLOCK_STATUSES = frozenset({403, 429, 503})


class BazosClient:
    def __init__(self, client: httpx.AsyncClient | None = None, pause_seconds: float = 1.0):
        self._owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(
                headers={"User-Agent": _BROWSER_UA},
                follow_redirects=True,
                timeout=httpx.Timeout(30.0),
            )
        self._client = client
        self.pause_seconds = pause_seconds
        self._last_request = 0.0

    async def _get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        """Любой запрос к сайту: с паузой между запросами и разбором статуса."""
        wait = self.pause_seconds - (time.monotonic() - self._last_request)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            response = await self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise BazosTemporaryError(str(exc)) from exc
        finally:
            self._last_request = time.monotonic()
        if response.status_code in _BLOCK_STATUSES:
            raise BazosBlocked(f"HTTP {response.status_code} for {url}")
        if response.status_code >= 500:
            raise BazosTemporaryError(f"HTTP {response.status_code} for {url}")
        return response

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> BazosClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()

    def _search_url(self, brand_slug: str, page_offset: int) -> str:
        slug = brand_slug.strip("/").lower()
        if not slug:
            if page_offset <= 0:
                return f"{BASE_URL}/"
            return f"{BASE_URL}/{page_offset}/"
        if page_offset <= 0:
            return f"{BASE_URL}/{slug}/"
        return f"{BASE_URL}/{slug}/{page_offset}/"

    def _search_params(
        self,
        query: str,
        price_from: int | None,
        price_to: int | None,
        page_offset: int,
    ) -> dict[str, str]:
        # Фильтры сайта: текст и цена (решение заказчика, см. docs/postanovka-bazos-klient.md).
        # Индекс и радиус бот не использует.
        params: dict[str, str] = {"kitx": "ano"}
        if query:
            params["hledat"] = query
        if price_from is not None:
            params["cenaod"] = str(price_from)
        if price_to is not None:
            params["cenado"] = str(price_to)
        if page_offset > 0:
            params["crp"] = str(page_offset)
        return params

    async def search(
        self,
        brand_slug: str,
        query: str = "",
        price_from: int | None = None,
        price_to: int | None = None,
        max_pages: int = 1,
        stop_ids: set[int] | None = None,
        known_ids: set[int] | None = None,
    ) -> tuple[list[ListingCard], bool]:
        results: list[ListingCard] = []
        seen_ids: set[int] = set()
        page_index = 0
        # max_pages <= 0 means every page of this result, until the list ends.
        page_limit = max_pages if max_pages > 0 else 300
        hit_anchor = False

        while page_index < page_limit:
            page_offset = page_index * PAGE_SIZE
            url = self._search_url(brand_slug, page_offset)
            params = self._search_params(query, price_from, price_to, page_offset)
            response = await self._get(url, params=params)
            if response.status_code == 404 and page_index > 0:
                # Bazoš отвечает 404 на смещение за концом результата: список кончился.
                break
            if response.status_code >= 400:
                raise BazosError(f"HTTP {response.status_code} for {url}")
            page_cards = self.parse_list_html(response.text)
            if not page_cards:
                break
            fresh = 0
            for card in page_cards:
                # Закреплённые (TOP) стоят выше свежих и не показывают границу «уже видели».
                if stop_ids and not card.is_top and card.bazos_id in stop_ids:
                    hit_anchor = True
                    break
                if card.bazos_id not in seen_ids:
                    seen_ids.add(card.bazos_id)
                    results.append(card)
                    fresh += 1
            # Страница, где все объявления для этого поиска уже известны, — конец обхода.
            all_known = bool(known_ids) and all(
                card.bazos_id in known_ids for card in page_cards
            )
            # Страница бывает короче 40 (39 и меньше), это не конец списка.
            if hit_anchor or fresh == 0 or all_known:
                break
            page_index += 1

        return results, hit_anchor

    async def fetch_detail(self, bazos_id: int, url: str | None = None) -> ListingDetail:
        if url is None:
            raise ValueError("url is required when the listing path slug is unknown")
        if not url.startswith("http"):
            url = _absolute_url(url) or url

        response = await self._get(url)
        # Снятое объявление Bazoš перенаправляет (301) на список раздела, а не на страницу.
        redirected_away = bool(response.history) and not re.search(
            r"/inzerat/\d+", response.url.path
        )
        if response.status_code in (404, 410) or redirected_away:
            return ListingDetail(
                bazos_id=bazos_id,
                url=url,
                title="",
                description="",
                price_czk=None,
                city=None,
                zip_code=None,
                photo_urls=[],
                removed=True,
            )

        if response.status_code >= 400:
            raise BazosError(f"HTTP {response.status_code} for {url}")
        detail = self.parse_detail_html(response.text, url)
        if detail.parse_failed:
            raise BazosTemporaryError(f"no listing markup in {url}")
        if detail.bazos_id == 0:
            detail = ListingDetail(
                bazos_id=bazos_id,
                url=url,
                title=detail.title,
                description=detail.description,
                price_czk=detail.price_czk,
                city=detail.city,
                zip_code=detail.zip_code,
                photo_urls=detail.photo_urls,
                removed=detail.removed,
            )
        return detail

    def parse_list_html(self, html: str) -> list[ListingCard]:
        return parse_list_html(html)

    def parse_detail_html(self, html: str, url: str) -> ListingDetail:
        return parse_detail_html(html, url)