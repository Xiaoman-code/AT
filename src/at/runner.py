"""任务执行器。

两种实现：
- :class:`InlineRunner`  同进程执行，单测与调试用
- :class:`ProcessRunner` 每个任务一个独立子进程，设备卡死不会拖垮 Agent

子进程用 ``multiprocessing`` 的 spawn 上下文，Windows 与 Linux 行为一致。
"""

from __future__ import annotations

import multiprocessing as mp
import traceback
from typing import Any, Protocol

from .case import load_apps, load_case
from .executor import Executor
from .interfaces import Driver


class TaskRunner(Protocol):
    def run(self, payload: dict[str, Any], timeout: float | None = None) -> list[dict[str, Any]]: ...


def build_driver(kind: str, options: dict[str, Any]) -> Driver:
    if kind == "fake":
        from .drivers.fake import FakeDriver

        return FakeDriver(elements=set(options.get("elements") or []))
    if kind == "u2":
        from .drivers.u2 import U2Driver

        return U2Driver(serial=str(options["serial"]))
    raise ValueError(f"未知驱动类型: {kind}")


def execute_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """执行一个任务里的所有用例，返回结果字典列表。"""
    apps = load_apps(payload.get("apps_file"))
    driver = build_driver(payload.get("driver", "fake"), payload.get("driver_options") or {})
    results: list[dict[str, Any]] = []
    for case_path in payload.get("case_paths", []):
        case = load_case(case_path, apps=apps)
        result = Executor(driver, variables=payload.get("vars") or {}).run(case)
        results.append(result.to_dict())
    return results


def _fail(case_name: str, message: str) -> list[dict[str, Any]]:
    return [
        {
            "case_name": case_name,
            "status": "FAIL",
            "fail_type": "ENV_FAIL",
            "error": message,
        }
    ]


def _child_entry(payload: dict[str, Any], queue: Any) -> None:  # pragma: no cover - 子进程内
    try:
        queue.put(execute_payload(payload))
    except Exception as exc:  # noqa: BLE001
        queue.put(
            _fail(
                str(payload.get("name", "")),
                f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}",
            )
        )


class InlineRunner:
    """同进程执行。"""

    def run(self, payload: dict[str, Any], timeout: float | None = None) -> list[dict[str, Any]]:
        return execute_payload(payload)


class ProcessRunner:
    """每任务独立子进程执行。"""

    def __init__(self, context: str = "spawn") -> None:
        self._ctx = mp.get_context(context)

    def run(self, payload: dict[str, Any], timeout: float | None = None) -> list[dict[str, Any]]:
        queue = self._ctx.Queue()
        proc = self._ctx.Process(target=_child_entry, args=(payload, queue), daemon=True)
        proc.start()
        proc.join(timeout)

        if proc.is_alive():
            proc.terminate()
            proc.join(5)
            return _fail(str(payload.get("name", "")), f"子进程超时（>{timeout}s）")

        try:
            return queue.get(timeout=5)
        except Exception:  # noqa: BLE001 - 队列为空说明子进程异常退出
            return _fail(
                str(payload.get("name", "")),
                f"子进程异常退出 code={proc.exitcode}",
            )
