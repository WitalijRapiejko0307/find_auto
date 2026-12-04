"""Сквозная проверка: скачивает те же страницы Bazoš, что и первый проход бота,
разбирает карточки полями бота и пишет JSON с решением по каждому поиску.

Запуск: python3 scripts/compare_bazos.py OUT.json
"""
import asyncio, json, sys
sys.path.insert(0, "src")
from bazos import BazosClient
from extract.parse import extract_fields
from app.models import Listing, Search
from app.jobs import listing_matches_search

SEARCHES = {
    "A": dict(brand_slug="peugeot", query=None, price_from=20000, price_to=150000, year_from=2012, year_to=2019,
              volume_from=1500, volume_to=1700, fuel="diesel"),
    "B": dict(brand_slug="volvo", query=None, price_from=20000, price_to=150000, year_from=2012, year_to=2019,
              volume_from=1500, volume_to=1700, fuel="diesel"),
    "C": dict(brand_slug="skoda", query="octavia", price_from=None, price_to=200000, year_from=2013, year_to=2019,
              volume_from=1200, volume_to=1600, fuel="petrol"),
    "D": dict(brand_slug="", exclude_brands="skoda,fiat,citroen", query=None, price_from=80000, price_to=120000,
              year_from=2014, year_to=2019, volume_from=1500, volume_to=2000, fuel="diesel"),
}


async def main(out):
    result = {}
    async with BazosClient(pause_seconds=1.2) as c:
        for name, p in SEARCHES.items():
            s = Search(exclude_brands=p.get("exclude_brands"), exclude_accident=False, active=True, **{
                k: v for k, v in p.items() if k != "exclude_brands"})
            cards, _ = await c.search(p["brand_slug"], p["query"] or "", p["price_from"], p["price_to"], max_pages=10)
            rows = []
            for card in cards:
                try:
                    d = await c.fetch_detail(card.bazos_id, card.url)
                except Exception as exc:
                    rows.append(dict(id=card.bazos_id, skipped=True, error=str(exc)[:80])); continue
                if d.removed or d.parse_failed:
                    rows.append(dict(id=card.bazos_id, skipped=True)); continue
                e = extract_fields(d.title, d.description)
                L = Listing(bazos_id=d.bazos_id, url=d.url, title=d.title, section_slug=d.section_slug,
                            description=d.description, year=e.year, mileage_km=e.mileage_km, fuel=e.fuel,
                            gearbox=e.gearbox, volume_cc=e.volume_cc, accident=e.accident, removed=False, usd_net=None)
                rows.append(dict(id=d.bazos_id, title=d.title[:80], url=d.url, price=d.price_czk, year=e.year,
                                 vol=e.volume_cc, fuel=e.fuel, match=listing_matches_search(L, s),
                                 text=(d.title + " | " + d.description)[:600]))
            result[name] = rows
            json.dump(result, open(out, "w"), ensure_ascii=False)
            print(name, "cards", len(cards), "match", sum(r.get("match", False) for r in rows), flush=True)

asyncio.run(main(sys.argv[1]))
