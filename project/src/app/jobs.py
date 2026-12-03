from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone

import httpx
from aiogram import Bot
from aiogram.types import Message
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

ANCHOR_COUNT = 3
# Повторный проход, если прошлые ориентиры уже сняты с сайта.
FOLLOWUP_PAGE_CAP = 15


def parse_anchor_ids(raw: str | None) -> list[int]:
    if not raw:
        return []
    ids: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    return ids[:ANCHOR_COUNT]


def merge_anchors(new_ids: list[int], old_ids: list[int]) -> list[int]:
    merged: list[int] = []
    for bazos_id in list(new_ids) + list(old_ids):
        if bazos_id in merged:
            continue
        merged.append(bazos_id)
        if len(merged) == ANCHOR_COUNT:
            break
    return merged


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
    if search.volume_from is not None or search.volume_to is not None:
        if listing.volume_cc is None:
            return False
        if search.volume_from is not None and listing.volume_cc < search.volume_from:
            return False
        if search.volume_to is not None and listing.volume_cc > search.volume_to:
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


_NEW_CARD = "Новое объявление по вашему поиску"
_UPDATE_DELETED = (
    "Обновление уже присланного объявления. Предыдущая карточка удалена."
)
_UPDATE_KEPT = (
    "Обновление уже присланного объявления. Предыдущую карточку убрать не удалось."
)


def _listing_changed(existing: Listing, detail) -> bool:
    return (
        detail.price_czk != existing.price_czk
        or (detail.title or "") != (existing.title or "")
        or (detail.description or "") != (existing.description or "")
    )


async def _drop_previous_card(bot: Bot, chat_id: int, message_id: int | None) -> bool:
    if message_id is None:
        return False
    try:
        await bot.delete_message(chat_id, message_id)
        return True
    except Exception:
        logger.exception("delete message %s in chat %s", message_id, chat_id)
        return False


async def _notify_card(
    bot: Bot,
    chat_id: int,
    listing: Listing,
    search_id: int,
    *,
    previous_message_id: int | None,
    is_update: bool,
) -> Message | None:
    if not is_update:
        extra = _NEW_CARD
    elif await _drop_previous_card(bot, chat_id, previous_message_id):
        extra = _UPDATE_DELETED
    else:
        extra = _UPDATE_KEPT
    return await send_listing_notification(
        bot, chat_id, listing, search_id, extra=extra
    )


async def scan_searches_once(bot: Bot, bazos: BazosClient, http: httpx.AsyncClient) -> None:
    async with async_session_factory() as session:
        result = await session.execute(select(Search).where(Search.active.is_(True)))
        searches = list(result.scalars().all())

    for search in searches:
        if not (
            (search.brand_slug or "").strip()
            or (search.query or "").strip()
            or search.price_from is not None
            or search.price_to is not None
        ):
            logger.info("search #%s has no Bazos filter, skip", search.id)
            continue
        old_anchors = parse_anchor_ids(search.anchor_ids)
        page_limit = settings.max_pages if not old_anchors else FOLLOWUP_PAGE_CAP
        logger.info(
            "search #%s started query=%r anchors=%s",
            search.id,
            search.query or "",
            old_anchors or "none",
        )
        try:
            cards, hit_anchor = await bazos.search(
                search.brand_slug,
                query=search.query or "",
                price_from=search.price_from,
                price_to=search.price_to,
                zip_code=search.zip_code,
                radius_km=search.radius_km,
                max_pages=page_limit,
                stop_ids=set(old_anchors) or None,
            )
        except Exception:
            logger.exception("search failed for search #%s", search.id)
            continue

        async with async_session_factory() as session:
            user = await session.get(User, search.user_id)
            if user is None:
                continue

            for card in cards:
                still_active = await session.scalar(
                    select(Search.active).where(Search.id == search.id)
                )
                if not still_active:
                    logger.info("search #%s turned off, pass stopped", search.id)
                    break
                hit_result = await session.execute(
                    select(SearchHit).where(
                        SearchHit.search_id == search.id,
                        SearchHit.bazos_id == card.bazos_id,
                    )
                )
                hit = hit_result.scalar_one_or_none()
                if hit is not None and hit.hidden:
                    continue

                is_update = hit is not None and hit.notified
                if is_update:
                    existing = await session.get(Listing, card.bazos_id)
                    if existing is None:
                        continue
                    price_differs = (
                        card.price_czk is not None and card.price_czk != existing.price_czk
                    )
                    title_differs = bool(card.title) and card.title != existing.title
                    snippet = (card.snippet or "").strip()
                    text_differs = bool(snippet) and snippet not in (
                        f"{existing.title}\n{existing.description}"
                    )
                    volume_missing = (
                        existing.usd_net is None and "volume" in (existing.price_note or "")
                    )
                    if (
                        not price_differs
                        and not title_differs
                        and not text_differs
                        and not volume_missing
                    ):
                        continue
                    try:
                        detail = await bazos.fetch_detail(card.bazos_id, card.url)
                    except Exception:
                        logger.exception("fetch_detail %s", card.bazos_id)
                        continue
                    changed = _listing_changed(existing, detail)
                    listing = await process_listing_from_detail(session, http, detail)
                    if not changed:
                        await session.commit()
                        continue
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
                    sent = await _notify_card(
                        bot,
                        user.telegram_id,
                        listing,
                        search.id,
                        previous_message_id=hit.telegram_message_id,
                        is_update=is_update,
                    )
                except Exception:
                    logger.exception("notify user %s", user.telegram_id)
                    sent = None
                else:
                    hit.notified = True
                    if sent is not None:
                        hit.telegram_message_id = sent.message_id
                    await record_notification(
                        session,
                        user.id,
                        listing.bazos_id,
                        NotificationKind.new.value,
                        listing.price_czk,
                    )

                await session.commit()

            fresh_ids = [card.bazos_id for card in cards]
            if old_anchors and not hit_anchor and fresh_ids:
                next_anchors = fresh_ids[:ANCHOR_COUNT]
            else:
                next_anchors = merge_anchors(fresh_ids, old_anchors)
            row = await session.get(Search, search.id)
            if row is not None and next_anchors:
                row.anchor_ids = ",".join(str(item) for item in next_anchors)
                await session.commit()
            logger.info(
                "search #%s finished cards=%s hit_anchor=%s anchors=%s",
                search.id,
                len(cards),
                hit_anchor,
                next_anchors,
            )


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
                        previous_id = watch.telegram_message_id
                        hit_rows = await session.execute(
                            select(SearchHit)
                            .join(Search, SearchHit.search_id == Search.id)
                            .where(
                                Search.user_id == watch.user_id,
                                SearchHit.bazos_id == watch.bazos_id,
                            )
                        )
                        related_hits = list(hit_rows.scalars().all())
                        if previous_id is None:
                            for related in related_hits:
                                if related.telegram_message_id is not None:
                                    previous_id = related.telegram_message_id
                                    break
                        price_line = f"Снижение цены: {old_price} → {new_price} Kč"
                        if previous_id is None:
                            extra = price_line
                        elif await _drop_previous_card(
                            bot, user.telegram_id, previous_id  # type: ignore[arg-type]
                        ):
                            extra = f"{_UPDATE_DELETED}\n{price_line}"
                        else:
                            extra = f"{_UPDATE_KEPT}\n{price_line}"
                        try:
                            sent = await send_listing_notification(
                                bot,
                                user.telegram_id,  # type: ignore[union-attr]
                                listing,
                                0,
                                extra=extra,
                            )
                        except Exception:
                            logger.exception("drop notify %s", watch.bazos_id)
                        else:
                            if sent is not None:
                                watch.telegram_message_id = sent.message_id
                                for related in related_hits:
                                    related.telegram_message_id = sent.message_id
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