# WorkflowAppRuntime 接口文档

## 文档目的

本文档说明当前已经公开的 WorkflowAppRuntime REST API、状态语义和稳定返回字段。

本文档描述当前已经公开的 WorkflowAppRuntime 行为，包括 start/stop/restart、instances、execution policy、版本选择和 revision/generation 追溯。

## 当前版本管理边界

Runtime 通过不可变 `WorkflowRuntimeRevision` 选择准确的 `WorkflowAppVersion`。修改或发布 Workflow App 不会自动改变已有 Runtime；运维侧停止 Runtime、停用绑定 Trigger、使用 generation CAS 选择版本并重新启动后，Runtime id、TriggerSource id、调用地址和 SDK Runtime key 保持不变。

受管节点包的当前可执行性独立查询 `GET /api/v2/workflows/app-versions/{workflow_app_version_id}/execution-status?project_id=...`，需要 `workflows:read`。若 `review_required=true`，原发布和实例绑定保持不变。更换界面不会改变执行身份。依赖失配、停止确认和恢复流程见[切换与复核](../nodes/node-pack-backend.md)。

新调用应使用 `workflow_app_version_id` 创建 Runtime。v1 兼容期仍接受 `application_id`，但两个字段必须且只能提供一个；旧路径会固定当时快照并立即迁移到版本/revision 结构，不会让 Runtime 追随草稿。

## 当前公开范围

- POST /api/v1/workflows/app-runtimes
- GET /api/v1/workflows/app-runtimes
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}
- DELETE /api/v1/workflows/app-runtimes/{workflow_runtime_id}
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/events
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/continuations
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/continuations/{step_id}/confirm
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/continuations/{step_id}/reconcile
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/start
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/stop
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/restart
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/health
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/devices/actions
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/instances
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/revisions
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/revisions/{workflow_runtime_revision_id}
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/select-version
- /ws/v1/workflows/app-runtimes/events
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/preview-snapshot
- /ws/v1/workflows/app-runtimes/preview

预览观察通道与业务调用独立，使用实际发布图、仅显示后续执行结果。消息、客户端确认和容量边界见 [Runtime 预览监视](workflow-runtime-preview.md)。

## 长任务续接

以上三个续接接口均要求实例在当前用户可见的项目内，并具有 `tasks:read` 权限。

| 操作 | 工作流权限 | 行为 |
|---|---|---|
| GET continuations | `workflows:read` | 返回 `steps` 列表，已完结的防重记录不显示 |
| POST confirm | `workflows:write` | 只处理 `confirm` 状态。任务尝试成功且实例就绪后执行后续分支，不重新提交任务 |
| POST reconcile | `workflows:read`、`workflows:write` | 核对原提交或后续执行的终态，返回 `state`、`run_id`、`result`。不执行任何分支 |

原分支回执缺失时核对 `submission_id`，已派发后结果未知时核对 `run_id`。没有对应执行证据时保留原状态。详见[完成入口和异常恢复](../architecture/workflows/workflow-entries.md)。

## 资源定位

- WorkflowAppRuntime 表示一份已发布应用的稳定长期运行身份。
- runtime revision 引用不可变 Application/Template 发布快照；如果提供 execution_policy_id，还会额外固定 execution policy snapshot。
- runtime 返回会额外补 application_summary 和 template_summary 两个用于图编排界面的一跳摘要，减少控制面二次请求。
- 当前仍采用单 runtime 单实例单进程模型，已经公开 restart 和 instances，但不公开 scale。
- runtime worker 提供 start、stop、health 和执行宿主能力；sync invoke、async WorkflowRun 和 Trigger 调用都在请求开始时固定同一份 active revision。

## 接口入口

- 版本前缀：/api/v1
- 资源分组：/workflows
- 资源路径：/api/v1/workflows/app-runtimes
- 稳定规则：amvision.workflow-app-runtime.v1

## 鉴权规则

- create、start、stop、restart、delete、select-version、devices/actions 需要 workflows:write
- list、get、events、health、instances、revisions 需要 workflows:read
- /ws/v1/workflows/app-runtimes/events 需要 workflows:read

## 状态语义

### desired_state

- stopped：期望 runtime 未运行
- running：期望 runtime 已运行

### observed_state

- stopped：当前没有活动 worker 进程
- running：worker 已启动并完成 snapshot 装载
- failed：worker 启动失败、健康检查失败，或超时 worker 被隔离后尚未完成进程替换

补充说明：

- 领域状态机内部允许 starting 和 stopping；HTTP start/stop 是同步控制接口，返回时通常已经落到 running、stopped 或 failed。
- health 接口会刷新 observed_state、heartbeat_at、worker_process_id 和 loaded_snapshot_fingerprint。
- invoke 超时只把对应 WorkflowRun 记录为 timed_out；旧 worker 会被强制终止。desired_state 仍为 running 时，监督器会创建新进程并记录 runtime.recovered，恢复完成后 runtime 回到 running。

## 稳定字段

| 字段 | 说明 |
| --- | --- |
| format_id | 固定为 amvision.workflow-app-runtime.v1 |
| workflow_runtime_id | runtime 资源 id |
| project_id | 所属 Project id |
| application_id | 来源 FlowApplication id |
| display_name | 展示名称 |
| application_snapshot_object_key | 固定 application snapshot 的 object key |
| template_snapshot_object_key | 固定 template snapshot 的 object key |
| execution_policy_snapshot_object_key | 固定 execution policy snapshot 的 object key，可为空 |
| active_revision_id | 最后一次成功启动并确认 fingerprint 的 revision id，可为空 |
| desired_revision_id | 下一次 start 应加载的 revision id，可为空 |
| revision_generation | Runtime 当前 CAS generation，从 1 开始；旧异常数据恢复前可为 0 |
| desired_state | 当前期望状态 |
| observed_state | 当前观测状态 |
| request_timeout_seconds | 默认同步调用超时秒数 |
| heartbeat_interval_seconds | worker 主动 heartbeat 周期秒数 |
| heartbeat_timeout_seconds | 控制面判定 heartbeat 超时的秒数 |
| created_at | 记录创建时间 |
| updated_at | 最近一次状态更新或健康刷新时间 |
| created_by | 创建主体 id，可为空 |
| updated_by | 最近一次 start、stop、restart 或 create 的主体 id，可为空 |
| application_summary | 绑定 application 的一跳摘要，可为空 |
| template_summary | 绑定 template 的一跳摘要，可为空 |
| last_started_at | 最近一次成功 start 时间，可为空 |
| last_stopped_at | 最近一次 stop 时间，可为空 |
| heartbeat_at | 最近一次 worker 心跳时间，可为空 |
| worker_process_id | 当前 worker 进程 id，可为空 |
| loaded_snapshot_fingerprint | 当前 worker 已装载的 snapshot 指纹，可为空 |
| last_error | 最近一次错误摘要，可为空 |
| health_summary | 健康附加信息；当前至少包含 mode |
| metadata | 创建时附加元数据；当绑定 execution policy 时还会补写 metadata.execution_policy 摘要 |

## POST /api/v1/workflows/app-runtimes

- Content-Type：application/json
- 成功状态码：201 Created
- 返回完整 WorkflowAppRuntime 规则

### 请求体字段

- project_id：必填，所属 Project id
- workflow_app_version_id：新调用必填，准确的 published WorkflowAppVersion id
- application_id：旧 API 兼容字段；与 workflow_app_version_id 必须且只能提供一个
- execution_policy_id：可选，引用一条已保存 WorkflowExecutionPolicy
- display_name：可选，展示名称
- request_timeout_seconds：可选；未提供且存在 execution policy 时取 policy.default_timeout_seconds，否则默认 60
- heartbeat_interval_seconds：可选；worker 主动 heartbeat 周期秒数，默认 5
- heartbeat_timeout_seconds：可选；控制面判定 heartbeat 超时秒数，默认 15，且必须大于 heartbeat_interval_seconds
- metadata：可选，附加元数据；可通过 `metadata.default_execution_metadata` 设置该 runtime 的默认调用策略，例如 `workflow_run_record_mode`、`return_timing_metadata_enabled` 和 `return_node_timings_enabled`

### 最小请求 JSON

```json
{
  "project_id": "project-1",
  "workflow_app_version_id": "workflow-app-version-1",
  "execution_policy_id": "runtime-default-policy",
  "display_name": "Inspection Runtime",
  "heartbeat_interval_seconds": 5,
  "heartbeat_timeout_seconds": 15,
  "metadata": {
    "line_id": "line-1",
    "default_execution_metadata": {
      "workflow_run_record_mode": "minimal",
      "return_timing_metadata_enabled": false,
      "return_node_timings_enabled": false,
      "trace_level": "none",
      "retain_trace_enabled": false,
      "retain_node_records_enabled": false
    }
  }
}
```

### default_execution_metadata 约定

- `workflow_run_record_mode=minimal`：生产默认值；同步调用只在完成后写一条轻量记录，保留公开 App Result 和必要状态，不保存输入、内部 template 输出和节点记录。公开结果用于异步查询和服务重启后的结果读取。
- `workflow_run_record_mode=full`：显式调试选项，适合低频 HTTP 调用和确实需要完整历史追踪的场景。
- `workflow_run_record_mode=none`：同步调用不写 WorkflowRun 数据库记录，适合只关心实时返回的极简链路；异步 run 不能使用。
- `return_timing_metadata_enabled=false` 和 `return_node_timings_enabled=false` 是生产默认值。需要排查性能时再打开，返回体才会包含 `timings` 和 `node_timings`。
- `trace_level=none` 和 `retain_trace_enabled=false` 时，每次正式调用不会创建或追加 `events.jsonl`。`WorkflowAppRuntime` 自身的 start、stop、异常恢复和 heartbeat 属于低频生命周期健康记录，不进入单次图执行热路径。

### 最小响应 JSON

```json
{
  "format_id": "amvision.workflow-app-runtime.v1",
  "workflow_runtime_id": "workflow-runtime-1",
  "project_id": "project-1",
  "application_id": "inspection-app",
  "display_name": "Inspection Runtime",
  "application_snapshot_object_key": "workflows/runtime/app-runtimes/workflow-runtime-1/application.snapshot.json",
  "template_snapshot_object_key": "workflows/runtime/app-runtimes/workflow-runtime-1/template.snapshot.json",
  "execution_policy_snapshot_object_key": "workflows/runtime/app-runtimes/workflow-runtime-1/execution-policy.snapshot.json",
  "active_revision_id": null,
  "desired_revision_id": "workflow-runtime-revision-1",
  "revision_generation": 1,
  "desired_state": "stopped",
  "observed_state": "stopped",
  "request_timeout_seconds": 60,
  "heartbeat_interval_seconds": 5,
  "heartbeat_timeout_seconds": 15,
  "created_at": "2026-05-08T12:00:00Z",
  "updated_at": "2026-05-08T12:00:00Z",
  "created_by": "operator-1",
  "updated_by": "operator-1",
  "application_summary": {
    "project_id": "project-1",
    "application_id": "inspection-app",
    "display_name": "Inspection App",
    "description": "",
    "created_at": "2026-05-08T11:58:00Z",
    "updated_at": "2026-05-08T11:58:00Z",
    "created_by": "operator-1",
    "updated_by": "operator-1",
    "template_id": "inspection-template",
    "template_version": "1.0.0"
  },
  "template_summary": {
    "project_id": "project-1",
    "template_id": "inspection-template",
    "template_version": "1.0.0",
    "display_name": "Inspection Template",
    "description": "",
    "created_at": "2026-05-08T11:57:00Z",
    "updated_at": "2026-05-08T11:57:00Z",
    "created_by": "operator-1",
    "updated_by": "operator-1"
  },
  "last_started_at": null,
  "last_stopped_at": null,
  "heartbeat_at": null,
  "worker_process_id": null,
  "loaded_snapshot_fingerprint": null,
  "last_error": null,
  "health_summary": {},
  "metadata": {
    "line_id": "line-1",
    "execution_policy": {
      "execution_policy_id": "runtime-default-policy",
      "policy_kind": "runtime-default",
      "trace_level": "none",
      "retain_node_records_enabled": false,
      "retain_trace_enabled": false,
      "snapshot_object_key": "workflows/runtime/app-runtimes/workflow-runtime-1/execution-policy.snapshot.json"
    }
  }
}
```

## GET /api/v1/workflows/app-runtimes

- 需要显式提供查询参数 project_id
- 返回当前 Project 下的 WorkflowAppRuntime 列表
- 列表项返回完整 WorkflowAppRuntime 规则，不只返回摘要字段；其中包含 application_summary 和 template_summary 两个一跳摘要

## GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}

- 返回单条 WorkflowAppRuntime 的当前持久化记录
- 不会主动刷新 worker 健康状态；如果需要最新 process_id、heartbeat_at 或 fingerprint，应调用 health 接口

## GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/revisions

- 使用 `offset` 和 `limit` 分页返回该稳定 Runtime 的版本选择历史，按 generation 倒序核对升级、失败和回滚顺序；`limit` 默认采用统一列表页大小
- 响应头返回 `x-total-count`、`x-has-more`，存在下一页时同时返回 `x-next-offset`
- revision 状态为 `staged`、`active`、`retired` 或 `failed`
- 每条记录包含 `workflow_app_version_id`、`generation`、`expected_snapshot_fingerprint`、激活/失败时间和错误摘要
- 单条读取使用 `GET /revisions/{workflow_runtime_revision_id}`

## POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/select-version

升级和回滚共用该接口。请求示例：

```json
{
  "workflow_app_version_id": "workflow-app-version-2",
  "expected_generation": 1,
  "allow_breaking_contract": false,
  "breaking_change_reason": null
}
```

成功只创建新的 staged revision、增加 generation 并更新 desired pointer，不隐式启动 worker，也不隐式停用/启用 Trigger。调用前必须满足：

- Runtime 的 desired/observed state 均为 stopped
- 不存在活动 WorkflowRun
- 所有绑定 Trigger 已 disabled 且 stopped
- `expected_generation` 与当前 generation 一致
- 公开契约兼容；破坏性变化需要显式 override 和原因
- 即使显式 override，已有 Trigger 输入输出映射失效时仍拒绝切换

下一次 start 校验 worker 实际加载 fingerprint 后才把 staged revision 改为 active。启动失败会把目标 revision 标记 failed，并保留最后成功 active revision；恢复时需要显式处理并重新 start，不会静默切换。

## DELETE /api/v1/workflows/app-runtimes/{workflow_runtime_id}

- 成功状态码：204 No Content
- 如果 Runtime 仍绑定 TriggerSource，返回 409；必须先删除 TriggerSource
- 如果 Runtime 当前仍持有活动 WorkflowRun，返回冲突，要求先完成或取消当前执行
- 如果 runtime 当前仍有活动 worker 进程，当前会先停止 worker，再删除持久化记录
- 删除会物理清理 Runtime、全部 revision、属于该 Runtime 的 WorkflowRun 数据库行，以及 Runtime/Run 磁盘目录；WorkflowAppVersion 保留
- 文件先同步移入删除暂存区；数据库提交失败时恢复，下次启动会恢复中断删除或完成已提交清理
- 删除后再次读取同一 runtime 会返回 404

## GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/events

- 成功状态码：200 OK
- 需要 workflows:read
- 当前支持查询参数 after_sequence 和 limit；只返回 sequence 更大的事件，并按升序截取前 N 条
- 适合查看 runtime 生命周期和恢复游标对应的历史事件

### 当前稳定事件类型

- runtime.created
- runtime.started
- runtime.stopped
- runtime.restarted
- runtime.heartbeat_timed_out
- runtime.heartbeat_recovered
- runtime.failed

### 最小事件语义

- sequence：单条 WorkflowAppRuntime 内递增序号，从 1 开始
- event_type：事件类型
- created_at：事件写入时间
- message：面向人读的摘要信息
- payload：结构化摘要；当前至少包含 desired_state、observed_state、health_summary、heartbeat_interval_seconds 和 heartbeat_timeout_seconds，必要时补 worker_process_id、heartbeat_at、loaded_snapshot_fingerprint、last_error
- `/ws/v1/workflows/app-runtimes/events` 的 replay 和 live 事件使用同一套平铺 payload，不再额外包一层 `payload.data`

## POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/start

- 成功状态码：200 OK
- 返回更新后的 WorkflowAppRuntime 规则
- 接口返回时通常已经落到 observed_state=running 或 observed_state=failed

## POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/stop

- 成功状态码：200 OK
- 返回更新后的 WorkflowAppRuntime 规则
- stop 成功后通常会把 worker_process_id 清空，并把 observed_state 落到 stopped

## POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/restart

- 成功状态码：200 OK
- 返回更新后的 WorkflowAppRuntime 规则
- 当前语义固定为先停止当前单实例 worker，再重新加载同一组固定 snapshot
- restart 后通常会刷新 last_started_at、last_stopped_at、heartbeat_at、worker_process_id 和 loaded_snapshot_fingerprint

## GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/health

- 成功状态码：200 OK
- 返回刷新后的 WorkflowAppRuntime 规则
- 当前重点字段：observed_state、heartbeat_at、worker_process_id、loaded_snapshot_fingerprint、last_error、health_summary

### 运行实例的设备状态

`GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/health` 的 `health_summary.worker_resources` 沿用当前 Worker 心跳。实例处于 `running` 只表示进程状态。设备故障不必然引起进程重启，空闲时没有新图像也不代表断线。

- `active_count` 统计受监督的在途资源操作，`expired_operation` 为首个超期或不可恢复的操作名。出现 `failure_kind=resource_failure` 时表示后台回收或监督失败。两种情况均禁止继续复用该 Worker。
- `devices` 为可选数组。未上报、无设备时省略，旧客户端可继续忽略。新客户端仅解析识别的 `format_id`。每个实例最多保留 32 条记录，设备注销后移除。
- 每条记录使用 [`amvar.runtime-device-status.v1`](../../backend/contracts/workflows/device_status.py)。记录在本实例内按设备提供方及序列号识别。比对两个实例时还需核对 Runtime ID、修订代次和 Worker 身份。

| 字段 | 含义 |
| --- | --- |
| `provider`、`serial_number`、`model`、`transport`、`connection_id` | 提供方、设备序列号、型号、接口和连接标识（离线时可能保留上次连接标识）。连接标识不可用作会话凭据 |
| `state` | `connecting` 连接中，`idle` 空闲，`leased` 使用中，`checking` 检查中，`backoff` 退避，`blocked` 待人工复位，`released` 已手动释放，`stopping` 停止中，`closed` 已关闭 |
| `state_token`、`actions` | 本次状态的标识、当前允许的操作列表。缺少标识、列表缺失或为空时只读。标识不提供权限 |
| `available`、`waiting_external` | 快照生成时是否可借用、是否在等待外部事件 |
| `detection` | `poll` 轮询，`callback+poll` 异常回调与轮询 |
| `last_probe_at`、`last_frame_at`、`next_retry_at` | 最近探测、最近成功帧、计划下次尝试的带时区 ISO 时间，暂无记录时为 `null` |
| `reconnect_attempts`、`reconnect_count`、`consecutive_failures` | 重连累计尝试次数、成功次数、当前连续失败次数 |
| `last_stage`、`last_error`、`sdk_code` | 最近故障阶段、原因及驱动错误码。恢复后可保留历史诊断 |

工作台从「运行实例详情 → 诊断」查看设备状态。打开详情后，状态订阅跟随该实例，关闭后回到当前选中行。实例已停止、被隔离或心跳超期时，设备快照只作历史参考。Worker 主机时间与浏览器时间应保持同步，浏览器无法确认时间有效时不显示可借用。健康接口不发起设备探测，快照不能作为实时布防许可、外部触发就绪信号或重拍依据。

## POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/devices/actions

仅用于当前项目可见的正式运行实例。调用方须具备 `workflows:write`，从同一次 `GET /health` 响应选取设备和实例身份，并在人工确认后提交。每次请求只操作一台已登记设备。无法借此登记新设备、修改发布配置或运行工作流。

| 必填字段 | 规则 |
| --- | --- |
| `format_id` | 固定为 `amvar.runtime-device-action.v1` |
| `workflow_runtime_revision_id`、`runtime_generation`、`worker_instance_id` | 依次取健康响应顶层的 `active_revision_id`、`revision_generation`、`worker_instance_id`。两个 ID 各 1 至 256 字符，代次为正整数 |
| `provider`、`serial_number`、`state_token` | 取自同一条 `health_summary.worker_resources.devices[]`，各 1 至 128 字符 |
| `action` | 必须取自该设备当前的 `actions`，符合 `^[a-z][a-z0-9_-]{0,31}$`。Worker 校验设备当前声明的操作列表 |
| `reason`、`confirmed` | 原因去除首尾空白后 1 至 256 字符，确认值必须为布尔值 `true`。操作原因写入事件，不应包含密钥等敏感信息 |

具体操作、允许状态和恢复条件由提供设备的节点包定义，示例见[海康 MVS 节点包](../../custom_nodes/hikrobot_mvs_nodes/README.md)。服务核对活动修订、快照指纹、代次和 Worker 身份，Worker 在空闲时再次检查设备状态。旧状态标识不能用于重放请求。成功返回 200 和单条 `amvar.runtime-device-status.v1`。

- 缺少身份返回 401，权限不足返回 403，实例不存在或项目不可见返回 404。缺少确认、原因无效或包含额外字段返回 422。
- 实例忙、身份或状态已变化、设备未登记或操作条件不满足时返回 409。Worker 回执异常可能返回 500，超时返回 504。失败后先刷新健康状态并核对设备，禁止自动重试。
- 进入实例控制流程的操作通过 `GET /events` 和实例事件订阅查询。事件类型为 `runtime.device_action_succeeded` 或 `runtime.device_action_failed`。载荷记录鉴权主体 `principal_id`、请求的实例身份、设备、操作和原因，成功记录 `device_state` 与 `available`，失败记录 `error_code`。超时只说明未收到有效回执，设备现场状态仍须核对。

## GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/instances

- 成功状态码：200 OK
- 返回当前 runtime 下面可观测的 instance 列表
- 当前单实例模型下，running 或 failed 且 worker 仍存活时通常返回 1 条；stopped 或已经被清理的 worker 返回空列表
- 当前稳定规则：amvision.workflow-app-runtime-instance.v1

### instances 稳定字段

| 字段 | 说明 |
| --- | --- |
| format_id | 固定为 amvision.workflow-app-runtime-instance.v1 |
| instance_id | 当前单实例 runtime 的逻辑实例 id |
| workflow_runtime_id | 所属 WorkflowAppRuntime id |
| state | 当前观测状态 |
| process_id | 当前 worker 进程 id，可为空 |
| current_run_id | 当前正在执行的 WorkflowRun id；当前同步模型下通常为空 |
| started_at | 当前实例最近一次启动时间，可为空 |
| heartbeat_at | 当前实例最近一次心跳时间，可为空 |
| loaded_snapshot_fingerprint | 当前实例已装载 snapshot 指纹，可为空 |
| last_error | 当前实例最近一次错误摘要，可为空 |
| health_summary | 当前健康附加信息；当前至少包含 mode |

## /ws/v1/workflows/app-runtimes/events

- 需要 workflows:read
- query 参数：workflow_runtime_id 必填；after_cursor、limit 可选
- after_cursor 当前直接使用 WorkflowAppRuntime 事件的 sequence
- 连接成功后先返回 workflows.app-runtimes.connected，再持续推送 runtime 增量事件
- 实时推送走 service_event_bus，历史回放与 REST 事件接口共用同一份 `events.jsonl`
- replay 与 live 事件 payload 与 REST 事件规则保持同层字段结构，不再把业务字段包装到 `payload.data`
- Worker 定期上报心跳。正常采样不写入历史。控制面只追加超时 `runtime.heartbeat_timed_out` 和恢复 `runtime.heartbeat_recovered` 等变化事件。
- 在本地文件根目录下打开 `workflows/runtime/app-runtimes/<实例编号>/events.jsonl` 可直接查看 UTF-8 日志。每行一条，按序号追加。旧开发日志不导入，新文件从 1 开始，升级开发环境后从头获取游标。

## 当前不公开的扩展项

- min/max instance 扩缩容控制
- activation_mode、restart_policy

## 与其他资源的关系

- WorkflowAppRuntime 是 [docs/api/workflow-runs.md](workflow-runs.md) 的宿主资源。
- 当前同步调用入口仍挂在 runtime 下：POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/invoke。
- 同步调用不进入工作流任务队列。目标实例处于生命周期操作或已有调用持有执行权时，返回 HTTP 409，错误码为 `workflow_runtime_busy`，`error.details.busy_phase` 为 `runtime_lifecycle` 或 `execution`。服务端不会等到空闲后补发。调用方收到明确拒绝后，可根据下一次业务触发重新调用。网络中断或超时可能发生在设备动作之后，必须先核对执行与设备状态，不能按未执行处理。不同实例分别准入，共享设备仍受设备占用规则约束。
- 同步调用和异步 run 可以分别通过 `POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/invoke/upload` 与 `POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/runs/upload` 提交 multipart。除兼容的 `dataset-package.v1` 外，当前入口支持 `image-ref.v1`、`file-ref.v1` 和 `file-refs.v1` 流式上传，并可通过 `input_bindings_json` 同时提交 JSON、文本、Base64 图片或已有 ObjectStore 引用。
- WorkflowAppRuntime create 当前可以引用 [docs/api/workflow-execution-policies.md](workflow-execution-policies.md) 中的 execution_policy_id，并返回 execution_policy_snapshot_object_key。
- 编辑态试跑见 [docs/api/workflow-preview-sessions.md](workflow-preview-sessions.md)。

## invoke 输入输出约定

- invoke 请求体中的 `input_bindings` 按 application `binding_id` 组织，而不是按 template `input_id` 或节点 id 组织。
- `image-ref.v1` 的 ObjectStore 形状是 `{"transport_kind": "storage", "object_key": "projects/{project_id}/inputs/source.jpg", "media_type": "image/jpeg"}`；长期输入资产应进入 `projects/{project_id}/inputs/...`，请求期临时输入应进入 `runtime/inputs/{consumer}/{request_id}/...`。如果省略 `transport_kind`，当前实现会按 `object_key` 自动识别为 storage 引用。
- 本机磁盘图片使用显式形状 `{"transport_kind": "local-path", "local_path": "C:\\vision\\inputs\\source.bmp", "media_type": "image/bmp"}`。`local_path` 必须是 Runtime worker 所在系统可读的绝对文件路径；该文件只读，不会被 Runtime 清理。多机部署时路径必须在实际执行节点上存在，不能把绝对路径当作 ObjectStore key。
- `image-base64.v1` 常见 JSON 形状是 `{"image_base64": "<base64>", "media_type": "image/png"}`；也支持单行 data URL。
- `image-ref.v1` 在本机受控 adapter 或 TriggerSource 场景下也可以携带 `buffer_ref` 或 `frame_ref`，用于复用 LocalBufferBroker 的 direct mmap 数据面；这类引用只在同机短期有效，不作为长期公开文件引用。
- `value.v1` 常见 JSON 形状是 `{"value": {...}}`。
- `text.v1` 常见 JSON 形状是 `{"text": "lot-20260830", "media_type": "text/plain", "charset": "utf-8"}`。
- `file-ref.v1` 和 `file-refs.v1` 可以在 JSON 中提交经过 Project、checksum 和 immutable version 校验的 ObjectStore 引用，也可以通过 multipart 流式上传。`file-refs.v1` 使用重复同名文件字段保留顺序。
- multipart 文件字段名必须等于 binding id；`image-ref.v1`、`file-ref.v1` 和 `file-refs.v1` 支持文件 part。`image-base64.v1` 仍放入 JSON 或 `input_bindings_json`，不会把上传图片暗中转换为 Base64。
- `dataset-package.v1` 保留现有 zip 上传兼容入口，不改变六类 App Entry 输入的规则。
- invoke 默认返回稳定的 `amvision.workflow-app-result.v1`：`results` 始终按 application output binding_id 组织，成功时 `error=null`，失败时 `results={}` 并返回完整 error。需要平台运行回执时传 `response_mode=run`，需要完整 template_outputs 和 node_records 调试信息时传 `response_mode=debug`。

## 多类型输入当前边界

HTTP Runtime 是通用调用面，当前支持 `image-ref.v1`、`image-base64.v1`、`value.v1`、`text.v1`、`file-ref.v1` 和 `file-refs.v1`。JSON 与 multipart 最终进入同一个输入规范化和 `WorkflowInputValidator`，不根据 binding 名称、扩展名或内容执行隐藏转换。

ZeroMQ 与 local-shared-memory Trigger 是独立的高性能调用面，只映射 `image-ref.v1`、`value.v1` 和 `text.v1`。App 可以同时发布六类输入，但 Trigger capability 不因此扩张。详细矩阵和 .NET SDK 调用边界见 [Workflow App 输入契约](../architecture/workflows/app-inputs.md)。

详细的多类型 binding、wire 形状、streaming ObjectStore、错误、兼容性和 SDK/Trigger 验收规则见 [Workflow App 输入契约](../architecture/workflows/app-inputs.md)。

## 相关文档

- [docs/api/conventions.md](conventions.md)
- [docs/api/workflow-preview-sessions.md](workflow-preview-sessions.md)
- [docs/api/workflow-runs.md](workflow-runs.md)
- [docs/api/workflows.md](workflows.md)
- [docs/api/postman/workflows/README.md](postman/workflows/README.md)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.create.request.json](examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.create.request.json)
- [docs/api/postman/workflow-runtime.postman_collection.json](postman/workflow-runtime.postman_collection.json)
- [docs/architecture/workflows/runtime.md](../architecture/workflows/runtime.md)
- [docs/architecture/workflows/app-versioning.md](../architecture/workflows/app-versioning.md)
