"""price range is already on searches; brand exclusions and listing section

Revision ID: 0002_price_exclude
Revises: 0001_init
Create Date: 2026-12-03

"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_price_exclude"
down_revision: Union[str, None] = "0001_init"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("searches", sa.Column("exclude_brands", sa.Text(), nullable=True))
    op.add_column("listings", sa.Column("section_slug", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("listings", "section_slug")
    op.drop_column("searches", "exclude_brands")
