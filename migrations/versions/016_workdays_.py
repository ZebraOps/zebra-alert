"""baseline: 016_workdays.sql（原样执行 sql/016_workdays.sql）

Revision ID: '016_workdays'
Revises: '015_contacts'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '016_workdays'
down_revision = '015_contacts'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/016_workdays.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
