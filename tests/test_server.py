"""服务端接口测试（TestClient，内存存储）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from at.server import app, store


@pytest.fixture(autouse=True)
def _clean_store() -> None:
    store.reset()


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_register_marks_device_idle(client: TestClient) -> None:
    resp = client.post(
        "/agent/register",
        json={
            "host_id": "h1",
            "devices": [{"serial": "ABC123", "model": "Pixel 8", "os_ver": "14"}],
        },
    )
    assert resp.status_code == 200

    devices = client.get("/api/devices").json()
    assert len(devices) == 1
    assert devices[0]["id"] == "h1:ABC123"
    assert devices[0]["state"] == "IDLE"


def test_full_task_lifecycle(client: TestClient) -> None:
    client.post("/agent/register", json={"host_id": "h1", "devices": [{"serial": "ABC123"}]})

    task = client.post(
        "/api/tasks", json={"name": "smoke", "case_paths": ["cases/login.yaml"]}
    ).json()
    assert task["status"] == "PENDING"

    polled = client.get("/agent/tasks/poll", params={"host_id": "h1"}).json()
    assert polled["id"] == task["id"]
    assert polled["status"] == "RUNNING"
    assert polled["serial"] == "ABC123"

    assert client.get("/api/devices").json()[0]["state"] == "BUSY"

    resp = client.post(
        f"/agent/tasks/{task['id']}/result",
        json={"results": [{"case_name": "login", "status": "PASS"}]},
    )
    assert resp.status_code == 200

    assert client.get("/api/tasks").json()[0]["status"] == "DONE"
    # 任务完成必须把设备还回池子
    assert client.get("/api/devices").json()[0]["state"] == "IDLE"
    # 执行结果可查询
    results = client.get(f"/api/tasks/{task['id']}/results").json()
    assert results[0]["case_name"] == "login"
    assert results[0]["status"] == "PASS"


def test_poll_without_idle_device_returns_204(client: TestClient) -> None:
    client.post("/agent/register", json={"host_id": "h1", "devices": []})
    client.post("/api/tasks", json={"name": "smoke", "case_paths": ["a.yaml"]})

    assert client.get("/agent/tasks/poll", params={"host_id": "h1"}).status_code == 204


def test_priority_ordering(client: TestClient) -> None:
    client.post(
        "/agent/register",
        json={"host_id": "h1", "devices": [{"serial": "A"}, {"serial": "B"}]},
    )
    client.post("/api/tasks", json={"name": "low", "case_paths": ["a"], "priority": 2})
    high = client.post(
        "/api/tasks", json={"name": "high", "case_paths": ["b"], "priority": 0}
    ).json()

    first = client.get("/agent/tasks/poll", params={"host_id": "h1"}).json()
    assert first["id"] == high["id"], "P0 任务应优先被领取"


def test_result_for_unknown_task_returns_404(client: TestClient) -> None:
    resp = client.post("/agent/tasks/nope/result", json={"results": []})
    assert resp.status_code == 404
