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
| [分层架构](docs/layered-architecture.md) | 六层模型、依赖规则、运行时穿透、扩展点、M2 演进 |
| [架构评审回复](docs/architecture-review-response.md) | 对 A01–A12 改进点的采纳/反驳与理由 |
| [用例 YAML 规范](docs/case-yaml-spec.md) | 字段、动作、定位符、变量、钩子的权威定义 |
| [架构说明书](docs/architecture.md) | M0 / M1 架构、时序、并发模型、数据模型、已知限制 |
| [真机接入指南](docs/device-onboarding.md) | 从插上手机到跑通第一条用例，含预检与排错 |
| [设计文档](docs/specs/2026-12-15-app-test-platform-design.md) | 架构、DeviceProvider/Driver 接口、YAML DSL、设备状态机、数据模型、里程碑 |
| [M0 实现计划](docs/M0-plan.md) | 骨架、与设计的差异、验收命令 |
| [M1 实现计划](docs/M1-plan.md) | 持久化、租约、并发调度、子进程、重试与 flaky |

## 快速开始

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"

# 配置被测应用：编辑 apps.yaml，把 demo 的 package 换成你的应用
# 用例里写 app: {name: 应用名} 即可引用

# 单测（不需要真机）
.venv\Scripts\python -m pytest -q

# 启动控制面（接口文档见 http://127.0.0.1:8000/docs）
.venv\Scripts\python -m at.server

# 启动 Agent：--dry-run 用 FakeDriver 执行，不接真机
.venv\Scripts\python -m at.agent --server http://127.0.0.1:8000 --serial fake-1 --dry-run

# 接真机（先跑预检，全绿再起 Agent）
.venv\Scripts\python scripts\device_check.py
.venv\Scripts\python -m at.agent --server http://127.0.0.1:8000 --serial <adb-serial>
```

## 里程碑

| 阶段 | 周期 | 交付 | 状态 |
|---|---|---|---|
| M0 骨架 | 2 周 | Host Agent、设备注册心跳、APK 安装启动、单 YAML 执行、截图报告 | ✅ |
| M1 调度 | 2 周 | 持久化、设备租约 TTL、每设备并行 worker、子进程执行、失败重试与 flaky | ✅ |
| M2 平台化 | 3 周 | 项目空间、包管理、Git 同步、定时任务、CI Webhook、趋势报告 | 待开始 |
| M3 增强 | 3 周 | 控件树可视化、多机型矩阵、失败归因、flaky 识别 | 待开始 |

## 技术栈

Python（FastAPI + SQLAlchemy）· SQLite（可切 PostgreSQL）· MinIO · Vue3 · uiautomator2 + adb

## 状态

M0 / M1 已完成，47 条单测全绿（含子进程、并行领取、幂等上报）。真机驱动 `U2Driver` 仍待设备接入验证，接入前先跑 `python scripts/device_check.py`。下一步：M2 报告服务与前端。
