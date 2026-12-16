"""M6 迁移：为主动取消的问答运行增加 cancelled 终止原因。

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = (
    "stop_reason IS NULL OR stop_reason IN "
    "('sufficient','max_iterations_reached','no_new_queries',"
    "'no_new_evidence','low_relevance','budget_exceeded','internal_error')"
)
_NEW = (
    "stop_reason IS NULL OR stop_reason IN "
    "('sufficient','max_iterations_reached','no_new_queries',"
    "'no_new_evidence','low_relevance','budget_exceeded','internal_error','cancelled')"
)


def _recreate_constraint(expression: str) -> None:
    op.execute("ALTER TABLE agent_runs DROP CONSTRAINT IF EXISTS ck_agent_runs_stop_reason")
    op.execute(
        "ALTER TABLE agent_runs ADD CONSTRAINT ck_agent_runs_stop_reason "
        f"CHECK ({expression})"
    )


def upgrade() -> None:
    _recreate_constraint(_NEW)


def downgrade() -> None:
    # cancelled 是新枚举引入的值；旧 CHECK 不接受它。
    # 归一为 NULL：保留 failed 状态与其他历史原因，避免污染错误指标。
    op.execute("UPDATE agent_runs SET stop_reason = NULL WHERE stop_reason = 'cancelled'")
    _recreate_constraint(_OLD)
