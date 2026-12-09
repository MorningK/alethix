"""M4 迁移：为 iterations 补邻居分片召回数量。

用于历史会话回放「相邻分片补召」步骤；旧数据默认 0。

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "iterations",
        sa.Column(
            "neighbor_chunk_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_column("iterations", "neighbor_chunk_count")
