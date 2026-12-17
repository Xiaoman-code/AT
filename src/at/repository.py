"""仓储层：设备、租约、任务的全部读写。

并发假设：Server 单进程。会被并发调用的方法（claim / renew / complete /
reclaim）用同一把进程内锁串行化。将来多实例部署时，把锁换成数据库行锁
（PostgreSQL 的 ``SELECT ... FOR UPDATE``）即可，调用方不变。
"""

from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .models import Device, Host, Lease, Task, TaskResult
from .types import DeviceState

PENDING = "PENDING"
RUNNING = "RUNNING"
DONE = "DONE"
FAILED = "FAILED"

FLAKY = "FLAKY_SUSPECT"


# ----------------------------------------------------------------------
# 序列化辅助
# ----------------------------------------------------------------------
def task_dict(task: Task) -> dict[str, Any]:
    return {
        "id": task.id,
        "name": task.name,
        "case_paths": list(task.case_paths or []),
        "priority": task.priority,
        "selector": dict(task.selector or {}),
        "vars": dict(task.variables or {}),
        "status": task.status,
        "device_id": task.device_id,
        "serial": task.serial,
        "attempts": task.attempts,
        "max_attempts": task.max_attempts,
        "created_at": task.created_at,
    }


def device_dict(device: Device) -> dict[str, Any]:
    return {
        "id": device.id,
        "host_id": device.host_id,
        "serial": device.serial,
        "platform": "android",
        "model": device.model,
        "os_ver": device.os_ver,
        "labels": dict(device.labels or {}),
        "state": device.state,
    }


def selector_matches(selector: dict[str, Any], device: Device) -> bool:
    """标签匹配：支持等值与 ``>=`` 版本比较。"""
    wanted_id = selector.get("device_id")
    if wanted_id and wanted_id != device.id:
        return False
    for key, want in (selector.get("labels") or {}).items():
        have = (device.labels or {}).get(key)
        if have is None:
            return False
        if isinstance(want, str) and want.startswith(">="):
            try:
                if float(have) < float(want[2:]):
                    return False
            except ValueError:
                return False
        elif str(have) != str(want):
            return False
    return True


class Repository:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sessions = session_factory
        self._lock = threading.RLock()

    @contextmanager
    def _session(self) -> Iterator[Session]:
        session = self._sessions()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # ------------------------------------------------------------------
    # 主机与设备
    # ------------------------------------------------------------------
    def heartbeat_host(self, host_id: str, now: float | None = None) -> None:
        now = now or time.time()
        with self._lock, self._session() as session:
            host = session.get(Host, host_id)
            if host is None:
                session.add(Host(id=host_id, last_heartbeat=now))
            else:
                host.last_heartbeat = now

    def upsert_devices(
        self, host_id: str, devices: list[dict[str, Any]], now: float | None = None
    ) -> int:
        now = now or time.time()
        with self._lock, self._session() as session:
            for raw in devices:
                serial = str(raw["serial"])
                device_id = str(raw.get("id") or f"{host_id}:{serial}")
                device = session.get(Device, device_id)
                if device is None:
                    device = Device(id=device_id, host_id=host_id, serial=serial)
                    session.add(device)
                device.model = str(raw.get("model", device.model or ""))
                device.os_ver = str(raw.get("os_ver", device.os_ver or ""))
                device.labels = {
                    str(k): str(v) for k, v in (raw.get("labels") or {}).items()
                }
                device.last_seen = now
                if device.state in ("", DeviceState.OFFLINE.value, None):
                    device.state = DeviceState.IDLE.value
            return len(devices)

    def list_devices(self) -> list[dict[str, Any]]:
        with self._session() as session:
            rows = session.scalars(select(Device).order_by(Device.id))
            return [device_dict(d) for d in rows]

    def set_device_state(self, device_id: str, state: DeviceState | str) -> bool:
        value = state.value if isinstance(state, DeviceState) else state
        with self._lock, self._session() as session:
            device = session.get(Device, device_id)
            if device is None:
                return False
            device.state = value
            return True

    # ------------------------------------------------------------------
    # 任务
    # ------------------------------------------------------------------
    def enqueue(
        self,
        name: str,
        case_paths: list[str],
        priority: int = 1,
        selector: dict[str, Any] | None = None,
        variables: dict[str, Any] | None = None,
        max_attempts: int = 1,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = now or time.time()
        task = Task(
            id=uuid.uuid4().hex[:12],
            name=name,
            case_paths=list(case_paths),
            priority=int(priority),
            selector=dict(selector or {}),
            variables=dict(variables or {}),
            status=PENDING,
            attempts=0,
            max_attempts=max(1, int(max_attempts)),
            created_at=now,
            updated_at=now,
        )
        with self._lock, self._session() as session:
            session.add(task)
            return task_dict(task)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._session() as session:
            task = session.get(Task, task_id)
            return task_dict(task) if task else None

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._session() as session:
            rows = session.scalars(select(Task).order_by(Task.created_at))
            return [task_dict(t) for t in rows]

    def get_results(self, task_id: str) -> list[dict[str, Any]]:
        with self._session() as session:
            rows = session.scalars(
                select(TaskResult)
                .where(TaskResult.task_id == task_id)
                .order_by(TaskResult.id)
            )
            return [dict(row.payload) for row in rows]

    # ------------------------------------------------------------------
    # 调度与租约
    # ------------------------------------------------------------------
    def claim(
        self,
        host_id: str,
        ttl: float,
        device_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """领取优先级最高的可匹配任务。

        ``device_id`` 为空时从该 Host 的空闲设备里挑一台（兼容单 worker 模式）；
        指定时只给这台设备分配，供每设备一个 worker 的并行模式使用。
        """
        now = now or time.time()
        with self._lock, self._session() as session:
            query = select(Device).where(
                Device.host_id == host_id,
                Device.state == DeviceState.IDLE.value,
            )
            if device_id:
                query = query.where(Device.id == device_id)
            idle = list(session.scalars(query))
            if not idle:
                return None
            pending = list(
                session.scalars(
                    select(Task)
                    .where(Task.status == PENDING)
                    .order_by(Task.priority, Task.created_at)
                )
            )
            for task in pending:
                selector = dict(task.selector or {})
                for device in idle:
                    if not selector_matches(selector, device):
                        continue
                    device.state = DeviceState.BUSY.value
                    task.status = RUNNING
                    task.device_id = device.id
                    task.serial = device.serial
                    task.updated_at = now
                    lease = session.get(Lease, device.id)
                    if lease is None:
                        session.add(
                            Lease(
                                device_id=device.id,
                                task_id=task.id,
                                expire_at=now + ttl,
                                renewed_at=now,
                            )
                        )
                    else:
                        lease.task_id = task.id
                        lease.expire_at = now + ttl
                        lease.renewed_at = now
                    return {**task_dict(task), "device_id": device.id, "serial": device.serial}
            return None

    def renew(self, task_id: str, ttl: float, now: float | None = None) -> bool:
        now = now or time.time()
        with self._lock, self._session() as session:
            lease = session.scalar(select(Lease).where(Lease.task_id == task_id))
            if lease is None:
                return False
            lease.expire_at = now + ttl
            lease.renewed_at = now
            return True

    def complete(
        self, task_id: str, results: list[dict[str, Any]], now: float | None = None
    ) -> dict[str, Any]:
        now = now or time.time()
        with self._lock, self._session() as session:
            task = session.get(Task, task_id)
            if task is None:
                raise KeyError(task_id)
            if task.status != RUNNING:
                # 幂等：重复上报（超时重发、网络重试）不再写第二条结果
                return task_dict(task)

            attempt = task.attempts
            for payload in results:
                session.add(
                    TaskResult(
                        task_id=task_id,
                        attempt=attempt,
                        payload=payload,
                        created_at=now,
                    )
                )

            failed = [r for r in results if r.get("status") != "PASS"]
            self._release_device(session, task)

            if failed and attempt + 1 < task.max_attempts:
                task.attempts = attempt + 1
                task.status = PENDING  # 退回队列，等下一台空闲设备
                task.device_id = None
                task.serial = None
            else:
                task.status = FAILED if failed else DONE

            if not failed and attempt > 0:
                self._mark_flaky(session, task_id)
            task.updated_at = now
            return task_dict(task)

    def reclaim_expired(self, now: float | None = None) -> int:
        """回收过期租约：设备回到池子，任务退回队列或判失败。"""
        now = now or time.time()
        reclaimed = 0
        with self._lock, self._session() as session:
            for lease in list(session.scalars(select(Lease).where(Lease.expire_at < now))):
                device = session.get(Device, lease.device_id)
                if device is not None:
                    device.state = DeviceState.IDLE.value
                task = session.get(Task, lease.task_id)
                if task is not None and task.status == RUNNING:
                    if task.attempts + 1 < task.max_attempts:
                        task.attempts += 1
                        task.status = PENDING
                    else:
                        task.status = FAILED
                    task.device_id = None
                    task.serial = None
                    task.updated_at = now
                session.delete(lease)
                reclaimed += 1
        return reclaimed

    def mark_stale_hosts(self, timeout: float, now: float | None = None) -> int:
        """主机心跳超时 → 其下设备置 OFFLINE。"""
        now = now or time.time()
        offline = 0
        with self._lock, self._session() as session:
            stale = [
                h.id
                for h in session.scalars(select(Host))
                if now - h.last_heartbeat > timeout
            ]
            if not stale:
                return 0
            for device in session.scalars(select(Device).where(Device.host_id.in_(stale))):
                if device.state != DeviceState.OFFLINE.value:
                    device.state = DeviceState.OFFLINE.value
                    offline += 1
        return offline

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    @staticmethod
    def _release_device(session: Session, task: Task) -> None:
        if not task.device_id:
            return
        device = session.get(Device, task.device_id)
        if device is not None:
            device.state = DeviceState.IDLE.value
            device.last_seen = time.time()
        lease = session.get(Lease, task.device_id)
        if lease is not None:
            session.delete(lease)

    @staticmethod
    def _mark_flaky(session: Session, task_id: str) -> None:
        """重试后通过 → 标记 flaky，便于后续统计不稳定用例。"""
        for row in session.scalars(
            select(TaskResult).where(TaskResult.task_id == task_id)
        ):
            payload = dict(row.payload or {})
            if payload.get("status") == "PASS":
                payload["fail_type"] = FLAKY
                payload["flaky"] = True
                row.payload = payload
