"""ORM 模型：主机、设备、租约、任务、结果。

与设计文档第 10 章数据模型对应；M1 只落地调度闭环必需的表。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Float, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class Host(Base):
    __tablename__ = "host"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_heartbeat: Mapped[float] = mapped_column(Float, default=0.0)
    version: Mapped[str] = mapped_column(String(32), default="")
    capabilities: Mapped[list[str]] = mapped_column(JSON, default=list)


class Device(Base):
    __tablename__ = "device"

    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    host_id: Mapped[str] = mapped_column(String(128), index=True)
    serial: Mapped[str] = mapped_column(String(128))
    model: Mapped[str] = mapped_column(String(128), default="")
    os_ver: Mapped[str] = mapped_column(String(32), default="")
    labels: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    state: Mapped[str] = mapped_column(String(16), default="OFFLINE", index=True)
    last_seen: Mapped[float] = mapped_column(Float, default=0.0)
    # 每次分配设备时自增，用于生成租约的 fencing_token
    fencing_seq: Mapped[int] = mapped_column(Integer, default=0)
    # 连续环境失败次数，达到阈值后隔离设备
    env_fail_count: Mapped[int] = mapped_column(Integer, default=0)


class Lease(Base):
    """设备租约。带 TTL，靠心跳续约；过期由 Server 回收。

    ``fencing_token`` 在每次重新分配时递增：旧 Agent 恢复连接后带着过期
    token 上报，Server 直接拒绝，避免两个任务同时操作一台设备。
    """

    __tablename__ = "lease"

    device_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(32), index=True)
    expire_at: Mapped[float] = mapped_column(Float)
    renewed_at: Mapped[float] = mapped_column(Float)
    fencing_token: Mapped[int] = mapped_column(Integer, default=0)


class Task(Base):
    __tablename__ = "task"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(256))
    case_paths: Mapped[list[str]] = mapped_column(JSON, default=list)
    priority: Mapped[int] = mapped_column(Integer, default=1, index=True)
    selector: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    variables: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="PENDING", index=True)
    device_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    serial: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[float] = mapped_column(Float, default=0.0)


class TaskResult(Base):
    __tablename__ = "task_result"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(32), index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[float] = mapped_column(Float, default=0.0)
