"""设备侧常驻进程 at-agent。

职责：注册、心跳、领任务、执行、上报。采用 pull 模式，机房在 NAT 后也能部署。
"""

from __future__ import annotations

import argparse
import socket
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from .case import load_case
from .executor import Executor
from .interfaces import Driver
from .types import ATError, DeviceInfo, DeviceState


@dataclass
class AgentConfig:
    server_url: str
    host_id: str
    heartbeat_interval: float = 10.0
    poll_timeout: float = 30.0
    token: str | None = None


def _default_driver_factory(serial: str) -> Driver:
    from .drivers.u2 import U2Driver  # 延迟导入，避免无真机环境被迫安装依赖

    return U2Driver(serial)


class Agent:
    """一台 Device Host 上的代理进程。"""

    def __init__(
        self,
        config: AgentConfig,
        devices: list[DeviceInfo] | None = None,
        driver_factory: Callable[[str], Driver] | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self.devices = devices or []
        self.driver_factory = driver_factory or _default_driver_factory
        self.client = client or httpx.Client(
            base_url=config.server_url,
            timeout=max(config.poll_timeout + 10.0, 30.0),
        )
        self._last_heartbeat = 0.0

    # ------------------------------------------------------------------
    # 与 Server 通信
    # ------------------------------------------------------------------
    def register(self) -> dict[str, Any]:
        payload = {
            "host_id": self.config.host_id,
            "devices": [d.to_dict() for d in self.devices],
            "token": self.config.token,
        }
        resp = self.client.post("/agent/register", json=payload)
        resp.raise_for_status()
        return resp.json()

    def heartbeat(self) -> None:
        payload = {
            "host_id": self.config.host_id,
            "devices": [{"id": d.id, "state": d.state.value} for d in self.devices],
        }
        self.client.post("/agent/heartbeat", json=payload).raise_for_status()
        self._last_heartbeat = time.monotonic()

    def poll(self) -> dict[str, Any] | None:
        resp = self.client.get(
            "/agent/tasks/poll", params={"host_id": self.config.host_id}
        )
        if resp.status_code in (204, 404):
            return None
        resp.raise_for_status()
        return resp.json()

    def report(self, task_id: str, results: list[dict[str, Any]]) -> None:
        payload = {"results": results}
        self.client.post(f"/agent/tasks/{task_id}/result", json=payload).raise_for_status()

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------
    def execute(self, task: dict[str, Any]) -> list[dict[str, Any]]:
        serial = str(task.get("serial") or task.get("device_serial") or "")
        driver = self.driver_factory(serial)
        results: list[dict[str, Any]] = []
        for case_path in task.get("case_paths", []):
            case = load_case(case_path)
            result = Executor(driver, variables=task.get("vars") or {}).run(case)
            results.append(result.to_dict())
        return results

    def run_once(self) -> bool:
        """领一次任务并执行，没有任务返回 False。"""
        task = self.poll()
        if task is None:
            return False
        task_id = str(task["id"])
        try:
            results = self.execute(task)
        except ATError as exc:
            results = [
                {
                    "case_name": str(task.get("name", "")),
                    "status": "FAIL",
                    "fail_type": "ENV_FAIL",
                    "error": str(exc),
                }
            ]
        self.report(task_id, results)
        return True

    def run_forever(self) -> None:  # pragma: no cover - 常驻循环
        self.register()
        while True:
            if time.monotonic() - self._last_heartbeat >= self.config.heartbeat_interval:
                self.heartbeat()
            if not self.run_once():
                time.sleep(1.0)


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI 入口
    parser = argparse.ArgumentParser(prog="at-agent", description="AT 设备侧代理")
    parser.add_argument("--server", required=True, help="控制面地址，如 http://127.0.0.1:8000")
    parser.add_argument("--host-id", default=socket.gethostname())
    parser.add_argument("--serial", action="append", default=[], help="设备序列号，可重复")
    parser.add_argument("--dry-run", action="store_true", help="用 FakeDriver 执行，不连真机")
    parser.add_argument("--once", action="store_true", help="只跑一轮，便于调试")
    parser.add_argument("--heartbeat", type=float, default=10.0)
    args = parser.parse_args(argv)

    devices = [
        DeviceInfo(
            id=f"{args.host_id}:{serial}",
            host_id=args.host_id,
            serial=serial,
            state=DeviceState.IDLE,
        )
        for serial in args.serial
    ]

    factory: Callable[[str], Driver]
    if args.dry_run:
        from .drivers.fake import FakeDriver

        def factory(_serial: str) -> Driver:  # noqa: F811
            return FakeDriver(elements=set())
    else:
        factory = _default_driver_factory

    agent = Agent(
        AgentConfig(
            server_url=args.server,
            host_id=args.host_id,
            heartbeat_interval=args.heartbeat,
        ),
        devices=devices,
        driver_factory=factory,
    )
    agent.register()
    if args.once:
        agent.run_once()
        return 0
    while True:
        agent.heartbeat()
        if not agent.run_once():
            time.sleep(1.0)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
