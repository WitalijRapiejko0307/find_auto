"""store Telegram message id for a sent listing card

Revision ID: 0003_message_id
Revises: 0002_price_exclude
Create Date: 2026-12-03

"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_message_id"
down_revision: Union[str, None] = "0002_price_exclude"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "search_hits",
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "watches",
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("watches", "telegram_message_id")
    op.drop_column("search_hits", "telegram_message_id")
