from __future__ import annotations

import logging
import re
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import async_session_factory
from app.models import Listing, Search, User, Watch
from extract.parse import parse_volume_input

logger = logging.getLogger(__name__)

router = Router(name="bot")


async def _owner_only(handler, event, data):
    """Если задан ADMIN_TELEGRAM_ID, ботом пользуется только этот пользователь."""
    owner = settings.admin_telegram_id
    user = data.get("event_from_user")
    if owner is not None and (user is None or user.id != owner):
        logger.info("Ignored update from non-owner user %s", getattr(user, "id", None))
        return None
    return await handler(event, data)


router.message.outer_middleware(_owner_only)
router.callback_query.outer_middleware(_owner_only)


class FindForm(StatesGroup):
    brand = State()
    exclude_brands = State()
    query = State()
    year_from = State()
    year_to = State()
    mileage_to = State()
    volume_from = State()
    volume_to = State()
    fuel = State()
    price_from = State()
    price_to = State()


class OffForm(StatesGroup):
    search_id = State()


class UnwatchForm(StatesGroup):
    bazos_id = State()


def _optional_int(text: str) -> int | None:
    raw = text.strip()
    if raw == "-":
        return None
    return int(raw)


def _shown(value: object | None) -> str:
    if value is None or value == "":
        return "не задано"
    return str(value)


def _shown_cc(value: object | None) -> str:
    if value is None:
        return "не задано"
    return f"{value} см³"


def _shown_kc(value: object | None) -> str:
    if value is None:
        return "не задано"
    return f"{value} Kč"


def _format_search_summary(search_id: int, data: dict, price_to: int | None) -> str:
    brand = data.get("brand_slug") or ""
    lines = [
        "Поиск сохранён.",
        f"Марка: {brand or 'все марки'}",
    ]
    if data.get("asked_exclude"):
        lines.append(f"Исключённые марки: {_shown(data.get('exclude_brands'))}")
    fuel = data.get("fuel")
    if not fuel or fuel == "any":
        fuel_label = "не задано"
    else:
        fuel_label = str(fuel)
    lines.extend(
        [
            f"Текст поиска: {_shown(data.get('query'))}",
            f"Год от: {_shown(data.get('year_from'))}",
            f"Год до: {_shown(data.get('year_to'))}",
            f"Пробег до: {_shown(data.get('mileage_to'))}",
            f"Объём от: {_shown_cc(data.get('volume_from'))}",
            f"Объём до: {_shown_cc(data.get('volume_to'))}",
            f"Топливо: {fuel_label}",
            f"Цена от: {_shown_kc(data.get('price_from'))}",
            f"Цена до: {_shown_kc(price_to)}",
            f"id={search_id}",
        ]
    )
    return "\n".join(lines)


def _optional_str(text: str) -> str | None:
    raw = text.strip()
    if raw == "-":
        return None
    return raw


async def get_or_create_user(session: AsyncSession, telegram_id: int) -> User:
    result = await session.execute(select(User).where(User.telegram_id == telegram_id))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(telegram_id=telegram_id)
        session.add(user)
        await session.flush()
    return user


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Бот ищет объявления на Bazos.cz по вашим фильтрам и следит за ценой.\n\n"
        "Команды:\n"
        "/find — новый поиск\n"
        "/searches — активные поиски\n"
        "/off — выключить поиск\n"
        "/watches — объявления в отслеживании\n"
        "/unwatch — снять с отслеживания"
    )


@router.message(Command("find"))
async def cmd_find(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(FindForm.brand)
    await message.answer(
        "Марка латиницей, например skoda. Чтобы искать по всем маркам, отправьте -"
    )


@router.message(FindForm.brand)
async def find_brand(message: Message, state: FSMContext) -> None:
    brand = _optional_str(message.text or "")
    if brand:
        await state.update_data(brand_slug=brand.lower(), exclude_brands=None)
        await state.set_state(FindForm.query)
        await message.answer("Текст поиска (необязательно). Пропуск: -")
        return
    await state.update_data(brand_slug="", asked_exclude=True)
    await state.set_state(FindForm.exclude_brands)
    await message.answer(
        "Какие марки исключить? Несколько через запятую. Пропуск: -"
    )


@router.message(FindForm.exclude_brands)
async def find_exclude_brands(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if raw == "-" or not raw:
        exclude = None
    else:
        parts = [part.strip().lower() for part in raw.split(",") if part.strip()]
        exclude = ",".join(parts) or None
    await state.update_data(exclude_brands=exclude)
    await state.set_state(FindForm.query)
    await message.answer("Текст поиска (необязательно). Пропуск: -")


@router.message(FindForm.query)
async def find_query(message: Message, state: FSMContext) -> None:
    await state.update_data(query=_optional_str(message.text or ""))
    data = await state.get_data()
    if data.get("reask_narrow"):
        await state.set_state(FindForm.price_from)
        await message.answer("Цена от, Kč (необязательно). Пропуск: -")
        return
    await state.set_state(FindForm.year_from)
    await message.answer("Год от (необязательно). Пропуск: -")


@router.message(FindForm.year_from)
async def find_year_from(message: Message, state: FSMContext) -> None:
    try:
        await state.update_data(year_from=_optional_int(message.text or ""))
    except ValueError:
        await message.answer("Число или -")
        return
    await state.set_state(FindForm.year_to)
    await message.answer("Год до (необязательно). Пропуск: -")


@router.message(FindForm.year_to)
async def find_year_to(message: Message, state: FSMContext) -> None:
    try:
        await state.update_data(year_to=_optional_int(message.text or ""))
    except ValueError:
        await message.answer("Число или -")
        return
    await state.set_state(FindForm.mileage_to)
    await message.answer("Пробег до, км (необязательно). Пропуск: -")


@router.message(FindForm.mileage_to)
async def find_mileage(message: Message, state: FSMContext) -> None:
    try:
        await state.update_data(mileage_to=_optional_int(message.text or ""))
    except ValueError:
        await message.answer("Число или -")
        return
    await state.set_state(FindForm.volume_from)
    await message.answer("Объём от, литры или см³ (необязательно). Пропуск: -")


def _read_volume_bound(text: str) -> int | None | bool:
    raw = text.strip()
    if raw == "-":
        return None
    value = parse_volume_input(raw)
    if value is None:
        return False
    return value


@router.message(FindForm.volume_from)
async def find_volume_from(message: Message, state: FSMContext) -> None:
    value = _read_volume_bound(message.text or "")
    if value is False:
        await message.answer("Нужен объём: 1.6, 1,6 или 1600. Пропуск: -")
        return
    await state.update_data(volume_from=value)
    await state.set_state(FindForm.volume_to)
    await message.answer("Объём до, литры или см³ (необязательно). Пропуск: -")


@router.message(FindForm.volume_to)
async def find_volume_to(message: Message, state: FSMContext) -> None:
    value = _read_volume_bound(message.text or "")
    if value is False:
        await message.answer("Нужен объём: 1.6, 1,6 или 1600. Пропуск: -")
        return
    await state.update_data(volume_to=value)
    await state.set_state(FindForm.fuel)
    await message.answer(
        "Топливо: petrol / diesel / electric / any. Пропуск (any): -"
    )


@router.message(FindForm.fuel)
async def find_fuel(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip().lower()
    if raw == "-":
        fuel = "any"
    elif raw in ("petrol", "diesel", "electric", "any"):
        fuel = raw
    else:
        await message.answer("petrol, diesel, electric, any или -")
        return

    await state.update_data(fuel=fuel)
    await state.set_state(FindForm.price_from)
    await message.answer("Цена от, Kč (необязательно). Пропуск: -")


@router.message(FindForm.price_from)
async def find_price_from(message: Message, state: FSMContext) -> None:
    try:
        await state.update_data(price_from=_optional_int(message.text or ""))
    except ValueError:
        await message.answer("Число или -")
        return
    await state.set_state(FindForm.price_to)
    await message.answer("Цена до, Kč (необязательно). Пропуск: -")


@router.message(FindForm.price_to)
async def find_price_to(message: Message, state: FSMContext) -> None:
    try:
        price_to = _optional_int(message.text or "")
    except ValueError:
        await message.answer("Число или -")
        return

    data = await state.get_data()
    narrowed = bool((data.get("brand_slug") or "").strip()) or bool(data.get("query")) or (
        data.get("price_from") is not None or price_to is not None
    )
    if not narrowed:
        await state.update_data(reask_narrow=True, price_to=None)
        await state.set_state(FindForm.brand)
        await message.answer(
            "Без марки, текста или цены пришлось бы обойти весь каталог. "
            "Поиск не сохранён.\n\n"
            "Марка латиницей, например skoda. Чтобы искать по всем маркам, отправьте -"
        )
        return

    await state.clear()

    async with async_session_factory() as session:
        user = await get_or_create_user(session, message.from_user.id)  # type: ignore[union-attr]
        search = Search(
            user_id=user.id,
            brand_slug=data["brand_slug"],
            exclude_brands=data.get("exclude_brands"),
            query=data.get("query"),
            price_from=data.get("price_from"),
            price_to=price_to,
            year_from=data.get("year_from"),
            year_to=data.get("year_to"),
            mileage_to=data.get("mileage_to"),
            volume_from=data.get("volume_from"),
            volume_to=data.get("volume_to"),
            fuel=data.get("fuel") or "any",
            active=True,
        )
        session.add(search)
        await session.commit()
        search_id = search.id

    await message.answer(_format_search_summary(search_id, data, price_to))


@router.message(Command("searches"))
async def cmd_searches(message: Message) -> None:
    async with async_session_factory() as session:
        user = await get_or_create_user(session, message.from_user.id)  # type: ignore[union-attr]
        result = await session.execute(
            select(Search)
            .where(Search.user_id == user.id, Search.active.is_(True))
            .order_by(Search.id)
        )
        searches = list(result.scalars().all())

    if not searches:
        await message.answer("Активных поисков нет.")
        return

    lines = []
    for s in searches:
        parts = [f"#{s.id} {s.brand_slug or 'все марки'}"]
        if s.query:
            parts.append(f'«{s.query}»')
        if s.year_from or s.year_to:
            parts.append(f"год {s.year_from or '…'}–{s.year_to or '…'}")
        if s.fuel and s.fuel != "any":
            parts.append(s.fuel)
        if s.volume_from is not None or s.volume_to is not None:
            parts.append(
                f"объём {s.volume_from or '…'}–{s.volume_to or '…'} см³"
            )
        if s.price_from is not None or s.price_to is not None:
            parts.append(f"{s.price_from or '…'}–{s.price_to or '…'} Kč")
        if s.exclude_brands:
            parts.append(f"кроме {s.exclude_brands}")
        lines.append(" ".join(parts))
    await message.answer(
        "Активные поиски:\n" + "\n".join(lines) + "\n\nВыключить: /off"
    )


@router.message(Command("off"))
async def cmd_off(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(OffForm.search_id)
    await message.answer("Введите id поиска.")


@router.message(OffForm.search_id)
async def off_search_id(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("Нужен числовой id поиска.")
        return
    search_id = int(raw)
    await state.clear()
    async with async_session_factory() as session:
        user = await get_or_create_user(session, message.from_user.id)  # type: ignore[union-attr]
        result = await session.execute(
            select(Search).where(Search.id == search_id, Search.user_id == user.id)
        )
        search = result.scalar_one_or_none()
        if search is None:
            await message.answer("Поиск не найден.")
            return
        search.active = False
        await session.commit()
    await message.answer(f"Поиск #{search_id} выключен.")


@router.message(Command("watches"))
async def cmd_watches(message: Message) -> None:
    async with async_session_factory() as session:
        user = await get_or_create_user(session, message.from_user.id)  # type: ignore[union-attr]
        result = await session.execute(
            select(Watch, Listing)
            .join(Listing, Watch.bazos_id == Listing.bazos_id)
            .where(Watch.user_id == user.id, Watch.active.is_(True))
            .order_by(Watch.id)
        )
        rows = list(result.all())

    if not rows:
        await message.answer("Нет отслеживаемых объявлений.")
        return

    lines = []
    for watch, listing in rows:
        price = listing.price_czk if listing.price_czk is not None else "?"
        lines.append(f"{listing.bazos_id}: {listing.title[:60]} — {price} Kč")
    chunk: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) > 3500 and chunk:
            await message.answer("\n".join(chunk))
            chunk, size = [], 0
        chunk.append(line)
        size += len(line) + 1
    await message.answer("\n".join(chunk) + "\n\nСнять: /unwatch")


@router.message(Command("unwatch"))
async def cmd_unwatch(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(UnwatchForm.bazos_id)
    await message.answer("Введите id объявления.")


@router.message(UnwatchForm.bazos_id)
async def unwatch_bazos_id(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("Нужен числовой id объявления.")
        return
    bazos_id = int(raw)
    await state.clear()
    async with async_session_factory() as session:
        user = await get_or_create_user(session, message.from_user.id)  # type: ignore[union-attr]
        result = await session.execute(
            select(Watch).where(
                Watch.user_id == user.id,
                Watch.bazos_id == bazos_id,
                Watch.active.is_(True),
            )
        )
        watch = result.scalar_one_or_none()
        if watch is None:
            await message.answer("Отслеживание не найдено.")
            return
        watch.active = False
        await session.commit()
    await message.answer(f"Снято с отслеживания: {bazos_id}")


@router.callback_query(F.data.startswith("watch:"))
async def cb_watch(query: CallbackQuery) -> None:
    bazos_id = int(query.data.split(":", 1)[1])  # type: ignore[union-attr]
    async with async_session_factory() as session:
        user = await get_or_create_user(session, query.from_user.id)
        listing = await session.get(Listing, bazos_id)
        if listing is None:
            await query.answer("Объявление не в базе.", show_alert=True)
            return
        existing = await session.execute(
            select(Watch).where(
                Watch.user_id == user.id,
                Watch.bazos_id == bazos_id,
                Watch.active.is_(True),
            )
        )
        if existing.scalar_one_or_none():
            await query.answer("Уже в отслеживании.")
            return
        session.add(
            Watch(
                user_id=user.id,
                bazos_id=bazos_id,
                last_price_czk=listing.price_czk,
                active=True,
            )
        )
        await session.commit()
    await query.answer("Добавлено в отслеживание.")


@router.callback_query(F.data.startswith("hide:"))
async def cb_hide(query: CallbackQuery) -> None:
    m = re.match(r"hide:(\d+):(\d+)", query.data or "")
    if not m:
        await query.answer()
        return
    search_id, bazos_id = int(m.group(1)), int(m.group(2))
    from app.models import SearchHit

    async with async_session_factory() as session:
        user = await get_or_create_user(session, query.from_user.id)
        if search_id > 0:
            search = await session.get(Search, search_id)
            if search is None or search.user_id != user.id:
                await query.answer("Нет доступа.", show_alert=True)
                return
        # Скрыть значит: больше не показывать это объявление ни по одному поиску
        # и снять слежение, если оно было.
        hits = await session.execute(
            select(SearchHit)
            .join(Search, SearchHit.search_id == Search.id)
            .where(Search.user_id == user.id, SearchHit.bazos_id == bazos_id)
        )
        for hit in hits.scalars().all():
            hit.hidden = True
            hit.telegram_message_id = None
        watches = await session.execute(
            select(Watch).where(
                Watch.user_id == user.id,
                Watch.bazos_id == bazos_id,
                Watch.active.is_(True),
            )
        )
        for watch in watches.scalars().all():
            watch.active = False
            watch.telegram_message_id = None
        await session.commit()
    await query.answer("Скрыто.")
    if query.message is not None:
        try:
            await query.message.delete()
        except Exception:
            logger.exception("hide delete %s", bazos_id)


def listing_notify_keyboard(search_id: int, bazos_id: int) -> InlineKeyboardMarkup:
    # search_id 0 — повторный показ отслеживаемого объявления: «Скрыть» снимает слежение.
    row = [
        InlineKeyboardButton(text="Интересно", callback_data=f"watch:{bazos_id}"),
        InlineKeyboardButton(text="Скрыть", callback_data=f"hide:{search_id}:{bazos_id}"),
    ]
    return InlineKeyboardMarkup(inline_keyboard=[row])


def format_usd_line(listing: Listing) -> str:
    if listing.usd_net is not None:
        line = f"Примерно {listing.usd_net} USD (нетто)"
        if listing.fuel == "electric":
            line += ". Электро: пошлина принята 0"
        return line
    note = (listing.price_note or "").lower()
    if "volume" in note:
        return "Цену в USD посчитать нельзя: не найден объём."
    if "year" in note:
        return "Цену в USD посчитать нельзя: не найден год."
    if "price is missing" in note:
        return "Цену в USD посчитать нельзя: в объявлении нет настоящей цены."
    if "exchange rate" in note:
        return "Цену в USD посчитать не удалось: курсы недоступны."
    if listing.price_note:
        return listing.price_note
    return "Цена в USD не рассчитана"


def format_listing_caption(listing: Listing, max_translation: int = 500) -> str:
    trans = ""
    if listing.translation:
        trans = listing.translation[:max_translation]
        if len(listing.translation) > max_translation:
            trans += "…"
    lines = [
        listing.title,
        "",
        trans or "(без перевода)",
        "",
        f"Цена: {listing.price_czk or '?'} Kč",
        f"Город: {listing.city or '?'}",
        format_usd_line(listing),
        "",
        listing.url,
    ]
    return "\n".join(lines)


async def send_listing_notification(
    bot: Bot,
    chat_id: int,
    listing: Listing,
    search_id: int,
    *,
    extra: str | None = None,
) -> Message | None:
    text = format_listing_caption(listing)
    if extra:
        text = f"{extra}\n\n{text}"
    keyboard = listing_notify_keyboard(search_id, listing.bazos_id)
    if listing.photo_url:
        try:
            return await bot.send_photo(
                chat_id,
                listing.photo_url,
                caption=text[:1024],
                reply_markup=keyboard,
            )
        except Exception:
            logger.exception("send_photo failed for %s", listing.bazos_id)
    return await bot.send_message(
        chat_id, text, reply_markup=keyboard, disable_web_page_preview=False
    )


def create_dispatcher(bot: Bot) -> Any:
    from aiogram import Dispatcher

    dp = Dispatcher()
    dp.include_router(router)
    return dp