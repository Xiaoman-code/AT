"""服务端接口测试：持久化、租约、重试、flaky。"""

from __future__ import annotations

from fastapi.testclient import TestClient
from pytest import fixture

from at.db import init_db, make_engine, make_session_factory
from at.repository import Repository
from at.server import create_app


@fixture()
def repository() -> Repository:
    engine = make_engine("sqlite://")
    init_db(engine)
    return Repository(make_session_factory(engine))


@fixture()
def client(repository: Repository) -> TestClient:
    return TestClient(create_app(repository, lease_ttl=90.0, host_timeout=120.0))


def _register(client: TestClient, host_id: str = "h1") -> None:
    resp = client.post(
        "/agent/register",
        json={"host_id": host_id, "devices": [{"serial": "ABC123", "labels": {"os": "13"}}]},
    )
    assert resp.status_code == 200


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_register_marks_device_idle(client: TestClient) -> None:
    _register(client)
    devices = client.get("/api/devices").json()
    assert len(devices) == 1
    assert devices[0]["id"] == "h1:ABC123"
    assert devices[0]["state"] == "IDLE"


def test_full_task_lifecycle(client: TestClient) -> None:
    _register(client)
    task = client.post(
        "/api/tasks", json={"name": "smoke", "case_paths": ["cases/login.yaml"]}
    ).json()
    assert task["status"] == "PENDING"

    polled = client.get("/agent/tasks/poll", params={"host_id": "h1"}).json()
    assert polled["id"] == task["id"]
    assert polled["status"] == "RUNNING"
    assert polled["serial"] == "ABC123"
    assert polled["fencing_token"] >= 1
    assert client.get("/api/devices").json()[0]["state"] == "BUSY"

    resp = client.post(
        f"/agent/tasks/{task['id']}/result",
        json={
            "results": [{"case_name": "login", "status": "PASS"}],
            "fencing_token": polled["fencing_token"],
        },
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "DONE"

    assert client.get("/api/devices").json()[0]["state"] == "IDLE"
    results = client.get(f"/api/tasks/{task['id']}/results").json()
    assert results[0]["case_name"] == "login"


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
    assert first["id"] == high["id"]


def test_lease_renew_endpoint(client: TestClient) -> None:
    _register(client)
    task = client.post("/api/tasks", json={"name": "t", "case_paths": ["a"]}).json()
    polled = client.get("/agent/tasks/poll", params={"host_id": "h1"}).json()

    renewed = client.post(
        "/agent/leases/renew",
        json={"task_id": task["id"], "fencing_token": polled["fencing_token"]},
    ).json()
    assert renewed["renewed"] is True

    stale = client.post(
        "/agent/leases/renew", json={"task_id": task["id"], "fencing_token": 999}
    ).json()
    assert stale["renewed"] is False

    unknown = client.post("/agent/leases/renew", json={"task_id": "nope"}).json()
    assert unknown["renewed"] is False


def test_failed_task_retries_then_marked_flaky(client: TestClient) -> None:
    _register(client)
    task = client.post(
        "/api/tasks",
        json={"name": "retry", "case_paths": ["a.yaml"], "max_attempts": 2},
    ).json()

    first = client.get("/agent/tasks/poll", params={"host_id": "h1"}).json()
    assert first["id"] == task["id"]
    resp = client.post(
        f"/agent/tasks/{task['id']}/result",
        json={
            "results": [{"case_name": "a", "status": "FAIL", "fail_type": "CASE_FAIL"}],
            "fencing_token": first["fencing_token"],
        },
    ).json()
    assert resp["status"] == "PENDING"
    assert resp["attempts"] == 1
    assert client.get("/api/devices").json()[0]["state"] == "IDLE"

    second = client.get("/agent/tasks/poll", params={"host_id": "h1"}).json()
    assert second["id"] == task["id"]
    assert second["fencing_token"] > first["fencing_token"]
    resp = client.post(
        f"/agent/tasks/{task['id']}/result",
        json={
            "results": [{"case_name": "a", "status": "PASS"}],
            "fencing_token": second["fencing_token"],
        },
    ).json()
    assert resp["status"] == "DONE"

    results = client.get(f"/api/tasks/{task['id']}/results").json()
    assert len(results) == 2
    assert results[-1]["fail_type"] == "FLAKY_SUSPECT"


def test_result_for_unknown_task_returns_404(client: TestClient) -> None:
    assert client.post("/agent/tasks/nope/result", json={"results": []}).status_code == 404


def test_create_task_requires_case_paths(client: TestClient) -> None:
    resp = client.post("/api/tasks", json={"name": "x", "case_paths": []})
    assert resp.status_code == 400


def test_poll_with_device_id_only_assigns_that_device(client: TestClient) -> None:
    client.post(
        "/agent/register",
        json={"host_id": "h1", "devices": [{"serial": "A"}, {"serial": "B"}]},
    )
    task = client.post("/api/tasks", json={"name": "t", "case_paths": ["a"]}).json()

    polled = client.get(
        "/agent/tasks/poll", params={"host_id": "h1", "device_id": "h1:B"}
    ).json()
    assert polled["id"] == task["id"]
    assert polled["device_id"] == "h1:B"


def test_duplicate_report_keeps_single_result(client: TestClient) -> None:
    _register(client)
    task = client.post("/api/tasks", json={"name": "t", "case_paths": ["a"]}).json()
    polled = client.get("/agent/tasks/poll", params={"host_id": "h1"}).json()

    payload = {
        "results": [{"case_name": "a", "status": "PASS"}],
        "fencing_token": polled["fencing_token"],
    }
    client.post(f"/agent/tasks/{task['id']}/result", json=payload)
    client.post(f"/agent/tasks/{task['id']}/result", json=payload)

    assert len(client.get(f"/api/tasks/{task['id']}/results").json()) == 1


def test_stale_token_report_is_rejected(client: TestClient) -> None:
    _register(client)
    task = client.post("/api/tasks", json={"name": "t", "case_paths": ["a"]}).json()
    client.get("/agent/tasks/poll", params={"host_id": "h1"})

    resp = client.post(
        f"/agent/tasks/{task['id']}/result",
        json={"results": [{"case_name": "a", "status": "PASS"}], "fencing_token": 999},
    )
    assert resp.status_code == 409
    assert client.get("/api/devices").json()[0]["state"] == "BUSY"
