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

    def get(self, url: str, params: dict[str, Any] | None = None) -> StubResponse:
        if self.task is None:
            return StubResponse(204)
        task, self.task = self.task, None
        return StubResponse(200, task)

    def post(self, url: str, json: Any = None) -> StubResponse:
        self.posts.append((url, json))
        if url.endswith("/renew"):
            return StubResponse(200, {"renewed": True})
        return StubResponse(200, {"ok": True})


def _agent(client: StubClient) -> Agent:
    return Agent(
        AgentConfig(server_url="http://test", host_id="h1", renew_interval=999),
        devices=[],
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
