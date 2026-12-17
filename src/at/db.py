"""数据库引擎与会话。

M1 用 SQLite（单机部署足够），但模型与查询都走 SQLAlchemy，
将来换 PostgreSQL 只需改连接串，不动作业代码。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。"""


def make_engine(url: str) -> Engine:
    kwargs: dict[str, Any] = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url or url in ("sqlite://", "sqlite:"):
            # 内存库必须复用同一连接，否则每次连接都是空库
            kwargs["poolclass"] = StaticPool
    return create_engine(url, **kwargs)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


# 轻量迁移：create_all 不会给已存在的表补列，这里补上。
# 正式迁移（Alembic）在 M2 引入，当前只覆盖增量加列这一类变更。
_ADDED_COLUMNS: list[tuple[str, str, str]] = [
    ("device", "fencing_seq", "INTEGER NOT NULL DEFAULT 0"),
    ("device", "env_fail_count", "INTEGER NOT NULL DEFAULT 0"),
    ("lease", "fencing_token", "INTEGER NOT NULL DEFAULT 0"),
    ("host", "version", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ("host", "capabilities", "JSON"),
]


def _ensure_columns(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as conn:
        for table, column, ddl in _ADDED_COLUMNS:
            existing = {
                row[1]
                for row in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            }
            if column not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db(engine: Engine) -> None:
    """建表并补齐新增列。"""
    from . import models  # noqa: F401  确保模型已注册到 Base.metadata

    Base.metadata.create_all(engine)
    _ensure_columns(engine)
