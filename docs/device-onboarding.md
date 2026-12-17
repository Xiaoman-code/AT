# 真机接入指南

从「手机插上电脑」到「平台跑通一条用例」的完整步骤。按顺序做，出问题看最后一节。

## 1. 手机侧

1. 设置 → 关于手机 → 连点「版本号」7 次，开启开发者选项（小米/红米还需要登录小米账号）。
2. 开发者选项 → 打开「USB 调试」。
3. 小米/红米额外打开「USB 调试（安全设置）」和「USB 安装」，否则装 APK 会失败。
4. 华为/荣耀：打开「仅充电模式下允许 ADB 调试」。

## 2. 电脑侧

```powershell
# adb 必须能在 PATH 里找到
adb version

# 安装真机依赖
.venv\Scripts\python -m pip install -e ".[device]"
```

## 3. 连接与预检

```powershell
# 插上手机，手机上点「允许 USB 调试」
adb devices                  # 应看到一串序列号 + device
adb kill-server              # 认不到设备时先执行这个

# 一条命令完成全部检查
.venv\Scripts\python scripts\device_check.py
```

预检会依次检查：adb、设备在线、USB 授权、机型与系统版本、uiautomator2、atx-agent 连接、屏幕状态。

**全部 `[OK]` 再往下走。** 有 `[FAIL]` 按提示处理，不要跳过。

## 4. 配置被测应用

平台不内置任何应用，用例必须指向你的包名。**示例里的 `com.demo.app` 是假包名，不改一定跑不起来。**

方式一（推荐）：编辑仓库根目录的 `apps.yaml`

```yaml
apps:
  your_app:
    package: com.yourcompany.yourapp
    apk: build/yourapp-release.apk   # 只有需要平台装包时才填
    version: "1.0.0"
```

用例里写 `app: {name: your_app}` 即可，包名只在一处维护。

方式二：直接在用例里写 `app: {package: com.yourcompany.yourapp}`，优先级高于注册表。

查包名：

```powershell
adb shell pm list packages | findstr yourcompany
```

预检时带上包名，可以确认设备上装了没有：

```powershell
.venv\Scripts\python scripts\device_check.py --package com.yourcompany.yourapp
```

## 5. 接入 Agent

```powershell
# 起控制面
.venv\Scripts\python -m at.server

# 另开一个窗口，起 Agent（注意：不要加 --dry-run，那会用 FakeDriver）
.venv\Scripts\python -m at.agent --server http://127.0.0.1:8000 --serial <你的序列号>
```

Agent 启动后会打印注册成功，设备出现在 `GET /api/devices` 里，状态为 `IDLE`。

多台设备可以重复传 `--serial`，每台设备一个独立 worker，并行执行。

## 6. 跑第一条用例

```powershell
# 用最简单的启动冒烟，先验证链路
curl.exe -X POST http://127.0.0.1:8000/api/tasks `
  -H "Content-Type: application/json" `
  -d '{\"name\":\"first\",\"case_paths\":[\"examples/cases/app_launch.yaml\"]}'

# 看任务状态
curl.exe http://127.0.0.1:8000/api/tasks

# 看结果（含截图，base64）
curl.exe http://127.0.0.1:8000/api/tasks/<task_id>/results
```

跑通后再换成业务用例 `examples/cases/login_smoke.yaml`（需要把 `app.package` 改成你们 App 的包名）。

## 7. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `adb devices` 显示 `unauthorized` | 没点手机上的授权弹窗 | 拔插重连，点「允许」，或 `adb kill-server` 后重试 |
| `adb devices` 空列表 | 数据线只能充电 / 驱动缺失 | 换数据线；小米要装 MIUI 驱动 |
| `uiautomator2 连接失败` / `server quit unexpectly` | u2.apk 自动安装被厂商拦截 | 手动装：`adb install -r .venv\Lib\site-packages\uiautomator2\assets\u2.apk` |
| 用例找不到元素 | 屏幕熄灭 / 应用未启动 / 文本不对 | `adb shell input keyevent 224` 点亮；`dump_hierarchy` 看真实文本 |
| 安装 APK 失败 | 未授权 USB 安装 | 开发者选项里打开「USB 安装」 |
| 设备频繁掉线 | USB 供电不足 | 用带独立供电的 Hub，不要用无源分线器 |
| Agent 报 502 | 服务未就绪 | Agent 已内置注册重试；仍失败则确认服务已启动 |
| 任务一直 `RUNNING` 不结束 | 旧版本结果回传死锁（已修复） | 拉最新代码；确认 `runner.py` 用文件回传结果 |

## 8. 真机验证记录

**2026-12-17 · HONOR KOZ-AL00 / Android 10 (SDK 29) / arm64 / 720x1600**

| 验证项 | 结果 |
|---|---|
| adb 连接与授权 | ✅ |
| `device_check.py` 全绿 | ✅（需先手动装 u2.apk） |
| 启动应用 + 等待元素 + 截图 | ✅ `xingjuyun_launch.yaml` 4.2s，4 步全 PASS |
| 失败取证 | ✅ `xingjuyun_fail.yaml` 8.7s，CASE_FAIL，截图/hierarchy/logcat 齐全 |
| 邮箱登录 | ✅ `login_email.yaml` 12 步 10.3s 通过（含隐私协议弹窗、软键盘、二次协议） |
| 任务结束归还设备 | ✅ 设备回到 IDLE |
| 已知问题 | 首次 `uiautomator2` 自动安装 u2.apk 静默失败，需手动安装 |

## 8. 真机验证清单

接上第一台设备后，按顺序验证这几点，M0/M1 的验收才算真正完成：

- [ ] 在 `apps.yaml` 里把包名换成真实应用，`device_check.py --package` 显示已安装
- [ ] `scripts/device_check.py` 全绿
- [ ] `app_launch.yaml` 跑通，结果里有非空的截图
- [ ] `login_smoke.yaml` 改成真实包名后跑通
- [ ] 故意让一条用例失败，确认失败时能看到截图 + logcat
- [ ] 拔掉设备，确认任务在 TTL（90s）后被回收而不是卡住
- [ ] 接两台设备，确认两条任务并行而不是排队
