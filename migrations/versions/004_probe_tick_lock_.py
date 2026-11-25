"""baseline: 004_probe_tick_lock.sql（原样执行 sql/004_probe_tick_lock.sql）

Revision ID: '004_probe_tick_lock'
Revises: '003_probes'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '004_probe_tick_lock'
down_revision = '003_probes'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/004_probe_tick_lock.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
