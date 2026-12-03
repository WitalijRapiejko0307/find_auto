"""engine volume bounds on a saved search

Revision ID: 0004_volume_bounds
Revises: 0003_message_id
Create Date: 2026-12-03

"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_volume_bounds"
down_revision: Union[str, None] = "0003_message_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("searches", sa.Column("volume_from", sa.Integer(), nullable=True))
    op.add_column("searches", sa.Column("volume_to", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("searches", "volume_to")
    op.drop_column("searches", "volume_from")
