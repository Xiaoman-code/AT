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


def _write_case(tmp_path, body: str):
    path = tmp_path / "c.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_install_with_clear_data(tmp_path) -> None:
    path = _write_case(
        tmp_path,
        "name: t\n"
        "app:\n  package: com.demo.app\n  install: true\n  clearData: true\n  apk: demo.apk\n"
        "steps:\n  - launch: true\n",
    )
    driver = FakeDriver(elements=set())

    result = Executor(driver).run(load_case(path, apps={}))

    assert result.passed, result.error
    assert driver.installed == ["demo.apk"]
    assert ("install", "demo.apk", "com.demo.app", "True") in driver.calls
    assert ("clear_data", "com.demo.app") in driver.calls


def test_install_without_apk_is_env_fail(tmp_path) -> None:
    path = _write_case(
        tmp_path,
        "name: t\napp:\n  package: com.demo.app\n  install: true\n"
        "steps:\n  - launch: true\n",
    )
    driver = FakeDriver(elements=set())

    result = Executor(driver).run(load_case(path, apps={}))

    assert result.status == "FAIL"
    assert result.fail_type is FailType.ENV_FAIL
    assert "apk" in result.error


def test_tap_if_exists_taps_when_present(tmp_path) -> None:
    path = _write_case(
        tmp_path,
        "name: t\napp: {package: com.x}\n"
        "steps:\n  - launch: true\n  - tapIfExists: {text: '同意'}\n",
    )
    driver = FakeDriver(elements={"同意"})

    result = Executor(driver, sleep=lambda _s: None).run(load_case(path, apps={}))

    assert result.passed, result.error
    assert ("tap", "text", "同意") in driver.calls


def test_tap_if_exists_skips_when_absent(tmp_path) -> None:
    path = _write_case(
        tmp_path,
        "name: t\napp: {package: com.x}\n"
        "steps:\n  - launch: true\n  - tapIfExists: {text: '同意', timeout: 100}\n",
    )
    driver = FakeDriver(elements=set())

    result = Executor(driver, sleep=lambda _s: None).run(load_case(path, apps={}))

    assert result.passed, result.error
    assert not any(call[0] == "tap" for call in driver.calls)
