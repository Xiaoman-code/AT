"""Agent 流程测试（Stub 客户端 + InlineRunner，不联网）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from at.agent import Agent, AgentConfig
from at.runner import InlineRunner

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
CASE = str(EXAMPLES / "cases" / "login_smoke.yaml")
ELEMENTS = {"登录", "请输入手机号", "btn_login", "首页"}


class StubResponse:
    def __init__(self, status_code: int, payload: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {}

    def json(self) -> dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class StubClient:
    def __init__(self, task: dict[str, Any] | None = None) -> None:
        self.task = task
        self.posts: list[tuple[str, Any]] = []
        self.gets: list[tuple[str, Any]] = []

    def get(self, url: str, params: dict[str, Any] | None = None) -> StubResponse:
        self.gets.append((url, params))
        if self.task is None:
            return StubResponse(204)
        task, self.task = self.task, None
        return StubResponse(200, task)

    def post(self, url: str, json: Any = None) -> StubResponse:
        self.posts.append((url, json))
        if url.endswith("/renew"):
            return StubResponse(200, {"renewed": True})
        return StubResponse(200, {"ok": True})


def _agent(client: StubClient, devices: list[Any] | None = None) -> Agent:
    return Agent(
        AgentConfig(server_url="http://test", host_id="h1", renew_interval=999),
        devices=devices or [],
        runner=InlineRunner(),
        driver_kind="fake",
        driver_options={"elements": list(ELEMENTS)},
        client=client,  # type: ignore[arg-type]
    )


def test_run_once_executes_and_reports() -> None:
    task = {
        "id": "t1",
        "name": "smoke",
        "serial": "ABC123",
        "case_paths": [CASE],
        "vars": {},
    }
    client = StubClient(task)

    assert _agent(client).run_once() is True

    url, payload = client.posts[-1]
    assert url == "/agent/tasks/t1/result"
    assert payload["results"][0]["status"] == "PASS"


def test_run_once_without_task_returns_false() -> None:
    client = StubClient(None)
    assert _agent(client).run_once() is False
    assert client.posts == []


def test_payload_carries_driver_and_serial() -> None:
    task = {"id": "t1", "name": "smoke", "serial": "ABC123", "case_paths": [CASE]}
    agent = _agent(StubClient(task))

    payload = agent.build_payload(task)
    assert payload["driver"] == "fake"
    assert payload["driver_options"]["serial"] == "ABC123"


def _device():
    from at.types import DeviceInfo, DeviceState

    return DeviceInfo(
        id="h1:ABC123", host_id="h1", serial="ABC123", state=DeviceState.IDLE
    )


def test_run_once_with_device_passes_device_id() -> None:
    task = {"id": "t1", "name": "smoke", "serial": "ABC123",
            "case_paths": [CASE], "device_id": "h1:ABC123"}
    client = StubClient(task)
    agent = _agent(client)

    assert agent.run_once(_device()) is True
    url, params = client.gets[-1]
    assert url == "/agent/tasks/poll"
    assert params["device_id"] == "h1:ABC123"


def test_heartbeat_reports_busy_state() -> None:
    client = StubClient(None)
    agent = _agent(client, devices=[_device()])

    agent.heartbeat()
    payload = client.posts[-1][1]
    assert payload["devices"][0]["state"] == "IDLE"

    agent._busy["h1:ABC123"] = True
    agent.heartbeat()
    payload = client.posts[-1][1]
    assert payload["devices"][0]["state"] == "BUSY"


class FlakyRegisterClient(StubClient):
    """前两次注册返回 502，模拟服务尚未就绪。"""

    def __init__(self) -> None:
        super().__init__(None)
        self.attempts = 0

    def post(self, url: str, json: Any = None) -> StubResponse:
        if url.endswith("/register"):
            self.attempts += 1
            if self.attempts < 3:
                return StubResponse(502)
        return super().post(url, json)


def test_register_retries_transient_failure() -> None:
    client = FlakyRegisterClient()
    agent = _agent(client)

    assert agent.register(retries=3, delay=0) == {"ok": True}
    assert client.attempts == 3


def test_renew_sends_fencing_token() -> None:
    client = StubClient(None)
    agent = _agent(client)

    assert agent.renew("t1", 42) is True
    url, payload = client.posts[-1]
    assert url == "/agent/leases/renew"
    assert payload == {"task_id": "t1", "fencing_token": 42}


def test_run_once_skips_report_when_nothing_to_report() -> None:
    """运行器被取消（租约丢失）时返回空结果，不应再上报。"""

    class EmptyRunner:
        def run(self, payload, timeout=None, cancel_event=None):
            return []

    task = {"id": "t9", "name": "smoke", "serial": "ABC123", "case_paths": [CASE],
            "fencing_token": 3}
    client = StubClient(task)
    agent = Agent(
        AgentConfig(server_url="http://test", host_id="h1", renew_interval=999),
        devices=[],
        runner=EmptyRunner(),  # type: ignore[arg-type]
        driver_kind="fake",
        client=client,  # type: ignore[arg-type]
    )

    assert agent.run_once() is True
    assert all("/result" not in url for url, _ in client.posts)
