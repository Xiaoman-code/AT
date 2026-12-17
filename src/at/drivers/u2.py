"""uiautomator2 真机驱动。

设计要点：
- ``uiautomator2`` 是可选依赖（``pip install 'at-platform[device]'``），
  导入失败时给出可操作的报错，而不是在 import 阶段炸掉整个包。
- 设备端 atx-agent 由 uiautomator2 自带，无需手工部署。
- 安装 / 启停 / logcat / 录屏走 adb，UI 操作走 uiautomator2。
"""

from __future__ import annotations

import io
import re
import subprocess
import time
import uuid
from pathlib import Path

from ..types import CaseFail, EnvFail, Locator, Point

_INSTALL_HINT = "缺少真机依赖，请执行: pip install 'at-platform[device]'"


def id_selector_args(value: str) -> dict[str, str]:
    """把 YAML 里写的 id 转成 uiautomator2 的选择器参数。

    uiautomator2 的 ``resourceId=`` 必须写全 ``包名:id/控件名``，
    短名匹配不到。用例里只写 ``btn_login`` 更自然，这里补成正则匹配。
    """
    if ":" in value:
        return {"resourceId": value}
    return {"resourceIdMatches": rf".*:id/{re.escape(value)}$"}


class U2Driver:
    """单台 Android 真机的 uiautomator2 实现。"""

    def __init__(self, serial: str, adb: str = "adb", record_dir: str = "/sdcard") -> None:
        self.serial = serial
        self.adb = adb
        self.record_dir = record_dir
        self._recorder: subprocess.Popen[bytes] | None = None
        self._record_path: str | None = None

        try:
            import uiautomator2 as u2
        except ImportError as exc:  # pragma: no cover - 取决于环境
            raise EnvFail(_INSTALL_HINT) from exc

        self._u2 = u2
        try:
            self.device = u2.connect(serial)
            self.device.info  # 触发一次握手，设备不在线时尽早失败
        except Exception as exc:  # pragma: no cover - 取决于环境
            raise EnvFail(f"连接设备失败 {serial}: {exc}") from exc

    # ------------------------------------------------------------------
    # adb 辅助
    # ------------------------------------------------------------------
    def _adb(self, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[bytes]:
        cmd = [self.adb, "-s", self.serial, *args]
        try:
            return subprocess.run(cmd, capture_output=True, timeout=timeout, check=True)
        except FileNotFoundError as exc:
            raise EnvFail("未找到 adb，请确认已安装 platform-tools 并在 PATH 中") from exc
        except subprocess.CalledProcessError as exc:
            stderr = exc.stderr.decode("utf-8", "ignore").strip()
            raise EnvFail(f"adb {' '.join(args)} 失败: {stderr}") from exc
        except subprocess.TimeoutExpired as exc:
            raise EnvFail(f"adb {' '.join(args)} 超时") from exc

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def install(self, apk_path: str, package: str = "", clear_data: bool = False) -> None:
        if not Path(apk_path).exists():
            raise EnvFail(f"apk 不存在: {apk_path}")
        self._adb("install", "-r", str(apk_path), timeout=300.0)
        if clear_data:
            if not package:
                raise EnvFail("clearData 需要 app.package，无法确定要清理哪个应用")
            self._adb("shell", "pm", "clear", package, timeout=60.0)

    def launch(self, package: str) -> None:
        self._adb("shell", "monkey", "-p", package, "-c",
                  "android.intent.category.LAUNCHER", "1")

    def stop(self, package: str) -> None:
        self._adb("shell", "am", "force-stop", package)

    # ------------------------------------------------------------------
    # 元素操作
    # ------------------------------------------------------------------
    def _selector(self, loc: Locator):
        if loc.by == "id":
            return self.device(**id_selector_args(loc.value))
        if loc.by == "text":
            return self.device(text=loc.value)
        if loc.by == "accessibility_id":
            return self.device(description=loc.value)
        if loc.by == "xpath":
            return self.device.xpath(loc.value)
        raise CaseFail(f"暂不支持的定位方式: {loc.by}")

    def exists(self, loc: Locator) -> bool:
        return bool(self._selector(loc).exists(timeout=0.3))

    def wait_element(self, loc: Locator, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.exists(loc):
                return
            time.sleep(0.2)
        raise CaseFail(f"元素未找到: {loc}（{timeout:.1f}s）")

    def tap(self, loc: Locator) -> None:
        self._selector(loc).click()

    def input(self, loc: Locator, text: str) -> None:
        element = self._selector(loc)
        element.click()
        element.set_text(text)

    def swipe(self, start: Point, end: Point, duration: float = 0.3) -> None:
        self.device.swipe(start.x, start.y, end.x, end.y, duration=duration)

    def back(self) -> None:
        """返回键。软键盘打开时按返回键只会收起键盘，不会退出页面。"""
        self.device.press("back")

    # ------------------------------------------------------------------
    # 取证
    # ------------------------------------------------------------------
    def screenshot(self) -> bytes:
        image = self.device.screenshot()
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def dump_hierarchy(self) -> str:
        return str(self.device.dump_hierarchy())

    def logcat(self, lines: int = 200) -> str:
        result = self._adb("logcat", "-d", "-t", str(lines))
        return result.stdout.decode("utf-8", "ignore")

    def start_record(self) -> str:
        name = f"at-{uuid.uuid4().hex[:8]}.mp4"
        path = f"{self.record_dir}/{name}"
        self._record_path = path
        self._recorder = subprocess.Popen(
            [self.adb, "-s", self.serial, "shell", "screenrecord", path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return name

    def stop_record(self, recorder_id: str) -> bytes:
        if self._recorder is not None:
            self._recorder.terminate()
            try:
                self._recorder.wait(timeout=10)
            except subprocess.TimeoutExpired:  # pragma: no cover
                self._recorder.kill()
            self._recorder = None
        path = self._record_path or f"{self.record_dir}/{recorder_id}"
        try:
            data = self._adb("pull", path, "-").stdout
        finally:
            try:
                self._adb("shell", "rm", "-f", path)
            except EnvFail:  # pragma: no cover
                pass
            self._record_path = None
        return data

    # ------------------------------------------------------------------
    @staticmethod
    def _log(message: str) -> None:  # pragma: no cover
        print(f"[U2Driver] {message}")
