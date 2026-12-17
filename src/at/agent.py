"""设备侧常驻进程 at-agent。

职责：注册、心跳、领任务、续租、执行、上报。采用 pull 模式，机房在 NAT 后也能部署。

M1.5 起改为「每设备一个 worker」：同一 Host 上的 N 台设备可以真正并行，
而不是一个循环串行地一台一台跑。
"""

from __future__ import annotations

import argparse
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from . import __version__
from .runner import InlineRunner, ProcessRunner, TaskRunner
from .types import DeviceInfo, DeviceState


@dataclass
class AgentConfig:
    server_url: str
    host_id: str
    heartbeat_interval: float = 10.0
    renew_interval: float = 20.0
    poll_interval: float = 2.0
    poll_timeout: float = 30.0
    task_timeout: float = 600.0
    token: str | None = None
    agent_version: str = __version__
    capabilities: list[str] | None = None


class _LeaseKeeper:
    """执行期间按固定间隔续租；续租失败说明租约已失效。"""

    def __init__(
        self,
        renew: Callable[[], bool],
        interval: float,
        on_lost: Callable[[], None] | None = None,
    ) -> None:
        self._renew = renew
        self._on_lost = on_lost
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
                renewed = self._renew()
            except Exception:  # noqa: BLE001 - 续租异常当作暂时失败，下轮再试
                continue
            if not renewed:
                if self._on_lost is not None:
                    self._on_lost()
                return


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
        self._busy: dict[str, bool] = {device.id: False for device in self.devices}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------------
    # 与 Server 通信
    # ------------------------------------------------------------------
    def register(self, retries: int = 5, delay: float = 1.0) -> dict[str, Any]:
        """注册。对启动瞬间的瞬时错误（服务未就绪、网关 502）做重试。"""
        payload = {
            "host_id": self.config.host_id,
            "devices": [d.to_dict() for d in self.devices],
            "token": self.config.token,
            "agent_version": self.config.agent_version,
            "capabilities": list(self.config.capabilities or ["android", self.driver_kind]),
        }
        last_error: Exception | None = None
        for attempt in range(max(1, retries)):
            try:
                resp = self.client.post("/agent/register", json=payload)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:  # noqa: BLE001 - 注册失败要能自愈
                last_error = exc
                if attempt + 1 < retries:
                    time.sleep(delay)
        raise RuntimeError(f"注册失败（已重试 {retries} 次）") from last_error

    def heartbeat(self) -> None:
        payload = {
            "host_id": self.config.host_id,
            "devices": [
                {
                    "id": device.id,
                    "serial": device.serial,
                    "state": self._device_state(device),
                }
                for device in self.devices
            ],
        }
        self.client.post("/agent/heartbeat", json=payload).raise_for_status()

    def poll(self, device_id: str | None = None) -> dict[str, Any] | None:
        params: dict[str, Any] = {"host_id": self.config.host_id}
        if device_id:
            params["device_id"] = device_id
        resp = self.client.get("/agent/tasks/poll", params=params)
        if resp.status_code in (204, 404):
            return None
        resp.raise_for_status()
        return resp.json()

    def renew(self, task_id: str, fencing_token: int | None = None) -> bool:
        resp = self.client.post(
            "/agent/leases/renew",
            json={"task_id": task_id, "fencing_token": fencing_token},
        )
        if resp.status_code != 200:
            return False
        return bool(resp.json().get("renewed"))

    def report(
        self, task_id: str, results: list[dict[str, Any]], fencing_token: int | None = None
    ) -> dict[str, Any]:
        resp = self.client.post(
            f"/agent/tasks/{task_id}/result",
            json={"results": results, "fencing_token": fencing_token},
        )
        if resp.status_code == 409:
            # 租约已转给别的任务，丢弃本次结果
            return {"status": "LEASE_LOST"}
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

    def run_once(self, device: DeviceInfo | None = None) -> bool:
        """领一次任务并执行。传 device 时只领分给这台设备的任务。"""
        task = self.poll(device.id if device else None)
        if task is None:
            return False

        task_id = str(task["id"])
        token = task.get("fencing_token")
        busy_key = str(task.get("device_id") or (device.id if device else ""))
        self._busy[busy_key] = True

        lease_lost = threading.Event()
        keeper = _LeaseKeeper(
            lambda: self.renew(task_id, token),
            self.config.renew_interval,
            on_lost=lease_lost.set,
        ).start()
        try:
            results = self.runner.run(
                self.build_payload(task),
                timeout=self.config.task_timeout,
                cancel_event=lease_lost,
            )
        except Exception as exc:  # noqa: BLE001 - 任何异常都要落成结果而不是丢掉任务
            results = _env_failure(task, f"{type(exc).__name__}: {exc}")
        finally:
            keeper.stop()
            self._busy[busy_key] = False

        if lease_lost.is_set() or not results:
            # 设备已不属于本 Agent，结果不再有效，也不该写回
            return True

        self.report(task_id, results, token)
        return True

    def run_once_all(self) -> int:
        """每台设备各领一次任务，串行执行一遍。返回实际执行的任务数。"""
        return sum(1 for device in self.devices if self.run_once(device))

    # ------------------------------------------------------------------
    # 并行 worker
    # ------------------------------------------------------------------
    def _device_state(self, device: DeviceInfo) -> str:
        return (DeviceState.BUSY if self._busy.get(device.id) else DeviceState.IDLE).value

    def _worker(self, device: DeviceInfo) -> None:
        while not self._stop.is_set():
            try:
                worked = self.run_once(device)
            except Exception:  # noqa: BLE001 - 单设备异常不能拖垮整个 Agent
                worked = False
                self._stop.wait(min(1.0, self.config.poll_interval))
            if not worked and not self._stop.is_set():
                self._stop.wait(self.config.poll_interval)

    def start(self) -> None:
        """注册并给每台设备起一个 worker 线程。"""
        self.register()
        for device in self.devices:
            thread = threading.Thread(
                target=self._worker,
                args=(device,),
                name=f"worker-{device.serial or device.id}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=2.0)
        self._threads.clear()

    def run_forever(self) -> None:  # pragma: no cover - 常驻循环
        self.start()
        try:
            self.heartbeat()
            while not self._stop.wait(self.config.heartbeat_interval):
                try:
                    self.heartbeat()
                except Exception:  # noqa: BLE001 - 心跳失败下一轮再试
                    continue
        finally:
            self.stop()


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
    parser.add_argument("--once", action="store_true", help="每台设备各跑一轮，便于调试")
    parser.add_argument("--heartbeat", type=float, default=10.0)
    parser.add_argument("--renew-interval", type=float, default=20.0)
    parser.add_argument("--poll-interval", type=float, default=2.0)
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
            poll_interval=args.poll_interval,
        ),
        devices=devices,
        runner=runner,
        driver_kind="fake" if args.dry_run else "u2",
        driver_options={"elements": list(args.fake_element)},
    )

    if args.once:
        agent.register()
        agent.run_once_all()
        return 0

    agent.run_forever()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
