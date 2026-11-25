"""baseline: 013_event_kinds.sql（原样执行 sql/013_event_kinds.sql）

Revision ID: '013_event_kinds'
Revises: '012_period_units'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '013_event_kinds'
down_revision = '012_period_units'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/013_event_kinds.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
