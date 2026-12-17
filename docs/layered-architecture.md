# AT 平台分层架构

| 项 | 内容 |
|---|---|
| 版本 | v1.0 |
| 日期 | 2026-12-17 |
| 对应代码 | `src/at/`（M1 及之后） |
| 相关文档 | `docs/architecture.md`（M0/M1 演进）、`docs/case-yaml-spec.md`（用例格式） |

---

## 1. 为什么分层

这个平台的复杂度集中在三个地方：**设备是会掉线的物理资源**、**用例是别人写的**、**任务要并发跑**。分层的目的不是好看，是让这三件事互不污染：

- 换一个驱动（Appium / iOS / 云真机）不用动调度；
- 换存储（SQLite → PostgreSQL）不用动执行；
- 执行引擎离线可测，不需要真机、不需要数据库。

**判断分层是否成立的标准**：能否单独测试每一层，且测试时不启动其它层。

---

## 2. 六层模型

```mermaid
flowchart TB
    subgraph L1["L1 交互层"]
        WEB["Web 控制台<br/>(待建)"]
        CLI["CLI / 脚本<br/>at-agent · device_check"]
        CI["CI 流水线<br/>curl / Webhook"]
    end

    subgraph L2["L2 接口层"]
        API["REST 接口<br/>server.create_app"]
        AGP["Agent 协议<br/>/agent/*"]
    end

    subgraph L3["L3 控制层"]
        SCH["调度与租约<br/>repository.claim"]
        DEV["设备池与状态机"]
        RCV["回收与失联处理"]
    end

    subgraph L4["L4 执行层"]
        ENG["执行引擎<br/>executor"]
        MOD["用例模型<br/>case"]
        RUN["进程隔离<br/>runner"]
        DRV["驱动适配<br/>drivers/*"]
    end

    subgraph L5["L5 设备层"]
        AGT["at-agent<br/>设备宿主"]
        ADB["adb / atx-agent"]
        PHY["Android 真机"]
    end

    subgraph L6["L6 存储层"]
        DB["SQLAlchemy<br/>SQLite / PG"]
        OBJ["附件存储<br/>(M2: MinIO)"]
    end

    L1 --> L2 --> L3 --> L4 --> L5
    L3 --> L6
    RUN --> L5
```

### 2.1 各层职责

| 层 | 职责 | 明确不做 | 当前实现 |
|---|---|---|---|
| **L1 交互层** | 人/CI 怎么发起任务、怎么看结果 | 不写业务规则 | CLI：`at-agent`、`scripts/*`；Web 未建 |
| **L2 接口层** | HTTP 协议 → 领域调用；参数校验；错误码映射 | 不做状态判断 | `server.py`（11 个路由） |
| **L3 控制层** | 设备池、租约、任务队列、并发与回收 | 不执行用例、不碰设备 | `repository.py` |
| **L4 执行层** | 用例语义：步骤、断言、重试、取证 | 不知道 Server/HTTP/数据库 | `executor.py`、`case.py`、`runner.py`、`drivers/` |
| **L5 设备层** | 真机连接、adb、atx-agent、安装启停 | 不关心用例长什么样 | `drivers/u2.py`、`agent.py` |
| **L6 存储层** | 持久化：设备、租约、任务、结果、附件 | 不含业务逻辑 | `db.py`、`models.py` |

### 2.2 横切关注点

| 关注点 | 现状 | 落点 |
|---|---|---|
| 配置 | 环境变量 `AT_DB_URL` / `AT_LEASE_TTL` / `AT_APPS_FILE` | 各层入口读取 |
| 日志 | 结构化，贯穿 `task_id` / `device_id` | M2 统一 |
| 指标 | 未实现（Prometheus 预留） | M2 |
| 鉴权 | 未实现（`token` 字段已占位） | M2 |
| 审计 | 未实现 | M2 |

---

## 3. 依赖规则

```
L1 交互
   ↓
L2 接口
   ↓
L3 控制 ←→ L6 存储
   ↓
L4 执行
   ↓
L5 设备
```

四条硬规则：

1. **只能向下依赖**，不允许下层 import 上层。
2. **L4 不许接触 L6**。执行层拿到的只有 `Driver` 和 `LoadedCase`，没有任何数据库句柄。
3. **L5 只暴露协议**。上层看到的是 `Driver` / `DeviceProvider`，看不到 adb 命令。
4. **依赖注入，不用全局单例**。`create_app(repository)`、`Executor(driver)`、`Agent(runner)`。

### 3.1 违反规则会长什么样

| 违规写法 | 后果 |
|---|---|
| `executor.py` 里 `from .repository import Repository` | 执行引擎单测要建库，20 条离线测试全部失效 |
| `drivers/u2.py` 里读 `AT_DB_URL` | 换设备要改业务配置 |
| `agent.py` 直接改任务状态 | 状态机被两处写，租约失效 |
| `server.py` 里写调度算法 | 调度无法单独测试，换存储要重写接口 |

现在的代码能保持这四条，靠的是两个抽象：`Driver`（执行层与设备层的缝）和 `Repository`（控制层与存储层的缝）。

---

## 4. 一次任务的运行时穿透

```
CI 发起 POST /api/tasks
  │  L2 校验：name / case_paths / priority
  ▼
L3 repository.enqueue()  ──▶ L6 写 task 表（PENDING）
  │
Agent worker 轮询 GET /agent/tasks/poll?device_id=...
  │  L2 路由
  ▼
L3 claim()：挑空闲设备 + 最高优先级任务 + 写租约 ──▶ L6
  │  返回 serial
  ▼
L4 ProcessRunner 起子进程
  │  executor 逐步执行：launch → wait → assert → screenshot
  ▼
L5 U2Driver → adb / atx-agent → 真机
  │  结果回传（文件，不走管道）
  ▼
L2 POST /agent/tasks/{id}/result
  ▼
L3 complete()：写结果、释放租约、按需重试 ──▶ L6
```

注意两处**跨层但合理**的地方：

- `poll` 里顺带做 `reclaim_expired()`：这是惰性 GC，属于 L3 内部，不越界。
- 执行结果从 L4 回到 L2：不是反向依赖，是数据回流，接口层只做转发。

---

## 5. 每层一个可替换点

| 层 | 扩展点 | 换实现时影响范围 |
|---|---|---|
| L4 执行 | `Driver` | 加 `AppiumDriver` / `IosDriver`，执行引擎零改动 |
| L3 控制 | `DeviceProvider`（未实现） | 接云真机 / 多机房 |
| L6 存储 | `Repository` + `AT_DB_URL` | SQLite → PostgreSQL 只改连接串 |
| L4 进程 | `TaskRunner` | `InlineRunner` / `ProcessRunner` 可换 |
| L5 设备宿主 | `at-agent` | 单机 → 多机只需多跑几个 Agent |

---

## 6. 分层与部署的映射

| 层 | 部署形态 |
|---|---|
| L1 | 浏览器 / CI 机器 |
| L2 + L3 + L6 | 同一个 Server 进程（单机 docker-compose） |
| L4 进程编排 | Server 侧 Agent 进程内 |
| L4 执行 + L5 | 设备宿主（挂 USB 的小主机） |
| L5 物理 | 真机机柜 |

```
[CI] ──HTTP──▶ [Server: L2/L3/L6]
                     ▲
                     │ pull + 续租
                [at-agent: L4/L5] ──USB──▶ [真机]
```

Server 与 Agent 之间**只有 HTTP**，没有共享数据库、没有共享文件系统。这条约束决定了 Agent 可以部署在 NAT 后的机房。

---

## 7. M2 要加哪些层

| 新能力 | 落哪一层 | 对现有层的影响 |
|---|---|---|
| 报告聚合 / 趋势 | 新增 L3.5 报告服务 | L2 加路由，L6 加表 |
| 附件对象存储 | L6 扩展 | L4 只传 key，不再传 base64 |
| 包管理 | L3 新增应用/版本维度 | `Driver.install` 已有位置 |
| Git 同步用例 | L4 之上的后台任务 | L3 加定时器 |
| Web 控制台 | L1 | 只用 L2，不动其它层 |
| 鉴权 | L2 中间件 | 各层无感 |

判断新功能该放哪一层，用一个问题：**它需要知道设备吗？需要知道用例吗？** 两个都不知道，就是控制层或基础设施层。

---

## 8. 分层检查清单

改动前自问：

- [ ] 这个改动是否能只落在一层？
- [ ] 新增的 import 是否方向向下？
- [ ] 执行层是否仍然不需要数据库？
- [ ] 新驱动是否只实现 `Driver`，没改执行引擎？
- [ ] 新增状态是否只由一处写入？
- [ ] 这条路径能不能用 FakeDriver 离线测？
