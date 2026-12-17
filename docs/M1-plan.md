# M1 实现计划与进度

对应设计文档：`docs/specs/2026-12-15-app-test-platform-design.md`（v0.2）；M0 见 `docs/M0-plan.md`。

## 目标

把 M0 的「单任务能跑通」升级为「多设备并发、不丢任务、失败可重试」。

## 交付清单

| # | 交付项 | 状态 |
|---|---|---|
| 1 | SQLAlchemy 持久化：host / device / lease / task / task_result | 完成 |
| 2 | 设备租约 TTL + Agent 心跳续约 | 完成 |
| 3 | 原子调度：优先级 + 标签匹配 | 完成 |
| 4 | 过期租约回收、主机失联处理 | 完成 |
| 5 | 每任务独立子进程执行（`ProcessRunner`） | 完成 |
| 6 | 任务重试 + flaky 标记 | 完成 |
| 7 | 每设备一个 worker，同 Host 并行执行 | 完成 |
| 8 | 重复上报幂等 | 完成 |
| 9 | 注册瞬时失败重试 | 完成 |
| 10 | 单测 47 条全绿 | 完成 |

## 与设计文档的差异

| 设计 | M1 实现 | 原因 | 升级路径 |
|---|---|---|---|
| PostgreSQL 15 | **SQLite** | 本机没有 Docker/PG；30 台单机部署，SQLite 足够 | 设置 `AT_DB_URL=postgresql+psycopg://...`，模型与查询不用改 |
| Redis（队列 + 锁） | **task 表 + 进程内锁** | 同上；锁的语义用租约表表达 | 多实例部署时把 `claim` 换成 `SELECT ... FOR UPDATE` |
| Redis ZSET 打分队列 | `task` 表按 `(priority, created_at)` 排序 | 排序语义完全一致 | 迁移时保持 `claim` 语义即可 |
| 设备五态（含 RELEASING） | 落地 OFFLINE / IDLE / BUSY / QUARANTINE，回收直接回 IDLE | RELEASING 是为清理动作预留，M1 清理是同步的 | M2 引入异步清理时补 |
| 每设备一个常驻进程 | 每设备一个 worker 线程 + 每任务一个子进程 | 设备级并行，任务级隔离，进程跑完即退 | 需要复用连接时改成常驻 worker 池 |

## 关键机制

### 租约与续约

- 领取任务时写 `lease(device_id, task_id, expire_at = now + TTL)`，默认 TTL 90s。
- Agent 执行期间后台线程每 `renew_interval`（默认 20s）调 `POST /agent/leases/renew`。
- 续约失败说明租约已被回收，Agent 应尽快结束（M1 只记录，M2 强杀）。

### 原子领取

`Repository.claim()` 在一次事务内完成：挑空闲设备 → 挑最高优先级可匹配任务 → 设备置 BUSY → 任务置 RUNNING → 写租约。进程内用 `RLock` 串行化。

### 过期回收

每次 `poll` 前调用 `reclaim_expired()`：租约过期的设备回 IDLE，任务按剩余重试次数退回 PENDING 或置 FAILED。同时 `mark_stale_hosts()` 把失联主机的设备置 OFFLINE。

### 重试与 flaky

- 任务完成时若有用例失败且 `attempts + 1 < max_attempts`，任务退回 PENDING，`attempts + 1`。
- 重试后全部通过 → 该任务的 PASS 结果标记 `fail_type = FLAKY_SUSPECT`、`flaky = true`，便于统计不稳定用例。

### 子进程执行

`ProcessRunner` 用 `multiprocessing` 的 spawn 上下文，每个任务一个子进程；子进程异常退出或超时都会落成 `ENV_FAIL` 结果，而不是丢掉任务。`InlineRunner` 用于单测与调试。

### 并行执行

Agent 不再是一个循环串行跑所有设备，而是**每台设备一个 worker 线程**：

```
Agent 主线程 ── 心跳 <- 10s
   ├─ worker(D1) ── poll(device_id=D1) → 执行 → 上报
   ├─ worker(D2) ── poll(device_id=D2) → 执行 → 上报
   └─ worker(D3) ── poll(device_id=D3) → 执行 → 上报
```

配套改动：`GET /agent/tasks/poll` 增加 `device_id` 参数，`Repository.claim` 只给指定设备分配任务——否则多个 worker 会抢到同一台设备。

**实测**（3 台设备、每条用例固定 sleep 3 秒）：

| 任务 | 开始 | 结束 | 设备 |
|---|---|---|---|
| 0b78ed63 | 0.19s | 5.38s | D2 |
| b58a6edac | 0.19s | 5.38s | D3 |
| a38fb17c9 | 0.47s | 5.50s | D1 |

三条任务同时开始、同时结束，总耗时 5.5 秒；串行需要约 15 秒。约 2 秒的额外开销来自子进程启动（spawn 要重新 import 包）。

### 幂等与重试

- **重复上报**：`complete()` 只在任务处于 `RUNNING` 时落库，超时重发不会再写第二条结果。
- **注册重试**：Agent 启动时若服务未就绪（实测遇到过 502），注册最多重试 5 次。

### 应用配置

平台本身不存应用，用例需要指明测哪个 App。为此引入 `apps.yaml` 注册表：

```yaml
apps:
  your_app:
    package: com.yourcompany.yourapp
    apk: build/yourapp-release.apk   # 需要平台装包时才用
```

用例写 `app: {name: your_app}`，包名只在一处维护；仍支持直接写 `app.package` 覆盖注册表。加载顺序：显式字段 > 注册表 > 报错。

配套修复：`install: true` + `clearData: true` 之前只打日志不清数据，现在会真正执行 `adb shell pm clear <package>`。

## 验收命令

```powershell
# 单测（37 条，含子进程用例）
.venv\Scripts\python -m pytest -q

# 持久化联调：起服务 → 建任务 → 跑 Agent → 重启服务后数据仍在
$env:PYTHONPATH='src'; $env:AT_DB_URL='sqlite:///at-e2e.db'
.venv\Scripts\python -m uvicorn at.server:app --port 8767
```

## 下一步（M2）

1. 报告服务与附件存储（截图/录屏/logcat 落 MinIO 或本地目录）
2. 包管理（APK 上传、版本、安装）
3. Git 同步用例仓库
4. 定时任务与 CI Webhook
5. 前端三屏：设备看板 / 任务列表 / 报告详情
