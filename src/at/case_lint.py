"""用例静态校验（lint）。

设备上跑一条用例要几十秒，能提前发现的问题不该留到运行时才炸。
"""

from __future__ import annotations

from typing import Iterable

from .case import LoadedCase, locator_from
from .types import CaseError

ACTIONS = frozenset(
    {
        "launch",
        "stop",
        "tap",
        "tapIfExists",
        "input",
        "wait",
        "assert",
        "swipe",
        "back",
        "screenshot",
        "logcat",
        "recordVideo",
        "sleep",
    }
)

# 需要定位符的动作
LOCATOR_ACTIONS = frozenset({"tap", "tapIfExists", "input", "wait", "assert"})

KNOWN_HOOKS = frozenset({"onStart", "onFail", "onFinish"})
SUPPORTED_HOOKS = frozenset({"onFail"})


def _check_steps(label: str, steps: list, problems: list[str]) -> None:
    for index, step in enumerate(steps):
        where = f"{label}第 {index + 1} 步"

        if step.action not in ACTIONS:
            problems.append(f"{where}: 未知动作 {step.action!r}")
            continue

        if step.action in LOCATOR_ACTIONS:
            try:
                locator_from(step.params)
            except CaseError as exc:
                problems.append(f"{where}: {exc}")

        if step.action == "input" and "value" not in step.params:
            problems.append(f"{where}: input 缺少 value")

        if step.action == "swipe" and not (
            step.params.get("from") and step.params.get("to")
        ):
            problems.append(f"{where}: swipe 需要 from / to 坐标")

        if step.action == "sleep":
            value = step.params.get("value")
            if not isinstance(value, (int, float)) or value <= 0:
                problems.append(f"{where}: sleep 需要正数秒")


def lint_case(case: LoadedCase) -> list[str]:
    """返回问题列表，空列表表示通过。"""
    problems: list[str] = []

    if not case.spec.steps:
        problems.append("steps 为空，用例不会做任何事")

    _check_steps("主流程", case.steps, problems)

    for name, steps in case.hooks.items():
        if name not in KNOWN_HOOKS:
            problems.append(f"未知钩子 {name}，会被忽略")
        elif name not in SUPPORTED_HOOKS:
            problems.append(f"钩子 {name} 尚未实现，会被忽略")
        _check_steps(f"钩子 {name} ", steps, problems)

    return problems


def lint_cases(cases: Iterable[LoadedCase]) -> dict[str, list[str]]:
    return {str(case.path): lint_case(case) for case in cases}
