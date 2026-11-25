"""baseline: 001_init.sql（原样执行 sql/001_init.sql）

Revision ID: '001_init'
Revises: None
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '001_init'
down_revision = None
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/001_init.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
