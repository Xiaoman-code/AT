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
| 7 | 单测 37 条全绿 | 完成 |

## 与设计文档的差异

| 设计 | M1 实现 | 原因 | 升级路径 |
|---|---|---|---|
| PostgreSQL 15 | **SQLite** | 本机没有 Docker/PG；30 台单机部署，SQLite 足够 | 设置 `AT_DB_URL=postgresql+psycopg://...`，模型与查询不用改 |
| Redis（队列 + 锁） | **task 表 + 进程内锁** | 同上；锁的语义用租约表表达 | 多实例部署时把 `claim` 换成 `SELECT ... FOR UPDATE` |
| Redis ZSET 打分队列 | `task` 表按 `(priority, created_at)` 排序 | 排序语义完全一致 | 迁移时保持 `claim` 语义即可 |
| 设备五态（含 RELEASING） | 落地 OFFLINE / IDLE / BUSY / QUARANTINE，回收直接回 IDLE | RELEASING 是为清理动作预留，M1 清理是同步的 | M2 引入异步清理时补 |
| 每设备一个常驻进程 | **每任务一个子进程** | 实现更简单、隔离更彻底；任务结束进程即退 | 需要复用连接时改成常驻 worker 池 |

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
