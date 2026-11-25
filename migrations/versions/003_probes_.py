"""baseline: 003_probes.sql（原样执行 sql/003_probes.sql）

Revision ID: '003_probes'
Revises: '002_signals'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '003_probes'
down_revision = '002_signals'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/003_probes.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
