"""连接池 + 建表。psycopg2 同步驱动：告警写入是短事务，线程池够用。"""

from __future__ import annotations

import logging
import pathlib
import threading
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
from psycopg2 import pool as pg_pool

from .config import settings

log = logging.getLogger("zebraalert.db")

_pool: pg_pool.ThreadedConnectionPool | None = None
_lock = threading.Lock()


def _get_pool() -> pg_pool.ThreadedConnectionPool:
    global _pool
    if _pool is None:
        with _lock:
            if _pool is None:
                _pool = pg_pool.ThreadedConnectionPool(1, 10, dsn=settings.dsn)
    return _pool


@contextmanager
def conn():
    """借一条连接；异常回滚，正常提交。"""
    pool = _get_pool()
    c = pool.getconn()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        pool.putconn(c)


def dict_cursor(c):
    return c.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def init_schema() -> None:
    """通过 alembic upgrade head 建表/迁移；alembic 自身出错时回退到原 sql/*.sql 顺序执行。

    SQL 全部 IF NOT EXISTS 可重复执行，因此对已有库也安全：alembic 首次在无
    alembic_version 表的库上跑会重放全部 SQL 并 stamp 到 head，后续启动直接跳过。
    """
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    try:
        from alembic import command
        from alembic.config import Config

        cfg = Config(str(repo_root / "alembic.ini"))
        command.upgrade(cfg, "head")
        log.info("schema ensured via alembic upgrade head")
        return
    except Exception as e:  # alembic 自身问题（env.py/连接等）——不能让 boot 挂掉
        log.warning("alembic upgrade failed (%s); falling back to raw sql/*.sql", e)
    _init_schema_raw_sql()


def _init_schema_raw_sql() -> None:
    sql_dir = pathlib.Path(__file__).resolve().parent.parent / "sql"
    files = sorted(sql_dir.glob("*.sql"))
    with conn() as c, c.cursor() as cur:
        for f in files:
            cur.execute(f.read_text(encoding="utf-8"))
    log.info("schema ensured from %s", ", ".join(f.name for f in files))


def ping() -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("select 1")
        return cur.fetchone()[0] == 1
