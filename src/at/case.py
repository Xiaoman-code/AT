"""YAML 用例模型与加载。

用例是平台的核心资产，结构见 docs/specs 第 6 章。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .types import CaseError, DeviceSelector, Locator

_VAR = re.compile(r"\$\{([A-Za-z0-9_.]+)\}")

# YAML 里的定位符键 -> 平台内统一的 by 值
_LOCATOR_KEYS: dict[str, str] = {
    "id": "id",
    "text": "text",
    "accessibilityId": "accessibility_id",
    "accessibility_id": "accessibility_id",
    "xpath": "xpath",
    "image": "image",
}


class AppSpec(BaseModel):
    """被测应用信息。

    两种写法：
    - ``app: {name: demo}``          引用 ``apps.yaml`` 注册表（推荐）
    - ``app: {package: com.x.y}``    直接写包名（覆盖注册表）
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    name: str | None = None
    package: str | None = None
    install: bool = False
    clear_data: bool = Field(default=False, validation_alias="clearData")
    apk: str | None = None


class AppEntry(BaseModel):
    """``apps.yaml`` 里的一条应用定义。"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    package: str
    apk: str | None = None
    version: str | None = None


class CaseSpec(BaseModel):
    """用例原始结构（与 YAML 一一对应）。"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    name: str
    description: str = ""
    app: AppSpec
    vars: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    timeout: float | None = None  # 毫秒
    device: dict[str, Any] = Field(default_factory=dict)
    steps: list[dict[str, Any]]
    hooks: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)

    @property
    def selector(self) -> DeviceSelector:
        return DeviceSelector(
            labels={str(k): str(v) for k, v in (self.device.get("labels") or {}).items()},
            platform=str(self.device.get("platform", "android")),
            device_id=self.device.get("id"),
        )


class Step:
    """单条 YAML 步骤。

    一个步骤形如 ``{tap: {text: 登录}}``：恰好一个动作键，外加可选的
    ``timeout`` / ``retry`` / ``continueOnFail`` 控制键。
    """

    CONTROL_KEYS = frozenset({"timeout", "retry", "continueOnFail", "description"})

    def __init__(self, action: str, params: dict[str, Any], options: dict[str, Any]) -> None:
        self.action = action
        self.params = params
        self.options = options

    @property
    def timeout_ms(self) -> float | None:
        raw = self.params.get("timeout", self.options.get("timeout"))
        return float(raw) if raw is not None else None

    @property
    def retry(self) -> tuple[int, float]:
        raw = self.options.get("retry") or {}
        if isinstance(raw, int):
            return raw, 0.0
        times = int(raw.get("times", 0))
        interval = float(raw.get("interval", 0)) / 1000.0
        return times, interval

    @property
    def continue_on_fail(self) -> bool:
        return bool(self.options.get("continueOnFail", False))

    @classmethod
    def from_raw(cls, raw: Any) -> "Step":
        if not isinstance(raw, dict) or not raw:
            raise CaseError(f"非法步骤: {raw!r}")
        options = {k: v for k, v in raw.items() if k in cls.CONTROL_KEYS}
        actions = {k: v for k, v in raw.items() if k not in cls.CONTROL_KEYS}
        if len(actions) != 1:
            raise CaseError(f"步骤必须且只能有一个动作: {raw!r}")
        action, value = next(iter(actions.items()))
        if value is True or value is None:
            params: dict[str, Any] = {}
        elif isinstance(value, dict):
            params = dict(value)
        else:
            params = {"value": value}
        return cls(action=str(action), params=params, options=options)

    def __repr__(self) -> str:  # pragma: no cover - 仅用于调试
        return f"Step({self.action}, {self.params!r})"


@dataclass
class LoadedCase:
    """加载后的用例：原始 spec + 解析好的步骤与钩子。"""

    spec: CaseSpec
    path: Path
    steps: list[Step]
    hooks: dict[str, list[Step]] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def timeout_s(self) -> float | None:
        return self.spec.timeout / 1000.0 if self.spec.timeout else None

    @property
    def selector(self) -> DeviceSelector:
        return self.spec.selector

    @property
    def on_fail(self) -> list[Step]:
        return self.hooks.get("onFail", [])


@dataclass
class Suite:
    """用例集合：调度与报告的最小单元。"""

    name: str
    path: Path
    cases: list[Path]
    parallelism: int = 1
    device: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------
# 加载
# --------------------------------------------------------------------------
DEFAULT_APPS_FILE = "apps.yaml"


def load_apps(path: str | Path | None = None) -> dict[str, AppEntry]:
    """读取应用注册表。

    路径优先级：显式参数 > ``AT_APPS_FILE`` 环境变量 > 当前目录 ``apps.yaml``。
    文件不存在时返回空表，不影响只用 ``app.package`` 的用例。
    """
    p = Path(path or os.environ.get("AT_APPS_FILE", DEFAULT_APPS_FILE))
    if not p.exists():
        return {}
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise CaseError(f"apps 文件根节点必须是映射: {p}")
    entries = raw.get("apps") or {}
    if not isinstance(entries, dict):
        raise CaseError(f"apps 字段必须是映射: {p}")

    result: dict[str, AppEntry] = {}
    for name, entry in entries.items():
        if not isinstance(entry, dict):
            raise CaseError(f"应用定义必须是映射: {name}")
        try:
            result[str(name)] = AppEntry.model_validate(entry)
        except Exception as exc:
            raise CaseError(f"应用定义非法 {name}: {exc}") from exc
    return result


def _resolve_app(
    spec: CaseSpec, apps: dict[str, AppEntry] | None, path: Path
) -> None:
    """把 ``app.name`` 解析成 package / apk；显式字段优先。"""
    app = spec.app
    if app.name:
        entry = (apps or {}).get(app.name)
        if entry is None:
            raise CaseError(f"未在 apps.yaml 注册的应用: {app.name}（用例 {path}）")
        app.package = app.package or entry.package
        app.apk = app.apk or entry.apk
    if not app.package:
        raise CaseError(f"用例未指定 app.package 或 app.name: {path}")


def load_case(
    path: str | Path, apps: dict[str, AppEntry] | None = None
) -> LoadedCase:
    p = Path(path)
    if not p.exists():
        raise CaseError(f"用例不存在: {p}")
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise CaseError(f"用例根节点必须是映射: {p}")
    try:
        spec = CaseSpec.model_validate(raw)
    except Exception as exc:  # pydantic.ValidationError 转成平台异常
        raise CaseError(f"用例结构非法 {p}: {exc}") from exc
    _resolve_app(spec, load_apps() if apps is None else apps, p)
    steps = [Step.from_raw(s) for s in spec.steps]
    hooks = {name: [Step.from_raw(s) for s in items] for name, items in spec.hooks.items()}
    return LoadedCase(spec=spec, path=p, steps=steps, hooks=hooks)


def load_suite(path: str | Path) -> Suite:
    p = Path(path)
    if not p.exists():
        raise CaseError(f"suite 不存在: {p}")
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise CaseError(f"suite 根节点必须是映射: {p}")
    entries = raw.get("cases") or []
    cases = [(p.parent / str(item)).resolve() for item in entries]
    return Suite(
        name=str(raw.get("name", p.stem)),
        path=p,
        cases=cases,
        parallelism=int(raw.get("parallelism", 1)),
        device=dict(raw.get("device") or {}),
    )


# --------------------------------------------------------------------------
# 变量渲染
# --------------------------------------------------------------------------
def render(value: Any, variables: dict[str, Any]) -> Any:
    """递归替换 ``${var}`` / ``${ENV.NAME}``。

    整串就是一个变量时保留原始类型（数字、布尔等）。
    """
    if isinstance(value, str):
        return _render_str(value, variables)
    if isinstance(value, list):
        return [render(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: render(item, variables) for key, item in value.items()}
    return value


def _render_str(text: str, variables: dict[str, Any]) -> Any:
    whole = _VAR.fullmatch(text)
    if whole:
        return _lookup(whole.group(1), variables)
    return _VAR.sub(lambda m: str(_lookup(m.group(1), variables)), text)


def _lookup(name: str, variables: dict[str, Any]) -> Any:
    if name.startswith("ENV."):
        key = name[4:]
        if key not in os.environ:
            raise CaseError(f"环境变量未设置: {key}")
        return os.environ[key]
    if name not in variables:
        raise CaseError(f"变量未定义: {name}")
    return variables[name]


# --------------------------------------------------------------------------
# 定位符
# --------------------------------------------------------------------------
def locator_from(params: dict[str, Any]) -> Locator:
    """从步骤参数里取出定位符，优先级见 _LOCATOR_KEYS 顺序。"""
    for key, by in _LOCATOR_KEYS.items():
        if params.get(key) is not None:
            return Locator(by=by, value=str(params[key]))
    raise CaseError(f"缺少定位符: {params!r}")
