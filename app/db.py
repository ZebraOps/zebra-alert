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
    sql_path = pathlib.Path(__file__).resolve().parent.parent / "sql" / "001_init.sql"
    ddl = sql_path.read_text(encoding="utf-8")
    with conn() as c, c.cursor() as cur:
        cur.execute(ddl)
    log.info("schema ensured from %s", sql_path.name)


def ping() -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("select 1")
        return cur.fetchone()[0] == 1
