"""baseline: 009_mappings.sql（原样执行 sql/009_mappings.sql）

Revision ID: '009_mappings'
Revises: '008_topology'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '009_mappings'
down_revision = '008_topology'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/009_mappings.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
