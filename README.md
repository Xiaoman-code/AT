# AT · App 自动化测试平台

面向 Android 真机的自动化测试平台：YAML 用例仓库 + 真机池 + 执行引擎 + 报告中心。

## 定位

- **用例即资产**：YAML 用例随代码进 Git，可评审、可版本化
- **设备即资源**：真机集中托管，按标签自动分配，用完自动释放
- **失败可复现**：失败自动留存截图、录屏、logcat、控件树
- **结果可度量**：通过率、耗时、flaky 用例、设备利用率趋势

一期范围：Android 真机 10~30 台、自建机房、YAML 声明式用例、手动/定时/CI Webhook 触发。
明确不做：iOS、可视化拖拽编排、性能与稳定性专项、AI 能力。

## 文档

| 文档 | 说明 |
|---|---|
| [设计文档](docs/specs/2026-12-15-app-test-platform-design.md) | 架构、DeviceProvider/Driver 接口、YAML DSL、设备状态机、数据模型、里程碑 |
| [M0 实现计划](docs/M0-plan.md) | 已完成项、与设计的差异、验收命令、M1 待办 |

## 快速开始

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"

# 单测（不需要真机）
.venv\Scripts\python -m pytest -q

# 启动控制面（接口文档见 http://127.0.0.1:8000/docs）
.venv\Scripts\python -m at.server

# 启动 Agent：--dry-run 用 FakeDriver 执行，不接真机
.venv\Scripts\python -m at.agent --server http://127.0.0.1:8000 --serial fake-1 --dry-run

# 接真机
.venv\Scripts\python -m at.agent --server http://127.0.0.1:8000 --serial <adb-serial>
```

## 里程碑

| 阶段 | 周期 | 交付 |
|---|---|---|
| M0 骨架 | 2 周 | Host Agent、设备注册心跳、APK 安装启动、单 YAML 执行、截图报告 |
| M1 调度 | 2 周 | 任务队列、设备锁 TTL、多机并发、失败重试、录屏与 logcat 取证 |
| M2 平台化 | 3 周 | 项目空间、包管理、Git 同步、定时任务、CI Webhook、趋势报告 |
| M3 增强 | 3 周 | 控件树可视化、多机型矩阵、失败归因、flaky 识别 |

## 技术栈

Python（FastAPI + SQLAlchemy）· PostgreSQL · Redis · MinIO · Vue3 · uiautomator2 + adb

## 状态

M0 骨架已完成，20 条单测全绿；真机驱动 `U2Driver` 待设备接入验证。下一步：M1 调度与持久化。
