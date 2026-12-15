"""控制面服务：FastAPI 应用 + 内存实现。

M0 阶段用内存存储（进程重启即丢），M1 换成 PostgreSQL + Redis。
接口形状已按设计文档固定，替换实现不影响 Agent。
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from .types import DeviceInfo, DeviceState

app = FastAPI(title="AT Platform", version="0.1.0")


# ----------------------------------------------------------------------
# 请求模型
# ----------------------------------------------------------------------
class RegisterRequest(BaseModel):
    host_id: str
    devices: list[dict[str, Any]] = Field(default_factory=list)
    token: str | None = None


class HeartbeatRequest(BaseModel):
    host_id: str
    devices: list[dict[str, Any]] = Field(default_factory=list)


class CreateTaskRequest(BaseModel):
    name: str
    case_paths: list[str]
    priority: int = 1
    device: dict[str, Any] = Field(default_factory=dict)
    vars: dict[str, Any] = Field(default_factory=dict)


class TaskResultRequest(BaseModel):
    results: list[dict[str, Any]] = Field(default_factory=list)


# ----------------------------------------------------------------------
# 内存存储
# ----------------------------------------------------------------------
class InMemoryStore:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.devices: dict[str, DeviceInfo] = {}
        self.hosts: dict[str, float] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.results: dict[str, list[dict[str, Any]]] = {}
        self._queue: list[tuple[float, str]] = []

    # -- 设备 ---------------------------------------------------------
    def upsert_devices(self, host_id: str, devices: list[dict[str, Any]]) -> None:
        for raw in devices:
            serial = str(raw["serial"])
            device_id = str(raw.get("id") or f"{host_id}:{serial}")
            existing = self.devices.get(device_id)
            state = DeviceState.IDLE
            if existing is not None and existing.state in (
                DeviceState.BUSY,
                DeviceState.QUARANTINE,
            ):
                state = existing.state
            self.devices[device_id] = DeviceInfo(
                id=device_id,
                host_id=host_id,
                serial=serial,
                model=str(raw.get("model", "")),
                os_ver=str(raw.get("os_ver", "")),
                labels={str(k): str(v) for k, v in (raw.get("labels") or {}).items()},
                state=state,
            )

    def mark_host(self, host_id: str) -> None:
        self.hosts[host_id] = time.time()

    def _idle_device(self, host_id: str) -> DeviceInfo | None:
        for device in self.devices.values():
            if device.host_id == host_id and device.state == DeviceState.IDLE:
                return device
        return None

    # -- 任务 ---------------------------------------------------------
    def enqueue(
        self,
        name: str,
        case_paths: list[str],
        priority: int = 1,
        device: dict[str, Any] | None = None,
        variables: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        task_id = uuid.uuid4().hex[:12]
        task: dict[str, Any] = {
            "id": task_id,
            "name": name,
            "case_paths": list(case_paths),
            "priority": priority,
            "device": dict(device or {}),
            "vars": dict(variables or {}),
            "status": "PENDING",
            "device_id": None,
            "serial": None,
            "created_at": time.time(),
        }
        self.tasks[task_id] = task
        # score = priority * 10^12 + 入队毫秒时间戳，保证优先级优先、同级 FIFO
        self._queue.append((priority * 1e12 + time.time() * 1000, task_id))
        self._queue.sort()
        return task

    def poll(self, host_id: str) -> dict[str, Any] | None:
        for _, task_id in list(self._queue):
            task = self.tasks[task_id]
            if task["status"] != "PENDING":
                self._queue = [(s, t) for s, t in self._queue if t != task_id]
                continue
            device = self._idle_device(host_id)
            if device is None:
                return None
            device.state = DeviceState.BUSY
            task["status"] = "RUNNING"
            task["device_id"] = device.id
            task["serial"] = device.serial
            self._queue = [(s, t) for s, t in self._queue if t != task_id]
            return dict(task)
        return None

    def complete(self, task_id: str) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        task["status"] = "DONE"
        device_id = task.get("device_id")
        if device_id and device_id in self.devices:
            self.devices[device_id].state = DeviceState.IDLE
        return task

    def list_devices(self) -> list[dict[str, Any]]:
        return [d.to_dict() for d in self.devices.values()]

    def list_tasks(self) -> list[dict[str, Any]]:
        return list(self.tasks.values())


store = InMemoryStore()


# ----------------------------------------------------------------------
# Agent 侧接口
# ----------------------------------------------------------------------
@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/agent/register")
def register(req: RegisterRequest) -> dict[str, Any]:
    store.mark_host(req.host_id)
    store.upsert_devices(req.host_id, req.devices)
    return {"host_id": req.host_id, "devices": len(req.devices)}


@app.post("/agent/heartbeat")
def heartbeat(req: HeartbeatRequest) -> dict[str, bool]:
    store.mark_host(req.host_id)
    return {"ok": True}


@app.get("/agent/tasks/poll", response_model=None)
def poll(host_id: str) -> Any:
    task = store.poll(host_id)
    if task is None:
        return Response(status_code=204)
    return task


@app.post("/agent/tasks/{task_id}/result")
def report(task_id: str, req: TaskResultRequest) -> dict[str, Any]:
    try:
        task = store.complete(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="task not found") from exc
    store.results[task_id] = req.results
    return {"task_id": task_id, "status": task["status"]}


# ----------------------------------------------------------------------
# 平台侧接口
# ----------------------------------------------------------------------
@app.get("/api/devices")
def api_devices() -> list[dict[str, Any]]:
    return store.list_devices()


@app.get("/api/tasks")
def api_tasks() -> list[dict[str, Any]]:
    return store.list_tasks()


@app.get("/api/tasks/{task_id}/results")
def api_task_results(task_id: str) -> list[dict[str, Any]]:
    if task_id not in store.tasks:
        raise HTTPException(status_code=404, detail="task not found")
    return store.results.get(task_id, [])


@app.post("/api/tasks")
def api_create_task(req: CreateTaskRequest) -> dict[str, Any]:
    if not req.case_paths:
        raise HTTPException(status_code=400, detail="case_paths 不能为空")
    return store.enqueue(req.name, req.case_paths, req.priority, req.device, req.vars)


def main() -> None:  # pragma: no cover - CLI 入口
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":  # pragma: no cover
    main()
