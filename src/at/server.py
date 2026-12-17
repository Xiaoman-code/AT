"""控制面服务：FastAPI 应用 + 仓储层。

M1 起改用 SQLite + SQLAlchemy 持久化；接口形状与 M0 保持一致，Agent 无需感知。
换 PostgreSQL 只需设置 ``AT_DB_URL=postgresql+psycopg://...``。
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from .db import init_db, make_engine, make_session_factory
from .repository import Repository
from .types import LeaseLost

DEFAULT_DB_URL = os.environ.get("AT_DB_URL", "sqlite:///at.db")
DEFAULT_LEASE_TTL = float(os.environ.get("AT_LEASE_TTL", "90"))
DEFAULT_HOST_TIMEOUT = float(os.environ.get("AT_HOST_TIMEOUT", "120"))


# ----------------------------------------------------------------------
# 请求模型
# ----------------------------------------------------------------------
class RegisterRequest(BaseModel):
    host_id: str
    devices: list[dict[str, Any]] = Field(default_factory=list)
    token: str | None = None
    agent_version: str = ""
    capabilities: list[str] = Field(default_factory=list)


class HeartbeatRequest(BaseModel):
    host_id: str
    devices: list[dict[str, Any]] = Field(default_factory=list)


class RenewRequest(BaseModel):
    task_id: str
    fencing_token: int | None = None


class CreateTaskRequest(BaseModel):
    name: str
    case_paths: list[str]
    priority: int = 1
    device: dict[str, Any] = Field(default_factory=dict)
    vars: dict[str, Any] = Field(default_factory=dict)
    max_attempts: int = 1


class TaskResultRequest(BaseModel):
    results: list[dict[str, Any]] = Field(default_factory=list)
    fencing_token: int | None = None


# ----------------------------------------------------------------------
# 应用工厂
# ----------------------------------------------------------------------
def create_app(
    repository: Repository,
    lease_ttl: float = DEFAULT_LEASE_TTL,
    host_timeout: float = DEFAULT_HOST_TIMEOUT,
) -> FastAPI:
    app = FastAPI(title="AT Platform", version="0.2.0")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # -- Agent 侧 ------------------------------------------------------
    @app.post("/agent/register")
    def register(req: RegisterRequest) -> dict[str, Any]:
        repository.heartbeat_host(
            req.host_id, version=req.agent_version, capabilities=req.capabilities
        )
        repository.upsert_devices(req.host_id, req.devices)
        return {
            "host_id": req.host_id,
            "devices": len(req.devices),
            "protocol_version": 2,
        }

    @app.post("/agent/heartbeat")
    def heartbeat(req: HeartbeatRequest) -> dict[str, bool]:
        repository.heartbeat_host(req.host_id)
        if req.devices:
            repository.upsert_devices(req.host_id, req.devices)
        return {"ok": True}

    @app.post("/agent/leases/renew")
    def renew(req: RenewRequest) -> dict[str, bool]:
        # 续约失败说明租约已被回收或转给他人，Agent 应终止当前任务
        return {
            "renewed": repository.renew(req.task_id, lease_ttl, req.fencing_token)
        }

    @app.get("/agent/tasks/poll", response_model=None)
    def poll(host_id: str, device_id: str | None = None) -> Any:
        repository.reclaim_expired()
        repository.mark_stale_hosts(host_timeout)
        task = repository.claim(host_id, lease_ttl, device_id=device_id)
        if task is None:
            return Response(status_code=204)
        return task

    @app.post("/agent/tasks/{task_id}/result")
    def report(task_id: str, req: TaskResultRequest) -> dict[str, Any]:
        try:
            task = repository.complete(task_id, req.results, req.fencing_token)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="task not found") from exc
        except LeaseLost as exc:
            # 409：结果属于一个已经失效的租约，拒绝写入，避免污染当前执行
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"task_id": task_id, "status": task["status"], "attempts": task["attempts"]}

    # -- 平台侧 --------------------------------------------------------
    @app.get("/api/devices")
    def api_devices() -> list[dict[str, Any]]:
        return repository.list_devices()

    @app.get("/api/tasks")
    def api_tasks() -> list[dict[str, Any]]:
        return repository.list_tasks()

    @app.get("/api/tasks/{task_id}")
    def api_task(task_id: str) -> dict[str, Any]:
        task = repository.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return task

    @app.get("/api/tasks/{task_id}/results")
    def api_task_results(task_id: str) -> list[dict[str, Any]]:
        if repository.get_task(task_id) is None:
            raise HTTPException(status_code=404, detail="task not found")
        return repository.get_results(task_id)

    @app.post("/api/tasks")
    def api_create_task(req: CreateTaskRequest) -> dict[str, Any]:
        if not req.case_paths:
            raise HTTPException(status_code=400, detail="case_paths 不能为空")
        return repository.enqueue(
            name=req.name,
            case_paths=req.case_paths,
            priority=req.priority,
            selector=req.device,
            variables=req.vars,
            max_attempts=req.max_attempts,
        )

    return app


# ----------------------------------------------------------------------
# 默认实例（uvicorn / CLI 使用）
# ----------------------------------------------------------------------
engine = make_engine(DEFAULT_DB_URL)
init_db(engine)
store = Repository(make_session_factory(engine))
app = create_app(store)


def main() -> None:  # pragma: no cover - CLI 入口
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":  # pragma: no cover
    main()
