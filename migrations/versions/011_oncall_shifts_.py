"""baseline: 011_oncall_shifts.sql（原样执行 sql/011_oncall_shifts.sql）

Revision ID: '011_oncall_shifts'
Revises: '010_routing'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '011_oncall_shifts'
down_revision = '010_routing'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/011_oncall_shifts.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
