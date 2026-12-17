"""真机接入预检。

一条命令确认「这台手机能不能跑平台用例」，避免接设备时靠猜。

用法：
    python scripts/device_check.py                # 自动选第一台在线设备
    python scripts/device_check.py --serial XXX   # 指定设备
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys


def _run(cmd: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _ok(label: str, detail: str = "") -> None:
    print(f"  [OK]   {label}" + (f"  {detail}" if detail else ""))


def _fail(label: str, detail: str = "") -> None:
    print(f"  [FAIL] {label}" + (f"  {detail}" if detail else ""))


def _warn(label: str, detail: str = "") -> None:
    print(f"  [WARN] {label}" + (f"  {detail}" if detail else ""))


def list_devices(adb: str) -> list[tuple[str, str]]:
    output = _run([adb, "devices"]).stdout
    devices: list[tuple[str, str]] = []
    for line in output.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    return devices


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AT 真机接入预检")
    parser.add_argument("--serial", help="设备序列号；不传则用第一台在线设备")
    parser.add_argument("--package", help="可选：检查该包名是否已安装在设备上")
    args = parser.parse_args(argv)

    failures = 0
    print("AT 真机预检")
    print("=" * 48)

    # 1. adb
    adb = shutil.which("adb")
    if adb is None:
        _fail("adb 不在 PATH", "装 Android platform-tools 并加入 PATH")
        return 1
    _ok("adb", adb)

    # 2. 设备列表
    devices = list_devices(adb)
    if not devices:
        _fail("没有检测到设备", "检查数据线、USB 调试开关、驱动")
        return 1
    for serial, state in devices:
        if state == "device":
            _ok("在线设备", serial)
        elif state == "unauthorized":
            _fail("未授权", f"{serial}：手机上点「允许 USB 调试」")
            failures += 1
        else:
            _warn("设备状态异常", f"{serial}: {state}")

    online = [s for s, state in devices if state == "device"]
    if not online:
        print("\n没有可用设备，先解决上面的问题。")
        return 1

    serial = args.serial or online[0]
    if serial not in online:
        _fail("指定设备不在线", serial)
        return 1
    print(f"\n选中设备：{serial}")

    # 3. 基础信息
    props = {
        "型号": "ro.product.model",
        "系统版本": "ro.build.version.release",
        "SDK": "ro.build.version.sdk",
        "CPU": "ro.product.cpu.abi",
    }
    for label, prop in props.items():
        value = _run([adb, "-s", serial, "shell", "getprop", prop]).stdout.strip()
        _ok(label, value or "(空)")

    # 4. uiautomator2
    try:
        import uiautomator2  # noqa: F401
    except ImportError:
        _fail("未安装 uiautomator2", "pip install -e \".[device]\"")
        return 1
    _ok("uiautomator2 已安装")

    # 5. 连接设备（会顺带部署 atx-agent）
    print("\n连接设备（首次会安装 atx-agent，可能需要几十秒）…")
    try:
        import uiautomator2 as u2

        device = u2.connect(serial)
        info = device.info
        _ok("uiautomator2 连接成功", f"屏幕 {info.get('displayWidth')}x{info.get('displayHeight')}")
        _ok("atx-agent 可用", f"系统时间 {info.get('currentPackageName') or '-'}")
    except Exception as exc:  # noqa: BLE001
        _fail("uiautomator2 连接失败", str(exc))
        return 1

    # 6. 屏幕状态
    try:
        if not device.info.get("screenOn", True):
            _warn("屏幕处于熄灭状态", "用例可能点不到元素，建议 adb shell input keyevent 224 点亮")
    except Exception:  # noqa: BLE001
        pass

    # 7. 被测应用是否已安装
    if args.package:
        installed = _run(
            [adb, "-s", serial, "shell", "pm", "list", "packages", args.package]
        ).stdout
        if args.package in installed:
            _ok("应用已安装", args.package)
        else:
            _fail("应用未安装", f"{args.package}：先 adb install，或用例里设 install: true")
            failures += 1

    print("\n" + "=" * 48)
    if failures:
        print(f"结论：有 {failures} 项需要处理")
        return 1
    print("结论：设备就绪，可以接入 Agent")
    print("\n下一步：")
    print("  1) 起服务: python -m at.server")
    print(f"  2) 起代理: python -m at.agent --server http://127.0.0.1:8000 --serial {serial}")
    print("  3) 建任务: POST /api/tasks {\"name\":\"launch\",\"case_paths\":[\"examples/cases/app_launch.yaml\"]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
