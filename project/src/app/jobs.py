from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone

import httpx
from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import send_listing_notification
from app.config import settings
from app.db import async_session_factory
from app.models import Listing, Notification, NotificationKind, Search, SearchHit, User, Watch
from bazos.client import BazosClient
from extract.parse import extract_fields, translate_cs_ru
from pricing.autogood import quote_usd

logger = logging.getLogger(__name__)


def _excluded_brand_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip().lower() for part in raw.split(",") if part.strip()]


def _brand_in_text(brand: str, text: str) -> bool:
    token = re.escape(brand).replace(r"\-", r"[-\s]")
    return re.search(rf"(?i)(?<![a-z0-9]){token}(?![a-z0-9])", text) is not None


def listing_excluded_by_brand(listing: Listing, search: Search) -> bool:
    excluded = _excluded_brand_list(search.exclude_brands)
    if not excluded:
        return False
    section = (listing.section_slug or "").strip().lower()
    slug = ""
    match = re.search(r"/inzerat/\d+/([^/?#]+)", listing.url or "")
    if match:
        slug = match.group(1).lower().removesuffix(".php")
    title = listing.title or ""
    for brand in excluded:
        if section == brand:
            return True
        if slug == brand or slug.startswith(brand + "-"):
            return True
        if _brand_in_text(brand, title):
            return True
    return False


def listing_matches_search(listing: Listing, search: Search) -> bool:
    if listing.removed:
        return False
    if listing_excluded_by_brand(listing, search):
        return False
    year = listing.year
    if search.year_from is not None and (year is None or year < search.year_from):
        return False
    if search.year_to is not None and (year is None or year > search.year_to):
        return False
    if search.mileage_to is not None and listing.mileage_km is not None:
        if listing.mileage_km > search.mileage_to:
            return False
    if search.fuel and search.fuel != "any":
        if listing.fuel is not None and listing.fuel != search.fuel:
            return False
    if search.gearbox and listing.gearbox is not None:
        if listing.gearbox != search.gearbox:
            return False
    if search.exclude_accident and listing.accident is True:
        return False
    if search.max_usd is not None:
        if listing.usd_net is None:
            return False
        if listing.usd_net > search.max_usd:
            return False
    return True


def should_notify_for_max_usd(search: Search, listing: Listing) -> bool:
    if search.max_usd is not None and listing.usd_net is None:
        return False
    return True


async def process_listing_from_detail(
    session: AsyncSession,
    client: httpx.AsyncClient,
    detail,
) -> Listing:
    extracted = extract_fields(detail.title, detail.description)
    translation = (
        translate_cs_ru(detail.description, api_key=settings.openai_api_key)
        if detail.description
        else None
    )
    quote = None
    if detail.price_czk is not None:
        quote = await quote_usd(
            detail.price_czk,
            extracted.year,
            extracted.volume_cc,
            extracted.fuel,
            client=client,
        )

    now = datetime.now(timezone.utc)
    photo_url = detail.photo_urls[0] if detail.photo_urls else None
    listing = await session.get(Listing, detail.bazos_id)
    if listing is None:
        listing = Listing(
            bazos_id=detail.bazos_id,
            url=detail.url,
            title=detail.title,
            description=detail.description,
            first_seen=now,
        )
        session.add(listing)

    listing.url = detail.url
    listing.title = detail.title or listing.title
    if detail.section_slug:
        listing.section_slug = detail.section_slug
    listing.description = detail.description
    listing.translation = translation
    listing.price_czk = detail.price_czk
    listing.city = detail.city
    listing.zip_code = detail.zip_code
    listing.year = extracted.year
    listing.mileage_km = extracted.mileage_km
    listing.fuel = extracted.fuel
    listing.gearbox = extracted.gearbox
    listing.volume_cc = extracted.volume_cc
    listing.accident = extracted.accident
    listing.photo_url = photo_url
    listing.removed = detail.removed
    listing.usd_net = quote.usd_net if quote else None
    listing.price_note = quote.note if quote else None
    listing.calculated_at = now if quote and quote.usd_net is not None else listing.calculated_at
    listing.updated_at = now
    await session.flush()
    return listing


async def record_notification(
    session: AsyncSession,
    user_id: int,
    bazos_id: int,
    kind: str,
    price_czk: int | None,
) -> bool:
    stmt = (
        pg_insert(Notification)
        .values(
            user_id=user_id,
            bazos_id=bazos_id,
            kind=kind,
            price_czk=price_czk,
        )
        .on_conflict_do_nothing(constraint="uq_notification_dedupe")
        .returning(Notification.id)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none() is not None


async def scan_searches_once(bot: Bot, bazos: BazosClient, http: httpx.AsyncClient) -> None:
    async with async_session_factory() as session:
        result = await session.execute(select(Search).where(Search.active.is_(True)))
        searches = list(result.scalars().all())

    for search in searches:
        try:
            cards = await bazos.search(
                search.brand_slug,
                query=search.query or "",
                price_from=search.price_from,
                price_to=search.price_to,
                zip_code=search.zip_code,
                radius_km=search.radius_km,
                max_pages=settings.max_pages,
            )
        except Exception:
            logger.exception("search failed for search #%s", search.id)
            continue

        async with async_session_factory() as session:
            user = await session.get(User, search.user_id)
            if user is None:
                continue

            for card in cards:
                hit_result = await session.execute(
                    select(SearchHit).where(
                        SearchHit.search_id == search.id,
                        SearchHit.bazos_id == card.bazos_id,
                    )
                )
                hit = hit_result.scalar_one_or_none()
                retry_volume = False
                if hit is not None and (hit.notified or hit.hidden):
                    existing = await session.get(Listing, card.bazos_id)
                    retry_volume = (
                        hit.notified
                        and not hit.hidden
                        and existing is not None
                        and existing.usd_net is None
                        and "volume" in (existing.price_note or "")
                    )
                    if not retry_volume:
                        continue
                if hit is not None and not retry_volume:
                    listing = await session.get(Listing, card.bazos_id)
                    if listing is None:
                        try:
                            detail = await bazos.fetch_detail(card.bazos_id, card.url)
                        except Exception:
                            logger.exception("fetch_detail %s", card.bazos_id)
                            continue
                        listing = await process_listing_from_detail(session, http, detail)
                else:
                    try:
                        detail = await bazos.fetch_detail(card.bazos_id, card.url)
                    except Exception:
                        logger.exception("fetch_detail %s", card.bazos_id)
                        continue
                    listing = await process_listing_from_detail(session, http, detail)
                    if hit is None:
                        hit = SearchHit(search_id=search.id, bazos_id=listing.bazos_id)
                        session.add(hit)
                        await session.flush()

                if not listing_matches_search(listing, search):
                    await session.commit()
                    continue
                if not should_notify_for_max_usd(search, listing):
                    await session.commit()
                    continue

                try:
                    await send_listing_notification(
                        bot,
                        user.telegram_id,
                        listing,
                        search.id,
                        extra="Новое объявление по вашему поиску",
                    )
                except Exception:
                    logger.exception("notify user %s", user.telegram_id)
                else:
                    hit.notified = True
                    await record_notification(
                        session,
                        user.id,
                        listing.bazos_id,
                        NotificationKind.new.value,
                        listing.price_czk,
                    )

                await session.commit()


async def scan_watches_once(bot: Bot, bazos: BazosClient, http: httpx.AsyncClient) -> None:
    async with async_session_factory() as session:
        result = await session.execute(select(Watch).where(Watch.active.is_(True)))
        watches = list(result.scalars().all())

    for watch in watches:
        watch_id = watch.id
        async with async_session_factory() as session:
            listing = await session.get(Listing, watch.bazos_id)
            if listing is None:
                continue
            url = listing.url

        try:
            detail = await bazos.fetch_detail(watch.bazos_id, url)
        except Exception:
            logger.exception("watch fetch %s", watch.bazos_id)
            continue

        async with async_session_factory() as session:
            watch = await session.get(Watch, watch_id)
            if watch is None or not watch.active:
                continue
            user = await session.get(User, watch.user_id)
            if user is None:
                continue
            listing = await process_listing_from_detail(session, http, detail)

            if detail.removed:
                if await record_notification(
                    session,
                    watch.user_id,
                    watch.bazos_id,
                    NotificationKind.removed.value,
                    listing.price_czk,
                ):
                    try:
                        await bot.send_message(
                            user.telegram_id,  # type: ignore[union-attr]
                            f"Объявление снято с Bazos:\n{listing.title}\n{listing.url}",
                        )
                    except Exception:
                        logger.exception("removed notify %s", watch.bazos_id)
                watch.active = False
                listing.removed = True
                await session.commit()
                continue

            old_price = watch.last_price_czk
            new_price = listing.price_czk
            if new_price is None:
                await session.commit()
                continue

            if old_price is not None and new_price < old_price:
                drop = old_price - new_price
                pct = (drop / old_price) * 100.0
                if (
                    drop >= settings.price_drop_min_czk
                    and pct >= settings.price_drop_min_percent
                ):
                    if await record_notification(
                        session,
                        watch.user_id,
                        watch.bazos_id,
                        NotificationKind.drop.value,
                        new_price,
                    ):
                        extra = (
                            f"Снижение цены: {old_price} → {new_price} Kč"
                        )
                        try:
                            await send_listing_notification(
                                bot,
                                user.telegram_id,  # type: ignore[union-attr]
                                listing,
                                search_id=0,
                                extra=extra,
                            )
                        except Exception:
                            logger.exception("drop notify %s", watch.bazos_id)
                    watch.last_price_czk = new_price
                elif new_price != old_price:
                    watch.last_price_czk = new_price
            elif old_price is None:
                watch.last_price_czk = new_price

            await session.commit()


async def scan_searches_loop(bot: Bot) -> None:
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as http:
        bazos = BazosClient(client=http)
        try:
            while True:
                try:
                    await scan_searches_once(bot, bazos, http)
                except Exception:
                    logger.exception("scan_searches_loop")
                await asyncio.sleep(settings.search_interval_sec)
        finally:
            await bazos.aclose()


async def scan_watches_loop(bot: Bot) -> None:
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as http:
        bazos = BazosClient(client=http)
        try:
            while True:
                try:
                    await scan_watches_once(bot, bazos, http)
                except Exception:
                    logger.exception("scan_watches_loop")
                await asyncio.sleep(settings.watch_interval_sec)
        finally:
            await bazos.aclose()