"""top listing ids that stop the next search pass

Revision ID: 0005_anchor_ids
Revises: 0004_volume_bounds
Create Date: 2026-12-03

"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_anchor_ids"
down_revision: Union[str, None] = "0004_volume_bounds"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("searches", sa.Column("anchor_ids", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("searches", "anchor_ids")
