"""任务执行器。

两种实现：
- :class:`InlineRunner`  同进程执行，单测与调试用
- :class:`ProcessRunner` 每个任务一个独立子进程，设备卡死不会拖垮 Agent

子进程用 ``multiprocessing`` 的 spawn 上下文，Windows 与 Linux 行为一致。
"""

from __future__ import annotations

import json
import multiprocessing as mp
import shutil
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Protocol

from .case import load_apps, load_case
from .executor import Executor
from .interfaces import Driver


class TaskRunner(Protocol):
    def run(
        self,
        payload: dict[str, Any],
        timeout: float | None = None,
        cancel_event: Any | None = None,
    ) -> list[dict[str, Any]]: ...


def build_driver(kind: str, options: dict[str, Any]) -> Driver:
    if kind == "fake":
        from .drivers.fake import FakeDriver

        size = int(options.get("screenshot_bytes") or 0)
        shot = b"\x00" * size if size else b"fake-png"
        return FakeDriver(
            elements=set(options.get("elements") or []), screenshot_bytes=shot
        )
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


def _child_entry(payload: dict[str, Any], out_path: str) -> None:  # pragma: no cover - 子进程内
    """子进程入口：结果写文件，不走 Queue。

    用 Queue 传大结果会死锁：子进程 put 时管道写满会阻塞，
    而父进程正 join 等子进程退出，双方互等。真机截图 base64 轻松超过管道缓冲。
    """
    try:
        result = execute_payload(payload)
    except Exception as exc:  # noqa: BLE001
        result = _fail(
            str(payload.get("name", "")),
            f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}",
        )
    Path(out_path).write_text(
        json.dumps(result, ensure_ascii=False), encoding="utf-8"
    )


class InlineRunner:
    """同进程执行。"""

    def run(
        self,
        payload: dict[str, Any],
        timeout: float | None = None,
        cancel_event: Any | None = None,
    ) -> list[dict[str, Any]]:
        return execute_payload(payload)


class ProcessRunner:
    """每任务独立子进程执行。"""

    def __init__(self, context: str = "spawn") -> None:
        self._ctx = mp.get_context(context)

    def run(
        self,
        payload: dict[str, Any],
        timeout: float | None = None,
        cancel_event: Any | None = None,
    ) -> list[dict[str, Any]]:
        workdir = Path(tempfile.mkdtemp(prefix="at-run-"))
        out_path = workdir / "result.json"
        proc = self._ctx.Process(
            target=_child_entry, args=(payload, str(out_path)), daemon=True
        )
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            proc.start()
            while proc.is_alive():
                # 租约丢失：立即终止，结果已经不属于本 Agent
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    proc.join(5)
                    return []
                if deadline is not None and time.monotonic() > deadline:
                    proc.terminate()
                    proc.join(5)
                    return _fail(str(payload.get("name", "")), f"子进程超时（>{timeout}s）")
                proc.join(0.2)

            if out_path.exists():
                return json.loads(out_path.read_text(encoding="utf-8"))

            return _fail(
                str(payload.get("name", "")),
                f"子进程异常退出 code={proc.exitcode}",
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
