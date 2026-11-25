"""baseline: 014_push_kinds.sql（原样执行 sql/014_push_kinds.sql）

Revision ID: '014_push_kinds'
Revises: '013_event_kinds'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '014_push_kinds'
down_revision = '013_event_kinds'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/014_push_kinds.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
