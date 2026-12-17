"""平台核心数据类型与异常。

这些类型是 Server 与 Agent 之间的公共语言，不依赖 FastAPI / uiautomator2。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DeviceState(str, Enum):
    OFFLINE = "OFFLINE"
    IDLE = "IDLE"
    BUSY = "BUSY"
    RELEASING = "RELEASING"
    QUARANTINE = "QUARANTINE"


class FailType(str, Enum):
    NONE = "NONE"
    CASE_FAIL = "CASE_FAIL"
    ENV_FAIL = "ENV_FAIL"
    TIMEOUT = "TIMEOUT"
    FLAKY_SUSPECT = "FLAKY_SUSPECT"


class StepStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    SKIP = "SKIP"


# --------------------------------------------------------------------------
# 异常
# --------------------------------------------------------------------------
class ATError(Exception):
    """平台异常基类。"""


class CaseFail(ATError):
    """用例自身失败：断言不通过、元素找不到、业务逻辑不符。"""


class EnvFail(ATError):
    """环境失败：安装失败、设备掉线、启动超时。"""


class StepTimeout(ATError):
    """步骤超时。"""


class LeaseLost(ATError):
    """租约已失效：设备被回收或转给了别的任务。

    通过 fencing_token 识别——旧 Agent 在租约过期后恢复连接时，
    它的 token 已经落后，任何上报都必须被拒绝。
    """


class CaseError(ATError):
    """用例定义非法（YAML 结构错误）。"""


# --------------------------------------------------------------------------
# 基础值对象
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Locator:
    """元素定位符。``by`` 取值：id / text / accessibility_id / xpath / image。"""

    by: str
    value: str

    def __str__(self) -> str:  # pragma: no cover - 仅用于日志
        return f"{self.by}={self.value}"


@dataclass(frozen=True)
class Point:
    x: int
    y: int


@dataclass
class DeviceInfo:
    id: str
    host_id: str
    serial: str
    platform: str = "android"
    model: str = ""
    os_ver: str = ""
    labels: dict[str, str] = field(default_factory=dict)
    state: DeviceState = DeviceState.OFFLINE

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "host_id": self.host_id,
            "serial": self.serial,
            "platform": self.platform,
            "model": self.model,
            "os_ver": self.os_ver,
            "labels": dict(self.labels),
            "state": self.state.value,
        }


@dataclass
class DeviceSelector:
    """调度时的设备筛选条件。"""

    labels: dict[str, str] = field(default_factory=dict)
    platform: str = "android"
    device_id: str | None = None


@dataclass
class Lease:
    device_id: str
    task_id: str
    expire_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "task_id": self.task_id,
            "expire_at": self.expire_at,
        }


# --------------------------------------------------------------------------
# 执行结果
# --------------------------------------------------------------------------
@dataclass
class StepResult:
    index: int
    action: str
    status: StepStatus
    duration_ms: int = 0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "action": self.action,
            "status": self.status.value,
            "duration_ms": self.duration_ms,
            "error": self.error,
        }


@dataclass
class CaseResult:
    case_name: str
    status: str  # PASS / FAIL
    fail_type: FailType = FailType.NONE
    duration_ms: int = 0
    steps: list[StepResult] = field(default_factory=list)
    artifacts: dict[str, str] = field(default_factory=dict)
    error: str = ""

    @property
    def passed(self) -> bool:
        return self.status == "PASS"

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_name": self.case_name,
            "status": self.status,
            "fail_type": self.fail_type.value,
            "duration_ms": self.duration_ms,
            "steps": [s.to_dict() for s in self.steps],
            "artifacts": dict(self.artifacts),
            "error": self.error,
        }
