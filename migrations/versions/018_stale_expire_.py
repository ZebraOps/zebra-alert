"""baseline: 018_stale_expire.sql（原样执行 sql/018_stale_expire.sql）

Revision ID: '018_stale_expire'
Revises: '016_workdays'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '018_stale_expire'
down_revision = '016_workdays'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/018_stale_expire.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
