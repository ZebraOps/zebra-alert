"""baseline: 008_topology.sql（原样执行 sql/008_topology.sql）

Revision ID: '008_topology'
Revises: '007_suppression'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '008_topology'
down_revision = '007_suppression'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/008_topology.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
