# YAML 用例规范

本文件是**唯一权威**的用例格式定义。与 `docs/specs/…design.md` 第 6 章冲突时，以本文件为准（那里的部分能力尚未实现，见文末「与设计文档的差异」）。

---

## 1. 存放与组织

```
cases/
├── login/
│   ├── login_sms.yaml
│   └── login_password.yaml
├── order/
│   └── create_order.yaml
└── suites/
    ├── smoke.yaml
    └── daily.yaml
```

- 一个 `.yaml` 文件 = 一条用例。
- `suites/` 下的文件是**用例集合**，格式不同（见 §9）。
- 用例随代码进 Git，平台只读不写。

## 2. 顶层字段

| 字段 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `name` | 是 | — | 用例名，报告与趋势里显示 |
| `description` | 否 | `""` | 说明 |
| `app` | 是 | — | 被测应用，见 §3 |
| `vars` | 否 | `{}` | 变量表，见 §6 |
| `tags` | 否 | `[]` | 标签，用于筛选与套件组织 |
| `timeout` | 否 | 无 | 整条用例超时，**毫秒**；超时记为 `TIMEOUT` |
| `device` | 否 | `{}` | 设备筛选条件，见 §4 |
| `steps` | 是 | — | 步骤列表，不能为空 |
| `hooks` | 否 | `{}` | 钩子，目前只支持 `onFail` |

## 3. app

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 二选一 | 引用仓库根 `apps.yaml` 中的键 |
| `package` | 二选一 | 直接写包名；**优先级高于 `name`** |
| `install` | 否 | `true` 时先装包 |
| `clearData` | 否 | 安装后执行 `pm clear`（需要能确定 package） |
| `apk` | 否 | APK 路径；`install: true` 且注册表没给 `apk` 时必填 |

```yaml
app:
  name: demo            # 推荐：包名在 apps.yaml 集中维护
```

```yaml
app:
  package: com.demo.app # 直接指定，或用来覆盖注册表
  install: true
  clearData: true
  apk: build/demo.apk
```

## 4. device（设备筛选）

| 字段 | 说明 |
|---|---|
| `labels` | 标签匹配，键值相等；值支持 `">=版本号"` 比较 |
| `platform` | 默认 `android`，一期只有 android |
| `id` | 指定具体设备 id（形如 `host:serial`） |

```yaml
device:
  labels:
    os: ">=12"
```

匹配不到设备的任务会在队列里等待，直到有设备满足或超时。

## 5. steps（动作）

每一步是「一个动作键 + 可选控制键」：

```yaml
- tap: {text: "登录"}
- wait: {text: "请输入手机号", timeout: 8000}
- screenshot: 首页
```

### 5.1 动作一览

| 动作 | 参数 | 说明 |
|---|---|---|
| `launch` | 无（写 `true`） | 启动 `app.package` |
| `stop` | 无（写 `true`） | 强制停止应用 |
| `tap` | 定位符 | **先等元素出现**再点击 |
| `tapIfExists` | 定位符 + `timeout` | 元素出现才点，没出现就跳过；用于权限弹窗、隐私协议这类不确定的浮层 |
| `input` | 定位符 + `value` | 点击元素后输入文本 |
| `wait` | 定位符 + `timeout` | 等待元素出现 |
| `assert` | 定位符 + `timeout` | 语义为断言，行为同 `wait` |
| `swipe` | `from: {x, y}` + `to: {x, y}` | 滑动 |
| `back` | 无（写 `true`） | 返回键；软键盘打开时只收起键盘，不退出页面 |
| `screenshot` | `value`（截图名） | 存进结果 `artifacts`，键为 `screenshot:<名字>` |
| `logcat` | `value`（行数，默认 200） | 抓取日志 |
| `recordVideo` | 无（写 `true`） | 录屏，跑完存 `artifacts.video` |
| `sleep` | `value`（秒） | 固定等待，仅用于调试 |

### 5.2 控制键（可与任意动作并列）

| 键 | 类型 | 说明 |
|---|---|---|
| `timeout` | 毫秒 | 本步超时，默认 10000 |
| `retry` | `{times, interval}` | 重试次数与间隔（毫秒）；仅建议用于幂等动作 |
| `continueOnFail` | bool | 失败后继续执行后续步骤，默认 `false` |
| `description` | string | 步骤说明，仅用于阅读 |

```yaml
- assert:
    text: "首页"
  timeout: 10000
  retry: {times: 2, interval: 500}
  description: 登录成功进入首页
```

## 6. 变量

```yaml
vars:
  phone: "13800000000"
steps:
  - input: {text: "请输入手机号", value: "${phone}"}
```

- 语法 `${变量名}`；整串就是一个变量时**保留原始类型**（数字仍是数字）。
- `${ENV.NAME}` 读环境变量。
- 未定义的变量在加载期直接报错，不会跑到一半才失败。

## 7. 定位符

定位符写在动作参数里，键名固定：

| 键 | 说明 | 状态 |
|---|---|---|
| `id` | resourceId | 支持 |
| `text` | 文本 | 支持 |
| `accessibilityId` / `accessibility_id` | content-desc | 支持 |
| `xpath` | XPath | 支持 |
| `image` | 图像识别 | **未实现**，写了会报错 |

一个步骤里只写一个定位键。优先级（多个都写时）：`id` > `text` > `accessibilityId` > `xpath` > `image`。

**关于 `id` 的写法**：只写控件名即可（`btn_login`），驱动会自动补成
`.*:id/btn_login$` 的正则匹配；也可以写全 `com.xxx.yyy:id/btn_login`。
（uiautomator2 的 `resourceId=` 本身要求全名，短名匹配不到，这一层由驱动处理。）

## 8. 失败与取证

- 断言/等待失败 → `CASE_FAIL`，用例中止（除 `continueOnFail`）。
- 用例失败时自动执行 `onFail` 钩子，并**兜底**采集：截图、控件树、logcat。
- 环境问题（装包失败、设备掉线）→ `ENV_FAIL`，不计入用例通过率。

## 9. suite 文件

```yaml
name: smoke
parallelism: 1
device:
  labels: {os: ">=12"}
cases:
  - ../cases/login_smoke.yaml
  - ../cases/app_launch.yaml
```

| 字段 | 说明 |
|---|---|
| `name` | 套件名 |
| `cases` | 用例路径列表，相对 suite 文件解析 |
| `parallelism` | 并行度 |
| `device` | 套件级设备筛选，被用例自己的 `device` 覆盖 |

> 注意：当前 HTTP 接口 `POST /api/tasks` 接收的是 `case_paths` 列表，**suite 文件还没接入调度**，属于待实现项。

## 10. 校验

```powershell
.venv\Scripts\python scripts\case_validate.py                # 校验 examples/cases
.venv\Scripts\python scripts\case_validate.py path/to/cases  # 校验目录
```

校验内容：YAML 结构、动作是否合法、定位符是否缺失、`input` 是否带 `value`、`swipe` 坐标、`sleep` 参数、钩子是否被支持。

能提前发现的问题不要留到真机上跑几十秒才知道。

## 11. 完整示例

```yaml
name: 登录主流程
description: 手机号验证码登录冒烟
app:
  name: demo
  install: false
  clearData: false
vars:
  phone: "13800000000"
tags: [smoke, P0]
timeout: 120000
device:
  labels:
    os: ">=12"
steps:
  - launch: true
  - tap: {text: "登录"}
  - wait: {text: "请输入手机号", timeout: 8000}
  - input: {text: "请输入手机号", value: "${phone}"}
  - tap: {id: "btn_login"}
  - assert: {text: "首页", timeout: 10000}
  - screenshot: 首页
hooks:
  onFail:
    - screenshot: fail
    - logcat: 200
```

## 12. 与设计文档的差异

设计文档第 6 章还提到以下能力，**当前实现不支持**，写了会被忽略或报错：

| 设计文档中的能力 | 现状 |
|---|---|
| `image` 图像定位 | 解析层接受，驱动层报「暂不支持」 |
| `toast` 断言 | 未实现 |
| 图像相似度断言 | 未实现 |
| `hooks.onStart` / `hooks.onFinish` | 解析但不执行（校验脚本会告警） |
| suite 驱动调度 | suite 文件可解析，未接入任务接口 |

后续实现时，先改本文件再改代码，避免文档再次漂移。
