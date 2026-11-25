"""baseline: 005_playbooks.sql（原样执行 sql/005_playbooks.sql）

Revision ID: '005_playbooks'
Revises: '004_probe_tick_lock'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '005_playbooks'
down_revision = '004_probe_tick_lock'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/005_playbooks.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
