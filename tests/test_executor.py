"""执行引擎测试（全部基于 FakeDriver，不需要真机）。"""

from __future__ import annotations

from pathlib import Path

from at.case import Step, load_case
from at.drivers.fake import FakeDriver
from at.executor import Executor
from at.types import FailType

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
CASE = EXAMPLES / "cases" / "login_smoke.yaml"

LOGIN_ELEMENTS = {"登录", "请输入手机号", "btn_login", "首页"}


def test_case_passes_on_full_element_set() -> None:
    driver = FakeDriver(elements=LOGIN_ELEMENTS)
    result = Executor(driver).run(load_case(CASE))

    assert result.passed, result.error
    assert result.fail_type is FailType.NONE
    assert driver.launched == ["com.demo.app"]
    assert "tap" in driver.actions()
    assert "screenshot:首页" in result.artifacts
    assert len(result.steps) == 7


def test_missing_element_fails_as_case_fail_with_evidence() -> None:
    driver = FakeDriver(elements={"登录"})
    result = Executor(driver).run(load_case(CASE))

    assert result.status == "FAIL"
    assert result.fail_type is FailType.CASE_FAIL
    assert "请输入手机号" in result.error
    # onFail 钩子 + 兜底取证都应留下产物
    assert "screenshot:fail" in result.artifacts
    assert "logcat" in result.artifacts
    assert "hierarchy" in result.artifacts
    # 失败步骤被记录，且后续步骤未执行
    assert result.steps[-1].status.value == "FAIL"


def test_variable_is_rendered_before_driver_call() -> None:
    driver = FakeDriver(elements=LOGIN_ELEMENTS)
    Executor(driver, variables={"phone": "13900000000"}).run(load_case(CASE))

    inputs = [call for call in driver.calls if call[0] == "input"]
    assert inputs, "应当有输入动作"
    assert inputs[0][3] == "13900000000"


def test_retry_recovers_transient_failure() -> None:
    class FlakyDriver(FakeDriver):
        def __init__(self) -> None:
            super().__init__(elements={"首页"})
            self.attempts = 0

        def wait_element(self, loc, timeout):  # type: ignore[override]
            self.attempts += 1
            if loc.value == "首页" and self.attempts < 2:
                from at.types import CaseFail

                raise CaseFail("首次未找到")
            super().wait_element(loc, timeout)

    case = load_case(CASE)
    step = Step.from_raw({"assert": {"text": "首页"}, "retry": {"times": 2, "interval": 0}})
    case.steps = [step]

    driver = FlakyDriver()
    result = Executor(driver, sleep=lambda _s: None).run(case)
    assert result.passed, result.error
