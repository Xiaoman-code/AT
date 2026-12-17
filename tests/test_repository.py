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
    claimed = repo.claim("h1", ttl=10, now=100.0)
    assert claimed is not None

    assert repo.renew(task["id"], ttl=100, fencing_token=claimed["fencing_token"], now=105.0) is True
    assert repo.reclaim_expired(now=150.0) == 0  # 已续约，未过期


def test_renew_with_stale_token_is_rejected() -> None:
    repo = _ready()
    task = repo.enqueue("t", ["a"], now=1.0)
    claimed = repo.claim("h1", ttl=10, now=100.0)
    assert claimed is not None

    assert repo.renew(task["id"], ttl=100, fencing_token=999, now=105.0) is False
    assert repo.renew(task["id"], ttl=100, now=105.0) is False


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

    first = repo.claim("h1", ttl=60, now=2.0)
    assert first is not None
    after_fail = repo.complete(
        task["id"],
        [{"case_name": "a", "status": "FAIL"}],
        first["fencing_token"],
        now=3.0,
    )
    assert after_fail["status"] == "PENDING"
    assert after_fail["attempts"] == 1
    assert repo.list_devices()[0]["state"] == "IDLE"

    second = repo.claim("h1", ttl=60, now=4.0)
    assert second is not None
    after_pass = repo.complete(
        task["id"],
        [{"case_name": "a", "status": "PASS"}],
        second["fencing_token"],
        now=5.0,
    )
    assert after_pass["status"] == "DONE"

    results = repo.get_results(task["id"])
    assert len(results) == 2
    assert results[-1]["fail_type"] == "FLAKY_SUSPECT"
    assert results[-1]["flaky"] is True


def test_complete_with_stale_token_is_rejected() -> None:
    import pytest

    from at.types import LeaseLost

    repo = _ready()
    task = repo.enqueue("t", ["a"], now=1.0)
    claimed = repo.claim("h1", ttl=60, now=2.0)
    assert claimed is not None

    with pytest.raises(LeaseLost):
        repo.complete(task["id"], [{"case_name": "a", "status": "PASS"}], 999, now=3.0)

    # 正确 token 仍可提交
    assert repo.complete(
        task["id"], [{"case_name": "a", "status": "PASS"}], claimed["fencing_token"], now=4.0
    )["status"] == "DONE"


def test_consecutive_env_failures_quarantine_device() -> None:
    repo = _ready()
    for index in range(3):
        task = repo.enqueue(f"t{index}", ["a"], now=float(index))
        claimed = repo.claim("h1", ttl=60, now=100.0 + index)
        assert claimed is not None
        repo.complete(
            task["id"],
            [{"case_name": "a", "status": "FAIL", "fail_type": "ENV_FAIL"}],
            claimed["fencing_token"],
            now=101.0 + index,
        )

    assert repo.list_devices()[0]["state"] == "QUARANTINE"
    assert repo.claim("h1", ttl=60, now=200.0) is None


def test_success_resets_env_failure_counter() -> None:
    repo = _ready()
    first = repo.enqueue("t1", ["a"], now=1.0)
    claimed = repo.claim("h1", ttl=60, now=2.0)
    assert claimed is not None
    repo.complete(
        first["id"],
        [{"case_name": "a", "status": "FAIL", "fail_type": "ENV_FAIL"}],
        claimed["fencing_token"],
        now=3.0,
    )

    second = repo.enqueue("t2", ["b"], now=4.0)
    claimed = repo.claim("h1", ttl=60, now=5.0)
    assert claimed is not None
    repo.complete(
        second["id"], [{"case_name": "b", "status": "PASS"}], claimed["fencing_token"], now=6.0
    )

    assert repo.list_devices()[0]["state"] == "IDLE"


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


def test_claim_targets_requested_device() -> None:
    repo = _ready(serial="A")
    repo.upsert_devices("h1", [{"serial": "B"}])
    repo.enqueue("t", ["a"], now=1.0)

    claimed = repo.claim("h1", ttl=60, device_id="h1:B", now=2.0)
    assert claimed is not None
    assert claimed["device_id"] == "h1:B"


def test_requested_device_busy_returns_none() -> None:
    repo = _ready()
    repo.enqueue("t1", ["a"], now=1.0)
    repo.enqueue("t2", ["b"], now=2.0)

    assert repo.claim("h1", ttl=60, device_id="h1:A", now=3.0) is not None
    assert repo.claim("h1", ttl=60, device_id="h1:A", now=4.0) is None


def test_concurrent_claim_same_device_only_once() -> None:
    """多个 worker 同时抢同一台设备，只能有一个成功。"""
    import threading

    repo = _ready()
    repo.enqueue("t1", ["a"], now=1.0)
    repo.enqueue("t2", ["b"], now=2.0)

    results: list[dict | None] = []
    threads = [
        threading.Thread(
            target=lambda: results.append(
                repo.claim("h1", ttl=60, device_id="h1:A", now=3.0)
            )
        )
        for _ in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    claimed = [r for r in results if r is not None]
    assert len(claimed) == 1


def test_concurrent_claim_on_two_devices_runs_in_parallel() -> None:
    import threading

    repo = _ready(serial="A")
    repo.upsert_devices("h1", [{"serial": "B"}])
    repo.enqueue("t1", ["a"], now=1.0)
    repo.enqueue("t2", ["b"], now=2.0)

    results: list[dict | None] = []
    targets = ["h1:A", "h1:B"]
    threads = [
        threading.Thread(
            target=lambda target=target: results.append(
                repo.claim("h1", ttl=60, device_id=target, now=3.0)
            )
        )
        for target in targets
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    claimed = [r for r in results if r is not None]
    assert len(claimed) == 2
    assert {c["device_id"] for c in claimed} == {"h1:A", "h1:B"}


def test_duplicate_report_is_ignored() -> None:
    """同一任务重复上报（超时重发）不应写第二条结果。"""
    repo = _ready()
    task = repo.enqueue("t", ["a"], now=1.0)
    claimed = repo.claim("h1", ttl=60, now=2.0)
    assert claimed is not None
    token = claimed["fencing_token"]

    repo.complete(task["id"], [{"case_name": "a", "status": "PASS"}], token, now=3.0)
    repo.complete(task["id"], [{"case_name": "a", "status": "PASS"}], token, now=4.0)

    assert len(repo.get_results(task["id"])) == 1
    assert repo.list_devices()[0]["state"] == "IDLE"
