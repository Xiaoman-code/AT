# M0 实现计划与进度

对应设计文档：`docs/specs/2026-12-15-app-test-platform-design.md`（v0.2）

## 目标

在 1 台设备上跑通「YAML 用例 → 执行 → 报告」的完整链路，且整条链路可在无真机环境下用 FakeDriver 验证。

## 交付清单

| # | 交付项 | 状态 |
|---|---|---|
| 1 | 项目结构（src 布局 + pyproject + 入口脚本） | 完成 |
| 2 | 核心类型与异常（`at.types`） | 完成 |
| 3 | `Driver` / `DeviceProvider` 抽象（`at.interfaces`） | 完成 |
| 4 | YAML 用例模型、加载、变量渲染（`at.case`） | 完成 |
| 5 | 执行引擎：步骤分发、重试、失败分类、取证（`at.executor`） | 完成 |
| 6 | `FakeDriver`（离线单测） | 完成 |
| 7 | `U2Driver`（uiautomator2 真机驱动） | 完成，待真机验证 |
| 8 | `at-agent`：注册 / 心跳 / 拉任务 / 执行 / 上报 | 完成 |
| 9 | 控制面 FastAPI + 内存存储 | 完成 |
| 10 | 示例用例与 suite | 完成 |
| 11 | pytest 单测（20 条，全绿） | 完成 |

## 目录结构

```
src/at/
├── types.py        核心数据类型与异常（Server 与 Agent 的公共语言）
├── interfaces.py   Driver / DeviceProvider 两个 Protocol
├── case.py         YAML 用例模型、加载、变量渲染
├── executor.py     执行引擎（动作分发 / 重试 / 失败分类 / 取证）
├── drivers/
│   ├── fake.py     FakeDriver，离线单测与本地联调
│   └── u2.py       U2Driver，uiautomator2 真机实现
├── agent.py        设备侧常驻进程 at-agent
└── server.py       控制面 FastAPI（M0 用内存存储）
```

## 与设计文档的差异（有意为之）

| 设计 | M0 实现 | 原因 |
|---|---|---|
| PostgreSQL + Redis | 内存字典 | 先固定接口形状，M1 换实现不动 Agent |
| 每设备独立子进程 | Agent 内同步执行 | M0 只有单任务，进程模型在 M1 引入 |
| Redis ZSET 队列 | 内存排序列表，同样按 `priority*1e12+ts` 打分 | 打分规则一致，便于平滑迁移 |
| 设备租约 TTL | 无 | M0 单任务不会锁泄漏，M1 必须补 |

**M1 必须补的三件事**：设备锁 TTL、每设备子进程、真实持久化。

## 验收命令

```powershell
# 单测（无需真机）
.venv\Scripts\python -m pytest -q

# 起控制面
.venv\Scripts\python -m at.server

# 起 Agent（dry-run 用 FakeDriver）
.venv\Scripts\python -m at.agent --server http://127.0.0.1:8000 --serial fake-1 --dry-run
```

## 下一步（M1）

1. 设备锁 TTL + 心跳续约
2. 每设备子进程执行
3. SQLAlchemy 落库 + Redis 调度队列
4. 并发调度（多设备并行）
5. 失败重试与 flaky 标记
