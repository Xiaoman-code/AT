"""仓储层测试：优先级、标签匹配、租约、回收、重试与 flaky。"""

from __future__ import annotations

from at.db import init_db, make_engine, make_session_factory
from at.repository import Repository


def _repo() -> Repository:
    engine = make_engine("sqlite://")
    init_db(engine)
    return Repository(make_session_factory(engine))


def _ready(labels: dict[str, str] | None = None, serial: str = "A") -> Repository:
    repo = _repo()
    repo.heartbeat_host("h1")
    repo.upsert_devices(
        "h1", [{"serial": serial, "os_ver": "13", "labels": labels or {"os": "13"}}]
    )
    return repo


def test_priority_then_fifo() -> None:
    repo = _ready()
    repo.enqueue("low", ["a"], priority=2, now=1.0)
    high = repo.enqueue("high", ["b"], priority=0, now=2.0)

    claimed = repo.claim("h1", ttl=60, now=3.0)
    assert claimed is not None
    assert claimed["id"] == high["id"]


def test_label_matching_accepts_version_range() -> None:
    repo = _ready(labels={"os": "13"})
    task = repo.enqueue("t", ["a"], selector={"labels": {"os": ">=12"}}, now=1.0)

    claimed = repo.claim("h1", ttl=60, now=2.0)
    assert claimed is not None and claimed["id"] == task["id"]


def test_label_matching_rejects_too_old_device() -> None:
    repo = _ready(labels={"os": "10"})
    repo.enqueue("t", ["a"], selector={"labels": {"os": ">=12"}}, now=1.0)

    assert repo.claim("h1", ttl=60, now=2.0) is None


def test_claim_marks_device_busy_and_creates_lease() -> None:
    repo = _ready()
    repo.enqueue("t", ["a"], now=1.0)

    claimed = repo.claim("h1", ttl=10, now=100.0)
    assert claimed is not None
    assert claimed["status"] == "RUNNING"
    assert repo.list_devices()[0]["state"] == "BUSY"

    # 第二台设备不存在，不应重复分配同一台
    assert repo.claim("h1", ttl=10, now=101.0) is None


def test_renew_extends_lease() -> None:
    repo = _ready()
    task = repo.enqueue("t", ["a"], now=1.0)
    repo.claim("h1", ttl=10, now=100.0)

    assert repo.renew(task["id"], ttl=100, now=105.0) is True
    assert repo.reclaim_expired(now=150.0) == 0  # 已续约，未过期


def test_expired_lease_returns_device_and_retries_task() -> None:
    repo = _ready()
    task = repo.enqueue("t", ["a"], max_attempts=2, now=1.0)
    repo.claim("h1", ttl=10, now=100.0)

    assert repo.reclaim_expired(now=120.0) == 1
    assert repo.list_devices()[0]["state"] == "IDLE"
    reloaded = repo.get_task(task["id"])
    assert reloaded is not None
    assert reloaded["status"] == "PENDING"
    assert reloaded["attempts"] == 1


def test_expired_lease_without_retry_budget_fails_task() -> None:
    repo = _ready()
    task = repo.enqueue("t", ["a"], max_attempts=1, now=1.0)
    repo.claim("h1", ttl=10, now=100.0)

    repo.reclaim_expired(now=120.0)
    reloaded = repo.get_task(task["id"])
    assert reloaded is not None and reloaded["status"] == "FAILED"


def test_failure_requeues_then_flaky_on_retry_pass() -> None:
    repo = _ready()
    task = repo.enqueue("t", ["a"], max_attempts=2, now=1.0)

    repo.claim("h1", ttl=60, now=2.0)
    after_fail = repo.complete(
        task["id"], [{"case_name": "a", "status": "FAIL"}], now=3.0
    )
    assert after_fail["status"] == "PENDING"
    assert after_fail["attempts"] == 1
    assert repo.list_devices()[0]["state"] == "IDLE"

    repo.claim("h1", ttl=60, now=4.0)
    after_pass = repo.complete(
        task["id"], [{"case_name": "a", "status": "PASS"}], now=5.0
    )
    assert after_pass["status"] == "DONE"

    results = repo.get_results(task["id"])
    assert len(results) == 2
    assert results[-1]["fail_type"] == "FLAKY_SUSPECT"
    assert results[-1]["flaky"] is True


def test_stale_host_marks_devices_offline() -> None:
    repo = _ready()
    repo.heartbeat_host("h1", now=100.0)

    assert repo.mark_stale_hosts(timeout=10, now=200.0) == 1
    assert repo.list_devices()[0]["state"] == "OFFLINE"


def test_unknown_task_complete_raises() -> None:
    repo = _ready()
    try:
        repo.complete("nope", [])
    except KeyError:
        return
    raise AssertionError("应当抛 KeyError")
