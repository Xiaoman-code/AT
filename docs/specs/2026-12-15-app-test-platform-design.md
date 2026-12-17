# App 自动化测试平台 设计文档

| 项 | 内容 |
|---|---|
| 版本 | v0.2 |
| 日期 | 2026-12-15 |
| 状态 | 待评审 |
| 范围 | 一期（Android 真机，自建机房） |

**修订记录**

| 版本 | 变更 |
|---|---|
| v0.1 | 初版，技术栈为 Go |
| v0.2 | 技术栈改为 Python（FastAPI + uiautomator2）；执行器改为每设备独立进程；Agent 更名为 `at-agent` |
| v0.3 | 实现阶段首期用 SQLite 替代 PostgreSQL、用租约表替代 Redis 锁；升级路径见 `docs/M1-plan.md` |

---

## 1. 背景与目标

团队需要一个面向 App 的自动化测试平台，承载日常回归与 CI 冒烟。当前痛点是：用例脚本散落在各人机器上、执行依赖人工插拔设备、失败后缺少现场证据、结果无法沉淀成趋势。

平台目标：

1. **用例即资产**：YAML 用例随业务代码一起进 Git，可评审、可版本化。
2. **设备即资源**：真机集中托管，按标签自动分配，用完自动释放。
3. **失败可复现**：每次失败自动留存截图、录屏、logcat、控件树。
4. **结果可度量**：通过率、耗时、flaky 用例、设备利用率有趋势曲线。

非目标：本期不做用例可视化编辑器、不做 iOS、不做性能与稳定性专项、不做 AI 能力。

## 2. 范围

### 2.1 一期范围（In Scope）

- Android 真机池管理（10~30 台），设备健康检查与故障隔离
- APK 包管理（上传、版本、安装、清数据安装）
- YAML 用例仓库（Git 同步）与执行
- 任务调度：手动触发、定时触发、CI Webhook 触发
- 执行引擎：步骤执行、断言、失败取证
- 报告中心：用例级报告、附件、趋势
- 平台基础：项目空间、RBAC、审计日志、通知

### 2.2 明确不做（Out of Scope）

| 不做 | 原因 | 后续 |
|---|---|---|
| iOS 真机 | 需要 Mac 集群与签名体系，成本翻倍 | 二期，通过 `DeviceProvider` 接口扩展 |
| 可视化拖拽编排 | 拖拽引擎 + 控件树同步成本极高 | 二期，基于同一执行引擎叠加 |
| 性能采集（FPS/内存/启动耗时） | 一期先保证功能回归闭环 | 二期 |
| Monkey / 长稳测试 | 同上 | 二期 |
| 云真机对接 | 已选定自建 | 保留接口 |

### 2.3 非功能目标

| 指标 | 目标 |
|---|---|
| 单机并发 | 每 Host 支持 16 台设备并行 |
| 任务调度延迟 | 从入队到开始执行 < 5s（有空闲设备时） |
| 设备锁泄漏 | 0（TTL + 心跳续约兜底） |
| 失败取证覆盖 | 100%（失败用例必带截图 + logcat） |
| 平台自身可用性 | 单机部署，允许人工重启恢复 |

## 3. 用户与典型场景

| 角色 | 场景 |
|---|---|
| 测试工程师 | 在 Git 提交 YAML 用例 → 平台手动触发 → 看报告定位问题 |
| 测试负责人 | 配置每日定时全量回归 + 冒烟集，看趋势与 flaky 排名 |
| 研发 | PR 提交后由 CI 触发冒烟，失败阻断合并 |
| 平台管理员 | 管理设备、项目、成员权限，处理隔离设备 |

### 3.1 核心流程

```
用例提交 Git ──▶ 平台 git-sync 拉取 ──▶ 创建任务
                                        │
                              scheduler 匹配空闲设备
                                        │
                              Agent 领取任务并加锁执行
                                        │
                          步骤执行 / 取证 / 上报结果
                                        │
                          聚合报告 ──▶ 通知 ──▶ 趋势沉淀
```

## 4. 总体架构

### 4.1 拓扑

```
┌──────────────────── Web (Vue3) ────────────────────┐
│  设备看板 / 任务 / 报告 / 包管理 / 用例浏览          │
└────────────────────────┬───────────────────────────┘
                         │ REST + WebSocket
┌────────────────────────▼───────────────────────────┐
│               Server (Python · FastAPI)             │
│                                                     │
│  api-server ── report-service ── git-sync           │
│      │                                              │
│  device-manager ── scheduler ── executor-core       │
└──────┬───────────────────────────┬─────────────────┘
       │ PostgreSQL / Redis / MinIO │
┌──────▼───────────┐       ┌───────▼─────────────────┐
│  Device Host A   │  ...  │  Device Host N          │
│  at-agent        │       │  at-agent               │
│   ├ adb server   │       │   ├ adb server          │
│   ├ 端口分配     │       │   ├ 端口分配            │
│   └ 执行子进程   │       │   └ 执行子进程          │
└──────┬───────────┘       └─────────────────────────┘
       │ USB（独立供电 Hub）
┌──────▼─────────────────────────────────────────────┐
│  Android 真机 × N（设备端常驻 atx-agent）            │
└────────────────────────────────────────────────────┘
```

### 4.2 组件职责

| 组件 | 职责 | 不做什么 |
|---|---|---|
| `api-server` | REST 接口、鉴权、WebSocket 推送 | 不执行用例 |
| `device-manager` | 设备注册、心跳、状态机、健康检查、隔离 | 不调度、不执行 |
| `scheduler` | 任务入队、设备匹配、分配、超时回收 | 不做业务断言 |
| `executor-core` | 解析 YAML、驱动 Driver、断言、取证 | 不关心设备从哪来 |
| `report-service` | 结果聚合、附件归档、趋势计算 | 不参与执行 |
| `git-sync` | 拉取用例仓库、解析用例元数据、建立索引 | 不执行 |
| `at-agent` | 本机 USB 设备管理、参数下发、执行、上报 | 不做业务断言 |

### 4.3 控制流设计原则

- **Agent 采用 pull 模式**：Agent 主动连 Server 拉任务，而非 Server 反向推。机房在 NAT 后也能部署，Server 无需可达每台 Host。
- **Server 无状态化**：除调度状态外不持有进程内状态，允许直接重启。
- **执行发生在 Agent**：所有设备操作在 Agent 所在机器完成，避免跨网调用设备。
- **每设备独立进程**：`uiautomator2` / `adb` 调用是阻塞的，Agent 主进程只负责通信与心跳，每台设备的用例在独立子进程中执行，避免 GIL 与阻塞调用互相拖累。

## 5. 核心接口

### 5.1 DeviceProvider（设备来源抽象）

一期实现 `AndroidUsbProvider`；二期 `IosProvider` 与 `CloudProvider` 只需实现该接口。

```python
from dataclasses import dataclass
from typing import Protocol

@dataclass(frozen=True)
class DeviceInfo:
    id: str                    # 全局唯一：host_id + serial
    host_id: str
    serial: str
    platform: str              # android / ios
    model: str
    os_ver: str
    labels: dict[str, str]     # 机型/系统/芯片/用途标签
    state: str                 # OFFLINE / IDLE / BUSY / RELEASING / QUARANTINE

@dataclass(frozen=True)
class Lease:
    device_id: str
    task_id: str
    expire_at: float           # unix ts

class DeviceProvider(Protocol):
    def list(self) -> list[DeviceInfo]: ...
    def acquire(self, selector: "DeviceSelector", ttl: float) -> Lease: ...
    def renew(self, lease: Lease, ttl: float) -> None: ...
    def release(self, lease: Lease) -> None: ...
```

### 5.2 Driver（执行驱动抽象）

```python
from dataclasses import dataclass
from typing import Protocol

@dataclass(frozen=True)
class Locator:
    by: str      # id | text | accessibility_id | xpath | image
    value: str

@dataclass(frozen=True)
class Point:
    x: int
    y: int

class Driver(Protocol):
    def install(self, apk_path: str, clear_data: bool = False) -> None: ...
    def launch(self, package: str) -> None: ...
    def stop(self, package: str) -> None: ...
    def tap(self, loc: Locator) -> None: ...
    def input(self, loc: Locator, text: str) -> None: ...
    def swipe(self, start: Point, end: Point, duration: float = 0.3) -> None: ...
    def wait_element(self, loc: Locator, timeout: float) -> None: ...
    def exists(self, loc: Locator) -> bool: ...
    def screenshot(self) -> bytes: ...
    def dump_hierarchy(self) -> str: ...
    def logcat(self, lines: int = 200) -> str: ...
    def start_record(self) -> str: ...
    def stop_record(self, recorder_id: str) -> bytes: ...
```

一期实现 `U2Driver`：基于 `uiautomator2` 库（它自带设备端 `atx-agent`，通过 `adb forward` 通信）完成 UI 操作；安装/启停/logcat/录屏走 `adbutils`。二期可增 `AppiumDriver` 作为兼容实现（WebView、复杂混合场景）。

### 5.3 Agent ↔ Server 协议

| 接口 | 方向 | 说明 |
|---|---|---|
| `POST /agent/register` | Agent→Server | 上报 Host 信息与设备列表 |
| `POST /agent/heartbeat` | Agent→Server | 每 10s 上报设备状态与资源占用 |
| `GET  /agent/tasks/poll` | Agent→Server | 长轮询领取任务（30s 超时返回空） |
| `POST /agent/tasks/{id}/result` | Agent→Server | 上报用例结果（流式分片） |
| `POST /agent/artifacts` | Agent→Server | 上传截图/录屏/logcat 到 MinIO |

## 6. YAML 用例 DSL

> 实现以 `docs/case-yaml-spec.md` 为准。本章是设计初稿，部分能力（`image` 定位、`toast` 断言、`onStart`/`onFinish` 钩子、suite 调度）尚未实现，差异见该文件第 12 节。

### 6.1 结构

```yaml
name: 登录主流程
description: 手机号验证码登录
app:
  package: com.demo.app
  install: true
  clearData: true
vars:
  phone: "13800000000"
tags: [smoke, P0]
timeout: 120000
device:
  labels: {os: ">=12"}
steps:
  - launch: true
  - tap: {text: "登录"}
  - wait: {text: "请输入手机号", timeout: 8000}
  - input: {text: "请输入手机号", value: "${phone}"}
  - tap: {id: "btn_login"}
  - assert:
      text: "首页"
      timeout: 10000
  - screenshot: 首页
hooks:
  onFail:
    - screenshot: fail
    - logcat: 200
    - recordVideo: true
```

### 6.2 语义规则

| 规则 | 说明 |
|---|---|
| 变量替换 | `${var}` 从 `vars` 与任务级变量注入，支持 `${ENV.xxx}` |
| 定位符 | `id` / `text` / `accessibilityId` / `xpath` / `image`，多键并存时按优先级 fallback |
| 超时继承 | 步骤未声明 `timeout` 时继承用例级 `timeout` |
| 重试 | 步骤级 `retry: {times, interval}`，仅用于幂等动作（`wait`/`assert`），`tap` 默认不重试 |
| 断言类型 | `text` / `element` / `image`（图像相似度）/ `toast` |
| 失败即中止 | 未声明 `continueOnFail` 的步骤失败后终止用例 |
| Hook | `onStart` / `onFail` / `onFinish`，用于预置账号、取证、清理 |

### 6.3 用例组织

```
cases/
├── login/
│   ├── login_sms.yaml
│   └── login_password.yaml
├── order/
│   └── create_order.yaml
└── suites/
    ├── smoke.yaml     # 引用用例列表
    └── daily.yaml
```

`suite` 文件仅声明用例路径与执行参数，平台按 suite 建任务。

## 7. 设备管理

### 7.1 状态机

```
OFFLINE ──上线──▶ IDLE ──调度──▶ BUSY ──完成──▶ IDLE
                   ▲               │
                   │          连续 N 次环境失败
                RELEASING ◀──┬──▶ QUARANTINE（隔离）
                             │         │
                      TTL 超时回收       人工恢复
```

| 状态 | 含义 | 可被调度 |
|---|---|---|
| `OFFLINE` | Agent 未上报或无响应 | 否 |
| `IDLE` | 空闲可用 | 是 |
| `BUSY` | 已分配，执行中 | 否 |
| `RELEASING` | 执行结束，清理中 | 否 |
| `QUARANTINE` | 疑似故障隔离 | 否 |

### 7.2 设备租约

- 租约 TTL：90s；Agent 每 10s 续约一次。
- 续约中断超过 TTL，`device-manager` 强制回收并置 `RELEASING`。
- 所有租约变更写 `device_lease` 表，保留 7 天审计。

### 7.3 健康检查

Agent 每 30s 对每台设备执行：`adb devices` 可见性、`adb shell getprop sys.boot_completed`、atx-agent `/ping`。任一失败连续 3 次则上报 `OFFLINE`。

### 7.4 故障恢复

| 故障 | 自动处理 |
|---|---|
| adb 设备消失 | Agent 重启 adb server，重新枚举，失败则上报 OFFLINE |
| atx-agent 无响应 | 重启 atx-agent 进程，失败则重装 |
| 设备卡死 | `adb reboot`，最多 2 次，仍失败则 QUARANTINE |
| Host 失联 | Server 将该 Host 全部设备置 OFFLINE，回收租约 |

## 8. 调度

### 8.1 任务模型

```python
from dataclasses import dataclass, field

@dataclass
class Task:
    id: str
    project_id: str
    suite_path: str
    trigger: str                    # manual | cron | webhook
    selector: "DeviceSelector"
    parallelism: int = 1
    priority: int = 1               # P0=0, P1=1, P2=2
    timeout: float = 600.0
    labels: dict[str, str] = field(default_factory=dict)
```

### 8.2 匹配算法

1. 任务进入 Redis 有序集合 `task:queue`，`score = priority * 10^12 + enqueue_unix_ms`，天然满足「优先级优先、同级 FIFO」。
2. Agent 轮询时携带本机可用设备的标签集合。
3. `scheduler` 从队首取任务，按 `selector.labels` 做标签匹配（支持 `>=` 版本比较等表达式）。
4. 命中则原子加锁（Redis `SET NX PX`），分配；未命中则回队等待，超过 `queue_timeout` 标记 `PENDING_TIMEOUT`。

### 8.3 并发与公平性

- 每设备同一时刻最多 1 个任务（由设备锁保证）。
- 同一项目的多任务按 FIFO，避免大项目饿死小项目。
- 优先级只影响入队顺序，不抢占正在执行的任务（不做抢占式调度，降低复杂度）。

## 9. 执行引擎

### 9.1 执行流程

```
拉取用例 → 解析 YAML → 解析 suite 顺序
  → 安装/清数据 → launch → 逐步执行
      → 每步：locator 解析 → 动作 → 等待稳定 → 断言
      → 失败：执行 onFail hook → 取证 → 标记失败
  → 上报结果与附件 → 释放设备
```

**进程模型**：每个用例执行在独立子进程（`multiprocessing.spawn`）中运行，一次设备分配对应一个进程；进程退出即释放设备端连接。这样单台设备卡死不会拖垮整个 Agent，也绕开 `uiautomator2` 的阻塞调用。

### 9.2 失败分类

| 类型 | 判定 | 计入通过率 |
|---|---|---|
| `CASE_FAIL` | 断言失败、元素找不到、业务逻辑不符 | 是 |
| `ENV_FAIL` | 安装失败、设备掉线、Agent 异常、启动超时 | 否 |
| `TIMEOUT` | 用例整体超时 | 否 |
| `FLAKY_SUSPECT` | 首次失败、重跑通过 | 单独统计 |

环境失败连续 3 次 → 设备进 `QUARANTINE`，并向管理员发通知。

### 9.3 失败取证（强制）

失败时按顺序执行并归档：

1. 截图（当前屏）
2. `adb shell uiautomator dump` 控件树
3. `adb logcat -d -t 200`
4. 录屏（`adb shell screenrecord`，单次上限 180s，超时用分片录制拼接）

## 10. 数据模型

核心表：

| 表 | 关键字段 |
|---|---|
| `project` | id, name, git_repo, git_branch, created_at |
| `device_host` | id, hostname, ip, last_heartbeat |
| `device` | id, host_id, serial, model, os_ver, labels(jsonb), state |
| `device_lease` | id, device_id, task_id, expire_at, created_at |
| `app_package` | id, project_id, version_name, version_code, apk_object_key, md5 |
| `test_suite` | id, project_id, path, name |
| `test_case` | id, suite_id, path, name, tags(jsonb) |
| `task` | id, project_id, suite_id, trigger, selector(jsonb), status, priority |
| `case_result` | id, task_id, case_id, device_id, status, fail_type, duration_ms |
| `step_result` | id, case_result_id, step_index, action, status, duration_ms |
| `artifact` | id, case_result_id, type(screenshot/video/logcat/hierarchy), object_key |
| `user` / `role` / `user_role` | RBAC |
| `audit_log` | id, user_id, action, target, detail(jsonb), created_at |

附件存 MinIO，Key 规范：`{project}/{task}/{case_result}/{type}-{ts}.{ext}`。

## 11. 报告与度量

### 11.1 用例报告

- 用例级：状态、耗时、失败类型、关联设备
- 步骤级：动作、定位符、耗时、失败截图
- 附件：截图、录屏、logcat、控件树
- 操作：标记已知问题、一键重跑失败用例

### 11.2 度量指标

| 指标 | 口径 |
|---|---|
| 用例通过率 | `CASE_FAIL` 之外的通过数 / 总执行数 |
| flaky 率 | 重跑结果不一致的用例数 / 总用例数 |
| 平均执行时长 | 按用例、按 suite 分维度 |
| 设备利用率 | 设备 `BUSY` 时长 / 在线时长 |
| 环境失败率 | `ENV_FAIL` 次数 / 总执行次数 |

## 12. 可靠性与可观测性

- **Server 无状态**：调度队列落 Redis ZSET、任务元数据落 PG；重启后从 `task` 表重建队列，不丢任务。
- **原子加锁**：Redis `SET key value NX PX ttl`，释放时校验 value 防止误删他人锁。
- **幂等上报**：`case_result` 以 `(task_id, case_id, device_id)` 唯一约束，重复上报覆盖更新。
- **日志**：`structlog` 结构化 JSON 日志，贯穿 `task_id` / `device_id` / `case_result_id`。
- **指标**：`prometheus_client` 暴露任务队列长度、设备状态计数、执行耗时直方图。
- **告警**：设备连续掉线、队列积压、环境失败率突增时推送企业微信/飞书。
- **平台自测**：`pytest` + `pytest-asyncio`；执行引擎用 FakeDriver 做单测，不依赖真机。

## 13. 安全与权限

- 鉴权：JWT + RBAC（管理员 / 项目负责人 / 普通成员 / 只读）。
- 项目隔离：所有查询强制带 `project_id`，跨项目不可见。
- APK 上传：校验 md5、大小上限、包名白名单。
- Agent 通信：mTLS 或共享密钥签名，防伪造注册。
- 审计：设备操作、用例删除、权限变更全部落 `audit_log`。

## 14. 技术选型与部署

| 层 | 选型 | 理由 |
|---|---|---|
| Web 框架 | FastAPI + Uvicorn | 异步、原生 Pydantic 校验、OpenAPI 自带 |
| 数据校验 | Pydantic v2 | 同时用于 API 出入参与 YAML 校验 |
| ORM / 迁移 | SQLAlchemy 2.0 + Alembic | 成熟、类型友好 |
| DB | PostgreSQL 15 | jsonb 存标签/选择器，便于过滤 |
| 调度队列 | Redis ZSET（任务队列 + 设备锁） | 需按标签匹配，ZSET 可精确控制优先级 |
| 后台任务 | ARQ（asyncio + Redis） | git-sync、报告聚合、通知，比 Celery 轻 |
| 附件 | MinIO（`minio` SDK） | S3 兼容，本地部署 |
| 设备操作 | `uiautomator2` + `adbutils` | 移动测试的事实标准，测试同学熟悉 |
| 实时推送 | FastAPI WebSocket | 设备状态与任务进度 |
| 日志 | structlog | 结构化 JSON |
| 指标 | prometheus_client | 直方图与计数器 |
| 前端 | Vue3 + Vite + Element Plus + ECharts | 后台管理成熟方案 |
| 部署 | docker-compose 单机 | 10~30 台规模无需 K8s |

> **实现说明（v0.3）**：首期实现用 SQLite + SQLAlchemy 替代 PostgreSQL，用 `lease` 表 + 进程内锁替代 Redis 锁，原因是单机部署下运维成本更低且 30 台规模足够。切换 PostgreSQL 只需设置 `AT_DB_URL`；多实例部署时把 `Repository.claim` 的进程内锁换成行锁。详见 `docs/M1-plan.md`。

### 14.1 为什么是 Python

- **生态匹配**：`uiautomator2` / `adbutils` / `Appium-Python-Client` 构成移动自动化最完整的工具链，且是测试同学最熟的语言。
- **复杂步骤可扩展**：YAML 覆盖约 80% 回归场景，剩下 20% 需要写代码时，可直接在用例里嵌 Python 片段，不需要为写一个步骤再引入第二门语言。
- **团队维护成本**：单语言栈意味着一个人能同时改平台与用例。

**代价与对策**：

| 代价 | 对策 |
|---|---|
| `uiautomator2` 调用阻塞，与 asyncio 冲突 | 每设备独立子进程执行（见 9.1），Agent 主进程保持纯异步 |
| 常驻进程健壮性不如 Go | 用 `systemd` / `supervisor` 托管，崩溃自动拉起；心跳缺失由 Server 侧判定 |
| 高并发调度能力较弱 | 30 台规模不构成问题；真到百台级再考虑拆分执行集群 |
| 依赖库版本漂移 | 锁定 `requirements.txt` 精确版本，镜像内固化 |

### 14.2 为什么一期不用 Appium

一期用例以声明式步骤为主，`uiautomator2` 直连设备端 `atx-agent`，单步响应在几十毫秒级，且无需为每台设备常驻 Node 进程。待出现 WebView、复杂混合场景时，通过 `AppiumDriver` 实现同一 `Driver` 接口接入。

## 15. 里程碑与验收

| 阶段 | 周期 | 交付 | 验收标准 |
|---|---|---|---|
| **M0 骨架** | 2 周 | Host Agent、设备注册心跳、APK 安装启动、单 YAML 执行、截图报告 | 1 台设备上跑通一个登录用例并产出报告 |
| **M1 调度** | 2 周 | 任务队列、设备锁 TTL、多机并发、失败重试、录屏与 logcat 取证 | 10 台设备并行跑冒烟，失败自动取证 |
| **M2 平台化** | 3 周 | 项目空间、包管理、Git 同步、定时任务、CI Webhook、趋势报告 | 接入 CI，每日自动冒烟并推送通知 |
| **M3 增强** | 3 周 | 控件树可视化、多机型矩阵、失败归因、flaky 识别 | 兼容性矩阵报告可用 |

**M0 完成定义（DoD）**：Agent 能在无人干预下启动、注册、认领任务、执行并上传附件；Server 重启后 Agent 自动重连。

## 16. 风险与开放问题

| 风险 | 影响 | 缓解 |
|---|---|---|
| USB 供电/掉线 | 设备频繁 OFFLINE | 独立供电 Hub；Agent 自愈重启；心跳阈值可配 |
| 用例 flaky | 平台可信度下降 | 一期即记录失败分类与 flaky 标记 |
| atx-agent 版本漂移 | 行为不一致 | 固定 `uiautomator2` 版本并内置镜像，禁止现场升级 |
| 单机部署无冗余 | Server 宕机平台不可用 | 可接受；后续加主备 |
| 录屏 180s 限制 | 长用例取证不全 | 分片录制 + 拼接；超长用例只保失败前后 60s |
| 子进程模型的内存开销 | 16 台并发时内存偏高 | 每进程限额；按设备数调整 Host 规格 |

**开放问题**：

1. 测试账号池是否需要支持短信验证码自动获取（与短信平台对接）？——待定，M1 前确认。
2. 是否需要支持多分支并行（多分支用例版本共存）？——建议一期只支持单一分支，M2 再评估。
3. 报告保留期与附件清理策略？——建议附件保留 90 天，元数据永久。

---

## 附录：术语

| 术语 | 含义 |
|---|---|
| Agent | 部署在 Device Host 上的常驻进程，负责设备与执行 |
| Device Host | 挂载多台真机的小主机/工控机 |
| Lease | 设备租约，带 TTL 的独占权 |
| Suite | 用例集合，调度与报告的最小单元 |
| Artifact | 执行产物：截图、录屏、日志、控件树 |
