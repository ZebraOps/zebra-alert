"""baseline: 010_routing.sql（原样执行 sql/010_routing.sql）

Revision ID: '010_routing'
Revises: '009_mappings'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '010_routing'
down_revision = '009_mappings'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/010_routing.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
