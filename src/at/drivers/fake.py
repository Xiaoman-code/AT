"""内存假驱动。

用途：
1. 执行引擎单测（不依赖真机、不依赖 uiautomator2）
2. 平台本地联调，验证 YAML → 执行 → 报告的完整链路
"""

from __future__ import annotations

from typing import Iterable

from ..types import CaseFail, Locator, Point


class FakeDriver:
    """把设备抽象成「一组已知元素」。

    ``elements`` 里放元素的值（text 或 id），命中即视为存在。
    """

    def __init__(
        self,
        elements: Iterable[str] | None = None,
        screenshot_bytes: bytes = b"fake-png",
        logcat_text: str = "fake-logcat",
        hierarchy: str = "<hierarchy/>",
    ) -> None:
        self.elements = set(elements or [])
        self.screenshot_bytes = screenshot_bytes
        self.logcat_text = logcat_text
        self.hierarchy = hierarchy
        self.calls: list[tuple[str, ...]] = []
        self.launched: list[str] = []
        self.installed: list[str] = []
        self.recording = False

    def _log(self, *parts: str) -> None:
        self.calls.append(tuple(parts))

    # -- 生命周期 -------------------------------------------------------
    def install(self, apk_path: str, package: str = "", clear_data: bool = False) -> None:
        self._log("install", apk_path, package, str(clear_data))
        self.installed.append(apk_path)
        if clear_data:
            self._log("clear_data", package)

    def launch(self, package: str) -> None:
        self._log("launch", package)
        self.launched.append(package)

    def stop(self, package: str) -> None:
        self._log("stop", package)

    # -- 元素 -----------------------------------------------------------
    def exists(self, loc: Locator) -> bool:
        self._log("exists", loc.by, loc.value)
        return loc.value in self.elements

    def wait_element(self, loc: Locator, timeout: float) -> None:
        self._log("wait_element", loc.by, loc.value, f"{timeout:g}")
        if not self.exists(loc):
            raise CaseFail(f"元素未找到: {loc}")

    def tap(self, loc: Locator) -> None:
        self._log("tap", loc.by, loc.value)
        if loc.value not in self.elements:
            raise CaseFail(f"无法点击不存在的元素: {loc}")

    def input(self, loc: Locator, text: str) -> None:
        self._log("input", loc.by, loc.value, text)

    def swipe(self, start: Point, end: Point, duration: float = 0.3) -> None:
        self._log("swipe", f"{start.x},{start.y}", f"{end.x},{end.y}")

    def back(self) -> None:
        self._log("back")

    # -- 取证 -----------------------------------------------------------
    def screenshot(self) -> bytes:
        self._log("screenshot")
        return self.screenshot_bytes

    def dump_hierarchy(self) -> str:
        self._log("dump_hierarchy")
        return self.hierarchy

    def logcat(self, lines: int = 200) -> str:
        self._log("logcat", str(lines))
        return self.logcat_text

    def start_record(self) -> str:
        self._log("start_record")
        self.recording = True
        return "rec-1"

    def stop_record(self, recorder_id: str) -> bytes:
        self._log("stop_record", recorder_id)
        self.recording = False
        return b"fake-mp4"

    # -- 断言辅助 -------------------------------------------------------
    def actions(self) -> list[str]:
        """按顺序返回调用过的动作名，便于断言执行路径。"""
        return [call[0] for call in self.calls]
