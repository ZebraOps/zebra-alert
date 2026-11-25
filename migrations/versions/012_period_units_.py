"""baseline: 012_period_units.sql（原样执行 sql/012_period_units.sql）

Revision ID: '012_period_units'
Revises: '011_oncall_shifts'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '012_period_units'
down_revision = '011_oncall_shifts'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/012_period_units.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
