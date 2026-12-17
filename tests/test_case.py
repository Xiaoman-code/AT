"""YAML 用例解析测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from at.case import (
    AppEntry,
    Step,
    load_apps,
    load_case,
    load_suite,
    locator_from,
    render,
)
from at.types import CaseError

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def test_load_example_case() -> None:
    case = load_case(EXAMPLES / "cases" / "login_smoke.yaml")

    assert case.name == "登录主流程"
    assert case.spec.app.package == "com.demo.app"
    assert case.spec.app.install is False
    assert case.spec.app.clear_data is False  # clearData 别名生效
    assert case.spec.tags == ["smoke", "P0"]
    assert case.timeout_s == 120.0
    assert [s.action for s in case.steps] == [
        "launch",
        "tap",
        "wait",
        "input",
        "tap",
        "assert",
        "screenshot",
    ]
    assert [s.action for s in case.on_fail] == ["screenshot", "logcat"]


def test_selector_from_device_block() -> None:
    case = load_case(EXAMPLES / "cases" / "login_smoke.yaml")
    selector = case.selector
    assert selector.platform == "android"
    assert selector.labels == {"os": ">=12"}


def test_step_params_and_timeout() -> None:
    step = Step.from_raw({"wait": {"text": "请输入手机号", "timeout": 8000}})
    assert step.action == "wait"
    assert step.params["text"] == "请输入手机号"
    assert step.timeout_ms == 8000
    assert locator_from(step.params).value == "请输入手机号"


def test_step_requires_single_action() -> None:
    with pytest.raises(CaseError):
        Step.from_raw({"tap": {"text": "a"}, "wait": {"text": "b"}})


def test_render_variables() -> None:
    assert render("${phone}", {"phone": "138"}) == "138"
    assert render("tel=${phone}", {"phone": "138"}) == "tel=138"
    assert render({"a": ["${phone}"]}, {"phone": "1"}) == {"a": ["1"]}


def test_render_keeps_native_type() -> None:
    assert render("${n}", {"n": 3}) == 3


def test_missing_variable_raises() -> None:
    with pytest.raises(CaseError):
        render("${nope}", {})


def test_load_suite() -> None:
    suite = load_suite(EXAMPLES / "suites" / "smoke.yaml")
    assert suite.name == "smoke"
    assert suite.parallelism == 1
    assert len(suite.cases) == 1
    assert suite.cases[0].name == "login_smoke.yaml"


# ---------------------------------------------------------------------------
# 应用注册表
# ---------------------------------------------------------------------------
APPS = {"demo": AppEntry(package="com.demo.app", apk="build/demo.apk")}


def test_app_name_resolved_from_registry() -> None:
    case = load_case(EXAMPLES / "cases" / "login_smoke.yaml", apps=APPS)
    assert case.spec.app.name == "demo"
    assert case.spec.app.package == "com.demo.app"
    assert case.spec.app.apk == "build/demo.apk"


def test_unknown_app_name_raises() -> None:
    with pytest.raises(CaseError, match="未在 apps.yaml 注册"):
        load_case(EXAMPLES / "cases" / "login_smoke.yaml", apps={})


def test_explicit_package_overrides_registry(tmp_path: Path) -> None:
    case_file = tmp_path / "c.yaml"
    case_file.write_text(
        "name: t\napp:\n  name: demo\n  package: com.override.app\nsteps:\n  - launch: true\n",
        encoding="utf-8",
    )
    case = load_case(case_file, apps=APPS)
    assert case.spec.app.package == "com.override.app"


def test_case_without_app_raises(tmp_path: Path) -> None:
    case_file = tmp_path / "c.yaml"
    case_file.write_text("name: t\napp: {}\nsteps:\n  - launch: true\n", encoding="utf-8")
    with pytest.raises(CaseError, match="未指定 app.package 或 app.name"):
        load_case(case_file, apps=APPS)


def test_load_apps_from_file(tmp_path: Path) -> None:
    apps_file = tmp_path / "apps.yaml"
    apps_file.write_text(
        "apps:\n  foo:\n    package: com.foo\n    version: '1.2.3'\n", encoding="utf-8"
    )
    apps = load_apps(apps_file)
    assert apps["foo"].package == "com.foo"
    assert apps["foo"].version == "1.2.3"
