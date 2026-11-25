"""baseline: 002_signals.sql（原样执行 sql/002_signals.sql）

Revision ID: '002_signals'
Revises: '001_init'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '002_signals'
down_revision = '001_init'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/002_signals.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
