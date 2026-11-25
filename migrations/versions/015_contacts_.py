"""baseline: 015_contacts.sql（原样执行 sql/015_contacts.sql）

Revision ID: '015_contacts'
Revises: '014_push_kinds'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '015_contacts'
down_revision = '014_push_kinds'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/015_contacts.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
