"""用例执行引擎。

职责：解析步骤 → 调用 Driver → 断言 → 失败取证 → 输出 CaseResult。
不感知设备从哪来，因此可用 FakeDriver 完全离线测试。
"""

from __future__ import annotations

import base64
import time
from typing import Any, Callable

from .case import LoadedCase, Step, locator_from, render
from .interfaces import Driver
from .types import (
    CaseError,
    CaseFail,
    CaseResult,
    EnvFail,
    FailType,
    Point,
    StepResult,
    StepStatus,
    StepTimeout,
)

DEFAULT_STEP_TIMEOUT_MS = 10_000.0


class Executor:
    """单设备上的用例执行器。

    ``sleep`` 可注入，便于单测里跳过真实等待。
    """

    def __init__(
        self,
        driver: Driver,
        variables: dict[str, Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.driver = driver
        self.variables = dict(variables or {})
        self._sleep = sleep

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------
    def run(self, case: LoadedCase) -> CaseResult:
        started = time.monotonic()
        merged = {**case.spec.vars, **self.variables}
        results: list[StepResult] = []
        artifacts: dict[str, str] = {}
        status, fail_type, error = "PASS", FailType.NONE, ""

        try:
            self._prepare(case)
            for index, step in enumerate(case.steps):
                if case.timeout_s and time.monotonic() - started > case.timeout_s:
                    raise StepTimeout(f"用例超时（>{case.timeout_s:.0f}s）")
                try:
                    results.append(self._run_step(index, step, case, merged, artifacts))
                except (CaseFail, CaseError, EnvFail, StepTimeout) as exc:
                    results.append(
                        StepResult(index, step.action, StepStatus.FAIL, error=str(exc))
                    )
                    if step.continue_on_fail:
                        continue
                    raise
        except (CaseFail, CaseError) as exc:
            status, fail_type, error = "FAIL", FailType.CASE_FAIL, str(exc)
        except StepTimeout as exc:
            status, fail_type, error = "FAIL", FailType.TIMEOUT, str(exc)
        except (EnvFail, OSError) as exc:
            status, fail_type, error = "FAIL", FailType.ENV_FAIL, str(exc)

        if status == "FAIL":
            self._handle_failure(case, merged, artifacts)

        return CaseResult(
            case_name=case.name,
            status=status,
            fail_type=fail_type,
            duration_ms=int((time.monotonic() - started) * 1000),
            steps=results,
            artifacts=artifacts,
            error=error,
        )

    # ------------------------------------------------------------------
    # 步骤执行
    # ------------------------------------------------------------------
    def _run_step(
        self,
        index: int,
        step: Step,
        case: LoadedCase,
        variables: dict[str, Any],
        artifacts: dict[str, str],
    ) -> StepResult:
        started = time.monotonic()
        params = render(step.params, variables)
        timeout = (step.timeout_ms or DEFAULT_STEP_TIMEOUT_MS) / 1000.0

        handler = getattr(self, f"_do_{step.action}", None)
        if handler is None:
            raise CaseError(f"不支持的动作: {step.action}")

        times, interval = step.retry
        attempt = 0
        while True:
            try:
                handler(case, params, timeout, artifacts)
                break
            except (CaseFail, CaseError, StepTimeout):
                if attempt >= times:
                    raise
                attempt += 1
                if interval:
                    self._sleep(interval)

        return StepResult(
            index=index,
            action=step.action,
            status=StepStatus.PASS,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def _prepare(self, case: LoadedCase) -> None:
        app = case.spec.app
        if not app.install:
            return
        if not app.apk:
            raise EnvFail("用例声明 install: true 但未提供 apk 路径（app.apk 或 apps.yaml）")
        self.driver.install(app.apk, app.package or "", app.clear_data)

    # ------------------------------------------------------------------
    # 动作处理器：方法名 _do_<action>
    # ------------------------------------------------------------------
    def _do_launch(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        self.driver.launch(case.spec.app.package)

    def _do_stop(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        self.driver.stop(case.spec.app.package)

    def _do_tap(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        loc = locator_from(params)
        self.driver.wait_element(loc, timeout)
        self.driver.tap(loc)

    def _do_tapIfExists(
        self, case: LoadedCase, params: dict, timeout: float, artifacts: dict
    ) -> None:
        """元素出现就点，没出现就跳过。用于权限弹窗、隐私协议这类不确定是否出现的浮层。"""
        loc = locator_from(params)
        try:
            self.driver.wait_element(loc, timeout)
        except CaseFail:
            return
        self.driver.tap(loc)

    def _do_input(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        loc = locator_from(params)
        self.driver.wait_element(loc, timeout)
        self.driver.input(loc, str(params.get("value", "")))

    def _do_wait(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        self.driver.wait_element(locator_from(params), timeout)

    def _do_assert(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        self.driver.wait_element(locator_from(params), timeout)

    def _do_swipe(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        start = params.get("from") or {}
        end = params.get("to") or {}
        try:
            from_pt = Point(int(start["x"]), int(start["y"]))
            to_pt = Point(int(end["x"]), int(end["y"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise CaseError(f"swipe 需要 from/to 坐标: {params!r}") from exc
        self.driver.swipe(from_pt, to_pt)

    def _do_back(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        self.driver.back()

    def _do_screenshot(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        name = str(params.get("value") or "screenshot")
        self._save(artifacts, f"screenshot:{name}", self.driver.screenshot())

    def _do_logcat(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        lines = int(params.get("value") or params.get("lines") or 200)
        artifacts["logcat"] = self.driver.logcat(lines).strip()

    def _do_recordVideo(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        recorder = self.driver.start_record()
        self._save(artifacts, "video", self.driver.stop_record(recorder))

    def _do_sleep(self, case: LoadedCase, params: dict, timeout: float, artifacts: dict) -> None:
        self._sleep(float(params.get("value") or 1))

    # ------------------------------------------------------------------
    # 失败处理与取证
    # ------------------------------------------------------------------
    def _handle_failure(
        self, case: LoadedCase, variables: dict[str, Any], artifacts: dict[str, str]
    ) -> None:
        for index, step in enumerate(case.on_fail):
            try:
                self._run_step(10_000 + index, step, case, variables, artifacts)
            except Exception:  # noqa: BLE001 - 取证钩子失败不能掩盖原始失败
                continue
        self._collect_evidence(artifacts)

    def _collect_evidence(self, artifacts: dict[str, str]) -> None:
        """兜底取证：截图 + 控件树 + logcat，任一失败都不影响主流程。"""
        if "screenshot:fail" not in artifacts:
            try:
                self._save(artifacts, "screenshot:fail", self.driver.screenshot())
            except Exception:  # noqa: BLE001
                pass
        if "hierarchy" not in artifacts:
            try:
                artifacts["hierarchy"] = self.driver.dump_hierarchy()[:200_000]
            except Exception:  # noqa: BLE001
                pass
        if "logcat" not in artifacts:
            try:
                artifacts["logcat"] = self.driver.logcat(200).strip()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _save(artifacts: dict[str, str], key: str, data: bytes) -> None:
        artifacts[key] = "base64:" + base64.b64encode(data).decode("ascii")
