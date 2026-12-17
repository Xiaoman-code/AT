"""执行器测试：子进程隔离。"""

from __future__ import annotations

from pathlib import Path

from at.runner import InlineRunner, ProcessRunner

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
CASE = str(EXAMPLES / "cases" / "app_launch.yaml")
ELEMENTS: list[str] = []


def _payload() -> dict:
    return {
        "name": "launch",
        "case_paths": [CASE],
        "vars": {},
        "driver": "fake",
        "driver_options": {"elements": ELEMENTS},
    }


def test_inline_runner_executes() -> None:
    results = InlineRunner().run(_payload())
    assert results[0]["status"] == "PASS"


def test_process_runner_executes_in_child_process() -> None:
    results = ProcessRunner().run(_payload(), timeout=120)
    assert len(results) == 1
    assert results[0]["status"] == "PASS", results[0].get("error")


def test_process_runner_reports_failure_for_bad_case_path() -> None:
    payload = _payload()
    payload["case_paths"] = ["examples/cases/does_not_exist.yaml"]

    results = ProcessRunner().run(payload, timeout=120)
    assert results[0]["status"] == "FAIL"
    assert results[0]["fail_type"] == "ENV_FAIL"


def test_process_runner_survives_large_artifacts() -> None:
    """回归：结果用 Queue 传递时，超过管道缓冲会死锁（真机截图必然超）。"""
    payload = _payload()
    payload["driver_options"]["screenshot_bytes"] = 200_000

    results = ProcessRunner().run(payload, timeout=120)

    assert results[0]["status"] == "PASS", results[0].get("error")
    assert len(results[0]["artifacts"]["screenshot:启动页"]) > 200_000
