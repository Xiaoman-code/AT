"""用例静态校验测试。"""

from __future__ import annotations

from pathlib import Path

from at.case import load_case
from at.case_lint import lint_case

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "c.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_examples_are_clean() -> None:
    for name in ("login_smoke.yaml", "app_launch.yaml", "parallel_probe.yaml"):
        case = load_case(EXAMPLES / "cases" / name)
        assert lint_case(case) == [], f"{name} 应当通过校验"


def test_unknown_action_detected(tmp_path: Path) -> None:
    path = _write(tmp_path, "name: t\napp: {package: com.x}\nsteps:\n  - fly: true\n")
    problems = lint_case(load_case(path, apps={}))
    assert any("未知动作" in p for p in problems)


def test_tap_without_locator_detected(tmp_path: Path) -> None:
    path = _write(tmp_path, "name: t\napp: {package: com.x}\nsteps:\n  - tap: {}\n")
    problems = lint_case(load_case(path, apps={}))
    assert any("缺少定位符" in p for p in problems)


def test_input_without_value_detected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "name: t\napp: {package: com.x}\nsteps:\n  - input: {text: 手机号}\n",
    )
    problems = lint_case(load_case(path, apps={}))
    assert any("input 缺少 value" in p for p in problems)


def test_swipe_without_coords_detected(tmp_path: Path) -> None:
    path = _write(tmp_path, "name: t\napp: {package: com.x}\nsteps:\n  - swipe: true\n")
    problems = lint_case(load_case(path, apps={}))
    assert any("swipe 需要" in p for p in problems)


def test_sleep_requires_positive_seconds(tmp_path: Path) -> None:
    path = _write(tmp_path, "name: t\napp: {package: com.x}\nsteps:\n  - sleep: 0\n")
    problems = lint_case(load_case(path, apps={}))
    assert any("sleep 需要正数秒" in p for p in problems)


def test_unsupported_hook_is_reported(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "name: t\n"
        "app: {package: com.x}\n"
        "steps:\n  - launch: true\n"
        "hooks:\n  onStart:\n    - launch: true\n",
    )
    problems = lint_case(load_case(path, apps={}))
    assert any("onStart" in p and "尚未实现" in p for p in problems)


def test_empty_steps_reported(tmp_path: Path) -> None:
    path = _write(tmp_path, "name: t\napp: {package: com.x}\nsteps: []\n")
    problems = lint_case(load_case(path, apps={}))
    assert any("steps 为空" in p for p in problems)
