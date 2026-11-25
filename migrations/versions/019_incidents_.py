"""baseline: 019_incidents.sql（原样执行 sql/019_incidents.sql）

Revision ID: '019_incidents'
Revises: '018_stale_expire'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '019_incidents'
down_revision = '018_stale_expire'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/019_incidents.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
