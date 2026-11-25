"""baseline: 006_flapping.sql（原样执行 sql/006_flapping.sql）

Revision ID: '006_flapping'
Revises: '005_playbooks'
"""
from __future__ import annotations
import pathlib
from alembic import op

revision = '006_flapping'
down_revision = '005_playbooks'
branch_labels = None
depends_on = None

_SQL = pathlib.Path(__file__).resolve().parent / '../../sql/006_flapping.sql'


def upgrade() -> None:
    op.execute(_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # baseline 转换：回退按需手写
    pass
