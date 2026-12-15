from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    searches: Mapped[list[Search]] = relationship(back_populates="user")
    watches: Mapped[list[Watch]] = relationship(back_populates="user")
    notifications: Mapped[list[Notification]] = relationship(back_populates="user")


class Search(Base):
    __tablename__ = "searches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    brand_slug: Mapped[str] = mapped_column(String(64), nullable=False)
    exclude_brands: Mapped[str | None] = mapped_column(Text, nullable=True)
    query: Mapped[str | None] = mapped_column(String(256), nullable=True)
    price_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    zip_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    radius_km: Mapped[int | None] = mapped_column(Integer, nullable=True)
    year_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    year_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mileage_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    volume_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    volume_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fuel: Mapped[str | None] = mapped_column(String(32), nullable=True)
    gearbox: Mapped[str | None] = mapped_column(String(32), nullable=True)
    volume_cc: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exclude_accident: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    max_usd: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anchor_ids: Mapped[str | None] = mapped_column(Text, nullable=True)

    user: Mapped[User] = relationship(back_populates="searches")
    hits: Mapped[list[SearchHit]] = relationship(back_populates="search")


class Listing(Base):
    __tablename__ = "listings"

    bazos_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    section_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    translation: Mapped[str | None] = mapped_column(Text, nullable=True)
    price_czk: Mapped[int | None] = mapped_column(Integer, nullable=True)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    zip_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mileage_km: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fuel: Mapped[str | None] = mapped_column(String(32), nullable=True)
    gearbox: Mapped[str | None] = mapped_column(String(32), nullable=True)
    volume_cc: Mapped[int | None] = mapped_column(Integer, nullable=True)
    accident: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    photo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    usd_net: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    calculated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    first_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    hits: Mapped[list[SearchHit]] = relationship(back_populates="listing")
    watches: Mapped[list[Watch]] = relationship(back_populates="listing")


class SearchHit(Base):
    __tablename__ = "search_hits"
    __table_args__ = (UniqueConstraint("search_id", "bazos_id", name="uq_search_bazos"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"), nullable=False)
    bazos_id: Mapped[int] = mapped_column(ForeignKey("listings.bazos_id"), nullable=False)
    notified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    search: Mapped[Search] = relationship(back_populates="hits")
    listing: Mapped[Listing] = relationship(back_populates="hits")


class Watch(Base):
    __tablename__ = "watches"
    __table_args__ = (
        Index(
            "uq_watch_user_bazos_active",
            "user_id",
            "bazos_id",
            unique=True,
            postgresql_where="active IS TRUE",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    bazos_id: Mapped[int] = mapped_column(ForeignKey("listings.bazos_id"), nullable=False)
    last_price_czk: Mapped[int | None] = mapped_column(Integer, nullable=True)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="watches")
    listing: Mapped[Listing] = relationship(back_populates="watches")


class NotificationKind(str, enum.Enum):
    new = "new"
    drop = "drop"
    rise = "rise"
    change = "change"
    removed = "removed"


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "bazos_id",
            "kind",
            "price_czk",
            name="uq_notification_dedupe",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    bazos_id: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    price_czk: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="notifications")