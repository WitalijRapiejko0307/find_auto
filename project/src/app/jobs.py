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
from bazos.client import (
    BROWSER_UA,
    BazosBlocked,
    BazosClient,
    BazosTemporaryError,
)
from extract.parse import extract_fields, translate_cs_ru
from pricing.customs import quote_usd

logger = logging.getLogger(__name__)

# Сколько проходов подряд сайт должен отвечать блокировкой, прежде чем писать администратору.
BLOCK_ALERT_AFTER = 3
RATE_UNAVAILABLE = "exchange rate unavailable"
_block_streak = 0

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


async def process_listing_from_detail(
    session: AsyncSession,
    client: httpx.AsyncClient,
    detail,
) -> Listing:
    """Сохраняет разобранное объявление. Перевод здесь не делается: его вызывают
    отдельно (`ensure_translation`), только когда объявление действительно уйдёт."""
    now = datetime.now(timezone.utc)
    listing = await session.get(Listing, detail.bazos_id)

    if detail.removed:
        # Снятое объявление не затирает сохранённый текст и разбор.
        if listing is None:
            listing = Listing(
                bazos_id=detail.bazos_id,
                url=detail.url,
                title=detail.title or "",
                description="",
                first_seen=now,
            )
            session.add(listing)
        listing.removed = True
        listing.updated_at = now
        await session.flush()
        return listing

    extracted = extract_fields(detail.title, detail.description)
    quote = await quote_usd(
        detail.price_czk,
        extracted.year,
        extracted.volume_cc,
        extracted.fuel,
        client=client,
    )

    photo_url = detail.photo_urls[0] if detail.photo_urls else None
    if listing is None:
        listing = Listing(
            bazos_id=detail.bazos_id,
            url=detail.url,
            title=detail.title,
            description=detail.description,
            first_seen=now,
        )
        session.add(listing)

    text_changed = (detail.description or "") != (listing.description or "")
    listing.url = detail.url
    listing.title = detail.title or listing.title
    if detail.section_slug:
        listing.section_slug = detail.section_slug
    listing.description = detail.description
    if text_changed:
        # Старый перевод относится к прежнему тексту.
        listing.translation = None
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
    listing.removed = False
    listing.usd_net = quote.usd_net
    listing.price_note = quote.note
    if quote.usd_net is not None:
        listing.calculated_at = now
    listing.updated_at = now
    await session.flush()
    return listing


async def ensure_translation(listing: Listing) -> None:
    """Переводит описание один раз на версию текста. Вызов не блокирует event loop."""
    if listing.translation or not listing.description:
        return
    try:
        listing.translation = await asyncio.to_thread(
            translate_cs_ru, listing.description, settings.openai_api_key
        )
    except Exception:
        logger.exception("translate %s", listing.bazos_id)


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


async def _alert_admin(bot: Bot, text: str) -> None:
    logger.warning("admin alert: %s", text)
    if settings.admin_telegram_id is None:
        return
    try:
        await bot.send_message(settings.admin_telegram_id, text)
    except Exception:
        logger.exception("admin alert failed")


async def scan_searches_once(bot: Bot, bazos: BazosClient, http: httpx.AsyncClient) -> bool:
    """Один проход по всем поискам. Возвращает False, если сайт заблокировал запросы."""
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
        first_pass = not old_anchors
        page_limit = settings.first_pass_pages if first_pass else FOLLOWUP_PAGE_CAP
        logger.info(
            "search #%s started query=%r anchors=%s",
            search.id,
            search.query or "",
            old_anchors or "none",
        )
        async with async_session_factory() as session:
            known_rows = await session.execute(
                select(SearchHit.bazos_id).where(SearchHit.search_id == search.id)
            )
            known_ids = set(known_rows.scalars().all())
        try:
            cards, hit_anchor = await bazos.search(
                search.brand_slug,
                query=search.query or "",
                price_from=search.price_from,
                price_to=search.price_to,
                max_pages=page_limit,
                stop_ids=set(old_anchors) or None,
                known_ids=known_ids or None,
            )
        except BazosBlocked:
            logger.warning("Bazos blocked the request for search #%s", search.id)
            return False
        except Exception:
            logger.exception("search failed for search #%s", search.id)
            continue

        sent_count = 0
        async with async_session_factory() as session:
            user = await session.get(User, search.user_id)
            if user is None:
                continue

            for index, card in enumerate(cards):
                if first_pass and sent_count >= settings.first_send_limit:
                    logger.info(
                        "search #%s first pass limit %s reached",
                        search.id,
                        settings.first_send_limit,
                    )
                    break
                if index % 10 == 0:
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
                if card.is_top and hit is not None and not hit.notified:
                    # Закреплённое объявление, которое мы уже разбирали и не присылали.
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
                    # Сниппет в списке обрезан, поэтому текст сравнивать с ним нельзя:
                    # об изменении текста узнаём по загруженной карточке.
                    usd_retry = existing.usd_net is None and any(
                        key in (existing.price_note or "")
                        for key in ("volume", "exchange rate")
                    )
                    if not price_differs and not title_differs and not usd_retry:
                        continue
                    try:
                        detail = await bazos.fetch_detail(card.bazos_id, card.url)
                    except BazosBlocked:
                        await session.commit()
                        return False
                    except Exception:
                        logger.exception("fetch_detail %s", card.bazos_id)
                        continue
                    changed = _listing_changed(existing, detail)
                    try:
                        listing = await process_listing_from_detail(session, http, detail)
                    except Exception:
                        logger.exception("process listing %s", card.bazos_id)
                        await session.rollback()
                        continue
                    if not changed:
                        await session.commit()
                        continue
                else:
                    try:
                        detail = await bazos.fetch_detail(card.bazos_id, card.url)
                    except BazosBlocked:
                        await session.commit()
                        return False
                    except Exception:
                        logger.exception("fetch_detail %s", card.bazos_id)
                        continue
                    try:
                        listing = await process_listing_from_detail(session, http, detail)
                    except Exception:
                        logger.exception("process listing %s", card.bazos_id)
                        await session.rollback()
                        continue
                    if (
                        hit is None
                        and search.max_usd is not None
                        and listing.usd_net is None
                        and RATE_UNAVAILABLE in (listing.price_note or "")
                    ):
                        # Временный сбой курсов: объявление не теряем, разберём в
                        # следующем проходе.
                        await session.commit()
                        continue
                    if hit is None:
                        hit = SearchHit(search_id=search.id, bazos_id=listing.bazos_id)
                        session.add(hit)
                        await session.flush()

                if not listing_matches_search(listing, search):
                    await session.commit()
                    continue

                await ensure_translation(listing)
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
                    sent_count += 1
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

            # Якоря берём только из обычных объявлений: закреплённые (TOP) не двигаются.
            fresh_ids = [card.bazos_id for card in cards if not card.is_top]
            if old_anchors and not hit_anchor and fresh_ids:
                next_anchors = fresh_ids[:ANCHOR_COUNT]
            else:
                next_anchors = merge_anchors(fresh_ids, old_anchors)
            row = await session.get(Search, search.id)
            if row is not None and next_anchors:
                row.anchor_ids = ",".join(str(item) for item in next_anchors)
                await session.commit()
            logger.info(
                "search #%s finished cards=%s sent=%s hit_anchor=%s anchors=%s",
                search.id,
                len(cards),
                sent_count,
                hit_anchor,
                next_anchors,
            )
    return True


async def scan_watches_once(bot: Bot, bazos: BazosClient, http: httpx.AsyncClient) -> bool:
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
        except BazosBlocked:
            logger.warning("Bazos blocked the watch check")
            return False
        except BazosTemporaryError:
            logger.warning("watch fetch %s: temporary failure", watch.bazos_id)
            continue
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
                        await ensure_translation(listing)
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
    return True


def _http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=30.0,
        follow_redirects=True,
        headers={"User-Agent": BROWSER_UA},
    )


async def _guarded_pass(bot: Bot, name: str, run) -> bool:
    """Один проход с учётом блокировки: серия блокировок подряд уходит администратору."""
    global _block_streak
    try:
        ok = await run()
    except Exception:
        logger.exception(name)
        return True
    if ok:
        _block_streak = 0
        return True
    _block_streak += 1
    if _block_streak == BLOCK_ALERT_AFTER:
        await _alert_admin(
            bot,
            "Bazoš отвечает 403/429/503 уже %s прохода подряд. Похоже на блокировку, "
            "обход замедлен." % BLOCK_ALERT_AFTER,
        )
    return False


def _backoff_sleep(base: int) -> int:
    return base * min(1 + _block_streak, 4)


async def scan_searches_loop(bot: Bot) -> None:
    async with _http_client() as http:
        bazos = BazosClient(client=http)
        try:
            while True:
                await _guarded_pass(
                    bot, "scan_searches_loop", lambda: scan_searches_once(bot, bazos, http)
                )
                await asyncio.sleep(_backoff_sleep(settings.search_interval_sec))
        finally:
            await bazos.aclose()


async def scan_watches_loop(bot: Bot) -> None:
    async with _http_client() as http:
        bazos = BazosClient(client=http)
        try:
            while True:
                await _guarded_pass(
                    bot, "scan_watches_loop", lambda: scan_watches_once(bot, bazos, http)
                )
                await asyncio.sleep(_backoff_sleep(settings.watch_interval_sec))
        finally:
            await bazos.aclose()


AUTOGOOD_CHECK_INTERVAL_SEC = 7 * 24 * 3600


async def autogood_check_loop(bot: Bot) -> None:
    """Раз в неделю сверяет свой расчёт с AutoGood и пишет администратору о расхождениях."""
    from pricing.autocheck import compare_with_autogood

    await asyncio.sleep(600)
    async with _http_client() as http:
        while True:
            try:
                problems = await compare_with_autogood(http)
                if problems:
                    await _alert_admin(
                        bot,
                        "Свой расчёт цены расходится с AutoGood:\n" + "\n".join(problems),
                    )
                else:
                    logger.info("autogood check: расчёт сходится")
            except Exception:
                logger.exception("autogood_check_loop")
            await asyncio.sleep(AUTOGOOD_CHECK_INTERVAL_SEC)
