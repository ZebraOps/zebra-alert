"""baseline: 007_suppression.sql（原样执行 sql/007_suppression.sql）

Revision ID: '007_suppression'
Revises: '006_flapping'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '007_suppression'
down_revision = '006_flapping'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/007_suppression.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
