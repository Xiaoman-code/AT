"""设备侧常驻进程 at-agent。

职责：注册、心跳、领任务、续租、执行、上报。采用 pull 模式，机房在 NAT 后也能部署。

M1 变化：
- 执行放在独立子进程（``ProcessRunner``），单设备卡死不会拖垮 Agent
- 执行期间后台线程按 ``renew_interval`` 续租，长用例不会被误回收
"""

from __future__ import annotations

import argparse
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from .runner import InlineRunner, ProcessRunner, TaskRunner
from .types import DeviceInfo, DeviceState


@dataclass
class AgentConfig:
    server_url: str
    host_id: str
    heartbeat_interval: float = 10.0
    renew_interval: float = 20.0
    poll_timeout: float = 30.0
    task_timeout: float = 1800.0
    token: str | None = None


class _LeaseKeeper:
    """执行期间按固定间隔续租。"""

    def __init__(self, renew: Callable[[], bool], interval: float) -> None:
        self._renew = renew
        self._interval = max(1.0, float(interval))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "_LeaseKeeper":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    def _loop(self) -> None:  # pragma: no cover - 时间相关
        while not self._stop.wait(self._interval):
            try:
                if not self._renew():
                    return
            except Exception:  # noqa: BLE001 - 续租失败不应中断执行
                continue


def _env_failure(task: dict[str, Any], message: str) -> list[dict[str, Any]]:
    return [
        {
            "case_name": str(task.get("name", "")),
            "status": "FAIL",
            "fail_type": "ENV_FAIL",
            "error": message,
        }
    ]


class Agent:
    """一台 Device Host 上的代理进程。"""

    def __init__(
        self,
        config: AgentConfig,
        devices: list[DeviceInfo] | None = None,
        runner: TaskRunner | None = None,
        driver_kind: str = "u2",
        driver_options: dict[str, Any] | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self.devices = devices or []
        self.runner = runner or ProcessRunner()
        self.driver_kind = driver_kind
        self.driver_options = dict(driver_options or {})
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
            "devices": [
                {"id": d.id, "serial": d.serial, "state": d.state.value}
                for d in self.devices
            ],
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

    def renew(self, task_id: str) -> bool:
        resp = self.client.post("/agent/leases/renew", json={"task_id": task_id})
        if resp.status_code != 200:
            return False
        return bool(resp.json().get("renewed"))

    def report(self, task_id: str, results: list[dict[str, Any]]) -> dict[str, Any]:
        resp = self.client.post(
            f"/agent/tasks/{task_id}/result", json={"results": results}
        )
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------
    def build_payload(self, task: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": task.get("name", ""),
            "case_paths": list(task.get("case_paths") or []),
            "vars": dict(task.get("vars") or {}),
            "driver": self.driver_kind,
            "driver_options": {**self.driver_options, "serial": task.get("serial") or ""},
        }

    def run_once(self) -> bool:
        """领一次任务并执行，没有任务返回 False。"""
        task = self.poll()
        if task is None:
            return False

        task_id = str(task["id"])
        keeper = _LeaseKeeper(lambda: self.renew(task_id), self.config.renew_interval).start()
        try:
            results = self.runner.run(
                self.build_payload(task), timeout=self.config.task_timeout
            )
        except Exception as exc:  # noqa: BLE001 - 任何异常都要落成结果而不是丢掉任务
            results = _env_failure(task, f"{type(exc).__name__}: {exc}")
        finally:
            keeper.stop()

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
    parser.add_argument("--fake-element", action="append", default=[], help="dry-run 时的已知元素")
    parser.add_argument("--inline", action="store_true", help="同进程执行，便于调试")
    parser.add_argument("--once", action="store_true", help="只跑一轮，便于调试")
    parser.add_argument("--heartbeat", type=float, default=10.0)
    parser.add_argument("--renew-interval", type=float, default=20.0)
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

    runner: TaskRunner = InlineRunner() if args.inline else ProcessRunner()

    agent = Agent(
        AgentConfig(
            server_url=args.server,
            host_id=args.host_id,
            heartbeat_interval=args.heartbeat,
            renew_interval=args.renew_interval,
        ),
        devices=devices,
        runner=runner,
        driver_kind="fake" if args.dry_run else "u2",
        driver_options={"elements": list(args.fake_element)},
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
