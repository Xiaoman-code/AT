# AT 平台架构说明书（M0 / M1）

| 项 | 内容 |
|---|---|
| 版本 | v1.0 |
| 日期 | 2026-12-17 |
| 覆盖范围 | M0 骨架、M1 调度 |
| 读者 | 平台维护者、接入方、后续接手的人 |
| 对应实现 | commit `613756d` 及之前 |

---

## 1. 概述

AT 是面向 Android 真机的自动化测试平台：YAML 用例存放在 Git 里，平台负责把用例分发到真机、执行、收集结果与失败证据。

本文说明两个阶段的架构，重点是**M1 相对 M0 改了什么、为什么改**。

一句话主线：

> M0 证明「一条用例能在一台设备上跑通」；M1 证明「多台设备一起跑不会互相踩、任务不会丢、失败能自愈」。

## 2. 总体分层

> 分层原则、依赖规则与扩展点的完整说明见 `docs/layered-architecture.md`，本节只给结论。

不管哪个阶段，平台都是四层，且依赖方向单一：

```
┌──────────────────────────────────────────────┐
│ 资产层   cases/*.yaml + suites/*.yaml         │  用例在 Git，平台不存用例
├──────────────────────────────────────────────┤
│ 控制面   server.py                            │  设备池 / 任务队列 / 结果
├──────────────────────────────────────────────┤
│ 设备面   agent.py                             │  注册 → 心跳 → 领任务 → 执行 → 上报
├──────────────────────────────────────────────┤
│ 执行面   executor.py + drivers/*              │  动作分发，落在 Driver 协议上
└──────────────────────────────────────────────┘
```

依赖关系：`types` 不依赖任何模块；`interfaces` 只依赖 `types`；`executor` 不知道 agent 存在；`agent` 不知道 `u2` 存在；`server` 不知道 `executor` 存在。

这条约束是整个架构能持续演进的原因：换驱动、换存储、换传输，都不会穿透到执行逻辑。

---

## 3. M0 架构（骨架）

### 3.1 拓扑

```
┌────────── Web（无，仅 /docs）──────────┐
└───────────────────┬────────────────────┘
                    │ REST
┌───────────────────▼────────────────────┐
│  Server（FastAPI，单进程）              │
│  内存字典：devices / tasks / results     │
└───────────────────┬────────────────────┘
                    │ pull（HTTP 轮询）
┌───────────────────▼────────────────────┐
│  at-agent（每台 Host 一个进程）          │
│   注册 → 心跳 → 领任务 → 执行 → 上报      │
└───────────────────┬────────────────────┘
                    │ USB
┌───────────────────▼────────────────────┐
│  Android 真机（atx-agent / uiautomator2）│
└────────────────────────────────────────┘
```

### 3.2 模块职责

| 模块 | 行数 | 职责 |
|---|---|---|
| `at/types.py` | 128 | 值对象与异常：`DeviceInfo` / `Locator` / `CaseResult` / `CaseFail` 等 |
| `at/interfaces.py` | 30 | `Driver`、`DeviceProvider` 两个 Protocol |
| `at/case.py` | 188 | YAML 模型、加载、变量渲染、定位符解析 |
| `at/executor.py` | 188 | 步骤分发、重试、失败分类、失败取证 |
| `at/drivers/fake.py` | 76 | 内存假驱动（单测用） |
| `at/drivers/u2.py` | 137 | uiautomator2 真机驱动 |
| `at/agent.py` | 157 | 注册 / 心跳 / 拉任务 / 执行 / 上报 |
| `at/server.py` | 180 | REST 接口 + 内存存储 |

### 3.3 一次执行的时序

```
1. 人工调用 POST /api/tasks        → 任务进内存队列（PENDING）
2. Agent 调 GET /agent/tasks/poll  → Server 找空闲设备，分配任务
3. Agent 在自己进程内跑 Executor   → 逐步骤调 Driver
4. Agent 调 POST /agent/tasks/…/result → Server 存结果，设备置 IDLE
```

### 3.4 关键抽象

```python
class Driver(Protocol):
    def launch(self, package: str) -> None: ...
    def tap(self, loc: Locator) -> None: ...
    def screenshot(self) -> bytes: ...
    # …
```

执行引擎只认这个协议，所以 20 条单测没有一条需要真机。这是 M0 最有价值的设计：**把「设备」变成一个可替换的边界**。

### 3.5 M0 的边界

M0 是刻意做薄的，它的四项短板直接决定了 M1 的内容：

| 短板 | 后果 |
|---|---|
| 状态全在内存 | Server 重启，任务与结果全丢 |
| 没有设备锁 | 多个 Agent 可能抢同一任务；设备卡死不会被回收 |
| 执行在 Agent 主进程 | 某个用例把设备挂住，整个 Agent 跟着卡死 |
| 没有重试与 flaky | 偶发失败直接判死，无法区分「用例坏了」和「环境抖了」 |

---

## 4. M1 架构（调度与持久化）

### 4.1 演进目标

M1 **不加新功能**，只解决 M0 的四个短板：不丢、不抢、不卡、可重试。

### 4.2 拓扑变化

```
┌────────────────────────────────────────────┐
│  Server（FastAPI，单进程）                  │
│   api-server ─ scheduler ─ lease manager   │
└──────┬─────────────────────────────────────┘
       │ SQLAlchemy
┌──────▼──────────────┐
│  SQLite（at.db）     │  host / device / lease / task / task_result
└─────────────────────┘
       ▲
       │ pull + 续租
┌──────┴─────────────────────────────────────┐
│  at-agent                                   │
│   主线程：注册 / 心跳                        │
│   worker：每台设备一个线程，各自领任务与续租  │
│   子进程：跑用例（每任务一个，跑完即退）      │
└──────┬─────────────────────────────────────┘
       │ USB
┌──────▼─────────────────────────────────────┐
│  Android 真机                               │
└────────────────────────────────────────────┘
```

两个结构性变化：

1. **存储从内存换到数据库**，任务、结果、租约可跨重启存活。
2. **执行从 Agent 主进程挪到子进程**，设备卡死只死一个子进程。

### 4.3 模块变化

| 模块 | 变化 | 说明 |
|---|---|---|
| `at/db.py` | 新增 | 引擎、会话工厂、建表 |
| `at/models.py` | 新增 | 5 张表的 ORM 模型 |
| `at/repository.py` | 新增 | 仓储层：设备、租约、任务的读写与调度 |
| `at/runner.py` | 新增 | `InlineRunner` / `ProcessRunner` |
| `at/server.py` | 重写 | 内存字典 → 仓储层，新增续租接口 |
| `at/agent.py` | 修改 | 增加租约续约线程、执行移到 runner |
| `at/executor.py` | 不变 | 执行语义与失败分类保持原样 |
| `at/case.py` | 不变 | 用例格式没动 |

### 4.4 调度时序

```
Agent                        Server                      DB
  │  GET /agent/tasks/poll     │                          │
  │ ─────────────────────────▶ │  reclaim_expired()       │
  │                            │  mark_stale_hosts()      │
  │                            │  claim(host_id, ttl)     │
  │                            │ ───────────────────────▶ │ 设备→BUSY
  │                            │                          │ 任务→RUNNING
  │                            │                          │ 写 lease(TTL)
  │ ◀───────────────────────── │ 返回任务                  │
  │                            │                          │
  │  子进程执行用例              │                          │
  │  POST /agent/leases/renew  │                          │
  │ ─────────────────────────▶ │ 续租（每 20s）            │
  │                            │                          │
  │  POST /agent/tasks/{id}/result                        │
  │ ─────────────────────────▶ │ complete()               │
  │                            │ ───────────────────────▶ │ 设备→IDLE
  │                            │                          │ 删 lease
  │                            │                          │ 结果入库
```

### 4.5 并发模型

三层防护，各管一段：

| 层 | 机制 | 防的是什么 |
|---|---|---|
| Server 进程内 | `threading.RLock` 包住 `claim` / `renew` / `complete` / `reclaim` | 同一进程内多线程并发领取 |
| 数据库 | `lease` 表（`device_id` 主键，带 `expire_at`） | 跨 Agent 的互斥；Agent 失联后靠 TTL 自动解锁 |
| Agent | 每设备一个 worker 线程，`poll` 带 `device_id` | 同 Host 多设备并行，且不会两个 worker 抢同一台设备 |
| 执行 | 每任务一个子进程（`multiprocessing` spawn） | 单设备卡死拖垮 Agent |

**为什么不用 Redis 锁**：单机部署、30 台规模，租约表 + 进程内锁已经够。多实例部署时把 `claim` 换成 `SELECT ... FOR UPDATE` 即可，调用方不变。这是有意的降级，记录在 `docs/M1-plan.md`。

### 4.6 数据模型

```
host(id, last_heartbeat)
  │ 1
  │ n
device(id, host_id, serial, model, os_ver, labels:JSON, state, last_seen)
  │ 1
  │ 1 (执行中才有)
lease(device_id PK, task_id, expire_at, renewed_at)

task(id, name, case_paths:JSON, priority, selector:JSON, variables:JSON,
     status, device_id, serial, attempts, max_attempts, created_at, updated_at)
  │ 1
  │ n
task_result(id, task_id, attempt, payload:JSON, created_at)
```

设计要点：

- `labels` / `selector` 用 JSON 存，SQLite 与 PostgreSQL 都支持，不需要额外的关联表。
- `lease` 以 `device_id` 为主键，天然保证「一台设备同时只有一个租约」。
- `task_result.attempt` 记录第几次尝试，flaky 判定依赖它。

### 4.7 状态机

**设备**

```
OFFLINE ──注册/心跳──▶ IDLE ──claim──▶ BUSY ──complete──▶ IDLE
                        ▲                  │
                        │            租约过期
                        └──────────────────┘
                        │
                  主机失联 ──▶ OFFLINE
```

`QUARANTINE` 已定义但 M1 未启用（留给 M2 的故障隔离）；`RELEASING` 在 M1 被合并进 `IDLE`。

**任务**

```
PENDING ──claim──▶ RUNNING ──全部通过──▶ DONE
   ▲                  │
   │                  └──有失败且还有重试预算──▶ PENDING（attempts+1）
   │
   └── 超时回收且还有预算
RUNNING ──无预算──▶ FAILED
```

### 4.8 失败与恢复

| 场景 | 行为 |
|---|---|
| 用例断言失败 | `CASE_FAIL`，跑 `onFail` 钩子，采截图 / 控件树 / logcat |
| 设备掉线、安装失败 | `ENV_FAIL`，不计入通过率 |
| 用例整体超时 | `TIMEOUT` |
| 子进程崩溃 | 落成 `ENV_FAIL` 结果并上报，任务不会卡在 RUNNING |
| Agent 断连 | 租约到期，Server 回收设备、任务退回队列或判失败 |
| 主机整体失联 | 该主机下所有设备置 OFFLINE |
| 重试后通过 | 结果标记 `FLAKY_SUSPECT`，用于统计不稳定用例 |
| 租约被回收后旧 Agent 上报 | `fencing_token` 不匹配 → Server 返回 409，拒绝写入 |
| 租约失效时正在执行 | Agent 立即终止 Runner 子进程，不再上报 |
| 同一设备连续 3 次环境失败 | 置 `QUARANTINE`，不再参与调度 |

### 4.9 M0 → M1 差异对照

| 维度 | M0 | M1 |
|---|---|---|
| 任务存储 | 内存字典 | `task` 表 |
| 结果存储 | 内存字典 | `task_result` 表 |
| 设备互斥 | 无 | `lease` 表 + TTL |
| 超时回收 | 无 | `reclaim_expired()` |
| 执行位置 | Agent 主进程 | 每任务独立子进程 |
| 重试 | 无 | 任务级，`max_attempts` |
| 长任务保护 | 无 | 心跳续租 |
| 并行度 | 单 Agent 串行 | 每设备一个 worker，同 Host 并行 |
| 重复上报 | 会写重复结果 | 幂等，只认 `RUNNING` 状态 |
| 单测数量 | 20 | 47 |

---

## 5. 接口清单

### 5.1 Agent 协议（Agent → Server）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/agent/register` | 上报 Host 与设备列表 |
| POST | `/agent/heartbeat` | 每 10s 心跳 |
| POST | `/agent/leases/renew` | 执行期间每 20s 续租 |
| GET | `/agent/tasks/poll` | 领任务，无任务返回 204 |
| POST | `/agent/tasks/{id}/result` | 上报用例结果 |

### 5.2 平台 API（人 / CI → Server）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查 |
| GET | `/api/devices` | 设备列表与状态 |
| GET | `/api/tasks` | 任务列表 |
| GET | `/api/tasks/{id}` | 任务详情 |
| GET | `/api/tasks/{id}/results` | 用例结果 |
| POST | `/api/tasks` | 创建任务 |

---

## 6. 部署与运行

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `AT_DB_URL` | `sqlite:///at.db` | 换 PostgreSQL：`postgresql+psycopg://…` |
| `AT_LEASE_TTL` | `90` | 租约时长（秒） |
| `AT_HOST_TIMEOUT` | `120` | 主机心跳超时（秒） |
| `AT_APPS_FILE` | `apps.yaml` | 被测应用注册表路径 |

```powershell
$env:PYTHONPATH='src'
.venv\Scripts\python -m at.server                                   # 控制面
.venv\Scripts\python -m at.agent --server http://127.0.0.1:8000 `
    --serial <adb-serial>                                           # 设备面
```

Agent 参数：`--dry-run`（FakeDriver）、`--inline`（同进程执行，调试用）、`--renew-interval`（续租间隔）。

---

## 7. 已知限制

按「会不会影响真实使用」排序：

1. **`U2Driver` 未在真机验证**：代码完整，但没接设备跑过。这是当前最大的未验证假设。已备好 `scripts/device_check.py` 与 `docs/device-onboarding.md`，接上设备即可验收。
2. **每个任务约 2 秒子进程启动开销**：spawn 需要重新 import 包；短用例受影响明显，长用例可忽略。
3. **无鉴权**：所有接口裸奔，上线前必须加 JWT + RBAC。
4. **无附件存储**：截图/录屏以 base64 塞在结果 JSON 里，用例一多数据库会膨胀，M2 要落 MinIO。
5. **单实例**：Server 单进程 + SQLite，不支持多副本；进程内锁在多实例下失效。
6. **无报告聚合**：结果能查，但没有按 suite/版本的趋势与通过率。
7. **`QUARANTINE` 已启用但需人工恢复**：连续 3 次环境失败自动隔离，但没有自动恢复流程。
8. **`DeviceProvider` 未实现**：Agent 直接用 `--serial` 接收设备，没有设备发现层。

---

## 8. M2 架构演进方向

| 方向 | 要动的地方 |
|---|---|
| 附件存储 | `TaskResult.payload` 拆出 `artifact` 表，文件落 MinIO，结果里只存 key |
| 包管理 | 新增 `app_package` 表与上传接口，Driver 从版本号取 APK |
| Git 同步 | 新增 `git-sync` 后台任务，用例只存路径与 commit |
| 定时 / CI | 任务增加 `trigger` 字段与调度器 |
| 前端 | 三个屏：设备看板、任务列表、报告详情；后端补 3 个查询接口 |
| 故障隔离 | 启用 `QUARANTINE`，环境连续失败 3 次自动隔离 |

---

## 9. 术语表

| 术语 | 含义 |
|---|---|
| Agent | 部署在 Device Host 上的常驻进程，负责设备与执行 |
| Device Host | 挂载多台真机的小主机 |
| Lease | 设备租约，带 TTL 的独占权 |
| Claim | Server 把一个 PENDING 任务分配给一台空闲设备 |
| Runner | 执行器，`InlineRunner`（同进程）/ `ProcessRunner`（子进程） |
| Suite | 用例集合，调度与报告的最小单元 |
| Artifact | 执行产物：截图、录屏、日志、控件树 |
| Flaky | 重试后才通过的用例，通常说明用例或环境不稳定 |
