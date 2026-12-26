# Workflow TriggerSource API

## 用途

WorkflowTriggerSource 把外部协议事件映射为稳定 WorkflowAppRuntime 调用。它只负责接收、规范化、输入绑定、提交和回执，不执行图内图片转换、模型推理或业务规则。

TriggerSource 绑定稳定 `workflow_runtime_id`。Runtime 通过 revision/generation 切换 Workflow App Version 后，TriggerSource id 和外部 endpoint 不变。

## 当前可运行 adapter

| `trigger_kind` | 作用 |
| --- | --- |
| `zeromq-topic` | ZeroMQ multipart/JSON 事件与本机图片高速数据面 |
| `local-shared-memory` | 同机 .NET SDK 通过 LocalBuffer + 全局 mailbox 进行低复制同步图片调用 |
| `plc-register` | Modbus TCP 寄存器轮询、条件匹配和 Workflow 提交 |
| `directory-poll` | 周期目录扫描、稳定期过滤、checkpoint 和批量提交 |
| `directory-watch` | 本地目录新增、修改、删除变化的固定窗口有界通知 |

schema 可以识别其他预留 kind，但未注册 adapter 的 TriggerSource 无法 enable，并会返回明确配置错误。未注册类型不能写成已支持。

`directory-watch` 默认按首次匹配变化锚定 3 秒固定窗口，每个到期非空窗口提交一次普通异步 Trigger 调用。事件最多携带 10 个最近变化路径样本，并受 64 KiB JSON 硬上限保护。它不维护文件批次、checkpoint 或待处理队列，不查询和等待上一轮 WorkflowRun。样本只用于诊断，Workflow 必须通过 `Directory Latest File` 或 `Directory Scan` 读取执行时的真实目录状态。完整契约和边界见[目录变化 Trigger](../architecture/workflows/directory-watch-trigger.md)。

## 管理接口

```text
POST   /api/v1/workflows/trigger-sources
GET    /api/v1/workflows/trigger-sources/configuration/capabilities?project_id=...
POST   /api/v1/workflows/trigger-sources/configuration/directory-check
POST   /api/v1/workflows/trigger-sources/configuration/creation-result
GET    /api/v1/workflows/trigger-sources?project_id=...&workflow_runtime_id=...&offset=0&limit=100
GET    /api/v1/workflows/trigger-sources/{trigger_source_id}
PATCH  /api/v1/workflows/trigger-sources/{trigger_source_id}/configuration
GET    /api/v1/workflows/trigger-sources/{trigger_source_id}/scan-progress
POST   /api/v1/workflows/trigger-sources/{trigger_source_id}/scan-progress
POST   /api/v1/workflows/trigger-sources/{trigger_source_id}/enable
POST   /api/v1/workflows/trigger-sources/{trigger_source_id}/disable
GET    /api/v1/workflows/trigger-sources/{trigger_source_id}/health
DELETE /api/v1/workflows/trigger-sources/{trigger_source_id}
DELETE /api/v1/workflows/trigger-sources/{trigger_source_id}/stopped
```

读取需要 `workflows:read`，创建、启停和删除需要 `workflows:write`；所有操作同时校验 Project 可见性。删除会先停止 adapter，再同步物理删除数据库行和 `workflows/runtime/trigger-sources/{trigger_source_id}/` 状态目录；数据库提交失败时恢复目录并尽力恢复原 enabled adapter，下次启动会收敛中断的文件清理。

列表可按 `search`（名称子串，不区分大小写）、`trigger_kind`（入口类型）、`observed_state`（已记录的运行状态）筛选。多个条件同时生效，先筛选再分页，`X-Total-Count` 返回筛选后的总数。集成列表使用 `include_references=false` 跳过关联应用和实例摘要，并用 `live_trigger_times=true` 读取当前页入口的触发时间。详情仍提供关联资源摘要和独立的实时健康查询。

集成页面使用 `DELETE /{trigger_source_id}/stopped`。服务在运行实例生命周期锁内确认入口已停用、已停止，且适配器已从 supervisor 移除，再清除记录与状态目录。运行中、启停中和状态无法确认时返回冲突或查询错误并保留资源。原删除路径保留先停止适配器再清除的行为，供现有调用方兼容。

高性能 TriggerSource id 使用绑定 Runtime 的完整资源 id，不再使用场景名、测试名或随机短后缀：

- `zeromq-topic`：`zeromq-<workflow-runtime-id>`
- `local-shared-memory`：`local-shared-memory-<workflow-runtime-id>`

例如 Runtime 为 `workflow-runtime-0123456789abcdef0123456789abcdef` 时，两种 id 分别为 `zeromq-workflow-runtime-0123456789abcdef0123456789abcdef` 和 `local-shared-memory-workflow-runtime-0123456789abcdef0123456789abcdef`。

## 在图中配置 PLC 入口

在图内选择外部事件节点，将协议设为 `plc-register`。发布版本后在节点属性中选择目标实例和已发布的 Modbus TCP 读取节点，设置轮询周期、值类型及匹配规则。实例绑定保存在触发入口中，复制图不会占用端口或连接设备。

`transport_config.read_node_id` 引用该发布版本的读取节点。连接、站号和地址由读取节点绑定的测点决定，不能重复指定。创建、编辑、启用和应用包导入预检均检查读取权限、点位与类型长度。图内新建采用异步提交和 `event-only`。停用后编辑可传 `match_rule`，省略则保留原规则。其他协议的编辑请求不接受该字段。

## 编辑已停用的触发入口

`PATCH /{trigger_source_id}/configuration` 需要 `workflows:write`。请求包含 `expected_updated_at`、`expected_runtime_revision_id`、`operation_id`，以及完整的可编辑字段 `display_name`、`transport_config`、`input_binding_mapping`、`result_mapping`、`default_execution_metadata`、`result_mode` 和 `reply_timeout_seconds`。入口 ID、项目、协议及启停状态在该接口中固定。

服务在入口和实例的生命周期锁内复核停用状态、入口更新时间及已发布输入输出定义。入口变化返回 409，`details.reason` 为 `trigger_configuration_changed`。实例版本变化返回 `trigger_runtime_revision_changed`。创建、修改或启用入口时，实例没有有效修订代次会返回 409，原因是 `trigger_runtime_revision_missing`。先在应用详情选定发布版本，再重新核对映射。保存结果不明时，查询入口详情并核对 `metadata.configuration_operation_id`。

详情返回 `runtime_reference_state` 和 `protocol_available`，分别表示关联实例状态和当前协议是否注册。原实例明确不存在时，可在停用后传入同项目的新 `workflow_runtime_id` 并核对新版本映射。旧实例仍存在或不可见时拒绝改绑。

`POST /configuration/directory-check` 需要 `workflows:write`。请求提供项目和服务端绝对目录路径，响应区分可读取、路径无效、目录缺失、访问被拒与其他读取错误。检查只验证当前服务进程的读取能力，不返回目录内容，也不启用入口。

目录轮询的目录路径、隐藏文件、子目录、匹配规则、扩展名、去重依据、最短稳定时间或进度保存设置变化时，接口返回 409，`details.reason` 为 `directory_poll_rules_changed`，并返回 `changes` 和已记录文件数 `recorded_count`。确认使用新规则后，以原版本条件重提并传 `rescan_confirmed: true`。确认后进度复位，下次启用时按新规则扫描。

## 目录轮询的扫描和进度

`GET /{trigger_source_id}/scan-progress` 需要 `workflows:read`。响应包含最近完成扫描的时间、可见文件数、新候选文件数和实际提交文件数，以及扫描进度、已记录文件数和备份可用性。扫描统计独立于工作流运行成功和失败计数。停用后可查询最后完成的扫描。启用进度保存时，`checkpoint_path` 返回当前入口进度文件的完整路径。存在有效进度时，`checkpoint_sequence` 返回已记录的批次序号。当前进度文件不可用且数值来自有效备份时，`checkpoint_from_backup` 为 `true`。

`POST /{trigger_source_id}/scan-progress` 需要 `workflows:write` 和已确认停用状态。提交 `expected_updated_at`、`operation_id`，以及 `action: "restore"` 或 `action: "rescan"`。恢复只接受属于当前入口且规则匹配的服务端备份。重新扫描会重置去重进度，下次启用时已有文件可能再次触发。两种操作完成后入口均保持停用。操作结果待确认时，通过 GET 核对 `operation.operation_id`。

进度沿用入口的本地存储。旧进度文件可在原配置下继续使用，首次写入会补充规则指纹并生成备份。规则变更、恢复和重扫会切换到新的进度目录，旧文件随入口删除。重扫使用独立的批次标识，恢复沿用原批次标识。数据库沿用已有元数据字段。

## 创建请求

以下是当前可运行 schema。`result_mapping` 只保存有序 `result_bindings`；提交模式、结果模式、回复超时和确认策略只使用顶层字段。

新建向导按能力接口返回的 `trigger_kinds` 显示已注册的 ZeroMQ、本机共享内存、目录监听和目录轮询协议。ZeroMQ 图片映射还要求 `zeromq_image_ref=true`。

向导读取运行实例目标 revision 的已发布输入输出定义，目标版本为空时使用当前 revision。创建请求传 `enabled=false` 和可选的 `expected_runtime_revision_id`。服务在 Runtime 生命周期锁内复核版本与协议，变化时返回 HTTP 409，保留表单供重新核对。未传该字段的客户端沿用既有创建规则。

保存结果待确认时，向导用 `POST /configuration/creation-result` 核对原项目、入口和 `creation_request_id`，并验证返回的实例、协议和版本。接口需要 `workflows:write`。入口的创建锁仍被占用时继续显示待确认，客户端只核对原请求。服务确认原请求未创建入口后会保存终态，随后到达的同主体、同入口、同 UUID 请求返回 409。创建后已删除的入口返回 `removed`。用户可用保留的草稿发起新请求。已确认创建的入口保持停用，可在详情中独立启用。

```json
{
  "trigger_source_id": "zeromq-workflow-runtime-0123456789abcdef0123456789abcdef",
  "project_id": "project-1",
  "display_name": "Line 1 image trigger",
  "trigger_kind": "zeromq-topic",
  "workflow_runtime_id": "workflow-runtime-0123456789abcdef0123456789abcdef",
  "submit_mode": "sync",
  "enabled": false,
  "transport_config": {
    "bind_endpoint": "tcp://127.0.0.1:5555"
  },
  "match_rule": {},
  "input_binding_mapping": {
    "request_image_ref": {
      "source": "payload.request_image_ref",
      "required": false,
      "payload_type_id": "image-ref.v1"
    },
    "request_json": {
      "source": "payload.request_json",
      "required": false,
      "payload_type_id": "value.v1"
    },
    "request_text": {
      "source": "payload.request_text",
      "required": false,
      "payload_type_id": "text.v1"
    }
  },
  "result_mapping": {
    "result_bindings": [
      "inspection_result"
    ]
  },
  "default_execution_metadata": {
    "source": "line-1"
  },
  "ack_policy": "ack-after-run-finished",
  "result_mode": "sync-reply",
  "reply_timeout_seconds": 30,
  "debounce_window_ms": 0,
  "metadata": {}
}
```

## 提交与回执组合

| `submit_mode` | `ack_policy` | `result_mode` |
| --- | --- | --- |
| `sync` | `ack-after-run-finished` | `sync-reply` |
| `async` | `ack-after-run-created` | 普通异步 Trigger 可使用 `accepted-then-query` 或 `event-only`，`directory-watch` 固定使用 `event-only`。目录轮询向导选择通过执行记录查询时需保存执行记录。 |

不支持的组合在创建或 enable 时拒绝。同步调用不排队、不自动重试；Runtime 满载、停止、版本不一致或超时直接返回结构化错误。

## 版本与恢复

- 创建和 enable 时校验 Runtime 当前 revision、version、generation 与公开输入输出契约。
- Trigger 保存验证过的 revision/version/generation/contract fingerprint；Runtime 切版后必须重新校验。
- backend-service 启动先完成 Runtime recovery readiness，再恢复 enabled TriggerSource，避免 adapter 先接流量而 Worker 尚未就绪。
- 旧 generation 或旧 worker epoch 的回调不能污染当前 Runtime。
- disable/delete 在 Supervisor 停止 adapter 后更新持久状态；未完成停止时不假报成功。

## ZeroMQ 图片边界

ZeroMQ adapter 接收 envelope 与图片 bytes，把图片写入 LocalBufferBroker，再向 Workflow 提交 `image-ref.v1`。Workflow 图显式发布 `request_image_ref`，需要兼容 HTTP Base64 时在图内通过 coalesce 节点汇合。

大图热路径不得把图片转成 Base64 JSON。BGR24、mmap、owner/generation/deadline 与槽位回收规则见 [高性能图片数据面](../architecture/platform/image-data-plane.md)。

ZeroMQ reply 统一使用 `amvision.workflow-trigger-result.v1` multipart：Frame 0 是 JSON manifest，后续 0 到 N 帧是按完整物理 identity 去重后的 raw 或 encoded 图片 bytes。当前 .NET SDK 会读取完整 multipart、严格校验帧集合、长度和 checksum，并允许多个逻辑 attachment 共享同一物理帧。本机共享内存 Trigger 已完成源码故障、性能、10,000 次压力和真实业务链验收；真实目标发行环境 24 小时混合 soak 仍是发布门禁。

local-shared-memory 有两个明确的请求操作，共用同一固定 mailbox layout 和 response v1：

- 图片 v1：`PREPARE → LocalBuffer allocation/write → REQUEST`，`WorkflowTriggerPrepareV1.image` 始终必填。
- event-only：直接发布 `amvision.workflow-trigger-event-request.v1` REQUEST，用于 JSON/文本等无图片事件；不执行 PREPARE，不分配输入 LocalBuffer lease，也不创建假图片。

两种操作都使用 TriggerSource `input_binding_mapping`，并在 Runtime 入口执行同一份已发布 App Contract v1 校验。event-only 请求不改变 `result_mode`；`sync-reply`、`accepted-then-query`、`event-only` 仍表示结果交付策略。

## 多类型输入当前边界

ZeroMQ 与 local-shared-memory 是高性能调用面，输入 capability 固定为：

| payload type | ZeroMQ | local-shared-memory | 传输方式 |
| --- | --- | --- | --- |
| `image-ref.v1` | 支持 | 支持 | ZeroMQ 唯一图片 frame 或 LocalBuffer；服务端生成引用 |
| `value.v1` | 支持 | 支持 | envelope/mailbox 中的小型 JSON payload |
| `text.v1` | 支持 | 支持 | envelope/mailbox 中的小型文本 payload |
| `image-base64.v1` | 不支持 | 不支持 | 使用 HTTP Runtime；Trigger 图片 helper 仍生成 `image-ref.v1` |
| `file-ref.v1` | 不支持 | 不支持 | 使用 HTTP Runtime JSON reference 或 multipart upload |
| `file-refs.v1` | 不支持 | 不支持 | 使用 HTTP Runtime JSON reference 或 multipart upload |

图片调用可以同时附带 JSON 和文本。ZeroMQ 无图片事件以及 local-shared-memory event-only 请求可以提交纯 JSON/文本。`input_binding_mapping` 继续按显式 dotted path 生成 Runtime binding，所有结果进入 Runtime 固定 App Contract 和共同 `WorkflowInputValidator`。

TriggerSource 创建、enable 和 Runtime 切版时均按 adapter capability 拒绝不支持的 mapping；前端只展示当前 adapter 可用的公开 binding。`request_image_ref`、`request_json`、`request_text` 是当前高性能 Trigger 的正式 mapping，不自动扩展到 Base64 或文件输入。

普通文件不得复用图片 frame 或 LocalBuffer。高性能 Trigger 不增加文件 staging、额外输入 frame、自动 HTTP fallback 或 payload 类型转换。完整输入契约、.NET SDK 调用边界和验收规则见 [Workflow App 输入契约](../architecture/workflows/app-inputs.md)。

## 结果返回设计与实现边界

当前结果映射 schema 为：

```json
{
  "result_mode": "sync-reply",
  "reply_timeout_seconds": 30,
  "ack_policy": "ack-after-run-finished",
  "result_mapping": {
    "result_bindings": [
      "inspection_result",
      "annotated_image",
      "cropped_images"
    ]
  }
}
```

顶层 `result_mode`、`reply_timeout_seconds` 和 `ack_policy` 是唯一事实源，`result_mapping` 只保存有序 `result_bindings`。当前后端、数据库迁移、前端、.NET SDK 和 checked-in 示例均使用复数契约，不存在旧字段双读或“返回全部 outputs”fallback。`result_bindings` 可以同时选择 JSON、`image-ref.v1` 和 `image-refs.v1`；结果分类只读取已发布 Workflow App Version 的公开输出契约，不递归提升任意 JSON 中的临时图片引用。已选择 JSON 内出现嵌套 memory/buffer/frame ref 时返回 `ephemeral_image_ref_in_json_result`。

Trigger adapter 按能力映射结果：

- `local-shared-memory`：JSON 走 Workflow Trigger mailbox，直接图片走 LocalBuffer BufferRef；.NET 高层 Runner 物化输出后返回统一 `TriggerResult` 并 ACK，低层零复制 lease 持有 reader guard 到 Dispose 后 ACK；
- ZeroMQ Trigger Result v1：Frame 0 是统一 JSON manifest，Frame 1 到 N 传唯一 physical payload 的 raw 或已显式编码图片 bytes；多个逻辑 attachment 可共享 payload/frame，无图片时 N=0；
- PLC、IO、MQTT、目录和定时等 `event-only` Trigger：明确丢弃输出，不建立图片 handoff；
- `accepted-then-query`：不能保存短期 BufferRef；临时图片和绝对路径复制到受管理 ObjectStore，只有同时具有不可变 version、checksum、准确长度和 media type 的 ObjectStore 引用可以直接复用。

同步 adapter 不支持某个已选择 binding 时，在创建、enable 或 Runtime 切版时拒绝配置；不需要返回的 binding 直接不选择，不增加 `discard` 配置。`local-shared-memory` v1 仅支持一张输入图片；当前 Workflow Trigger mailbox 的完整 request wire 上限为 64 KiB，JSON/文本必须在 SDK claim 前按实际序列化长度校验。输出可以包含 0 到 N 张图片。

公开结果统一为 `WorkflowTriggerResultV1`，包含有序 `attachments` 和按 `payload_id` 去重的 `payloads`；attachment 只保存 binding/item 与 payload 引用，physical payload locator 使用带 `kind` 的联合类型：

- `local-buffer`：现有 BufferRef 定位和代次字段加 reader guard locator；权威 owner、pool、deadline 只保存在服务端私有 handoff receipt 中；
- `zeromq-frame`：当前 multipart message 的物理 frame index；多个逻辑 attachment 可以共享同一索引；
- `object-store`：可持久查询的 object key、media type、content length、checksum algorithm/value 和 immutable version。

Workflow worker 内部使用 `PreparedTriggerResult`，其中 logical attachments 通过 `payload_id` 引用去重后的 physical payloads，不包含 ZeroMQ frame index。公开 BufferRef 只负责定位；服务端私有 `LeaseOwnershipReceipt` 才能执行 transfer/release。输入在 WorkflowRun 建立、Runtime/执行器 admission 成功后和 worker submit 前显式执行 `workflow-trigger-write -> workflow-runtime`，每个失败点按当前 receipt 补偿回收。

图片在 worker cleanup 前完成规范化：当前 Run receipt 对应的 BufferRef 可零复制 handoff；foreign/incomplete BufferRef、memory handle 和 FrameRef 按规则复制。storage/local-path 根据 delivery kind 选择 LocalBuffer 物化、不可变 ObjectStore locator 复用或受管理持久化。ZeroMQ 只从 LocalBuffer reader guard、ObjectStore `open_read_snapshot()` 或 adapter 自有不可变 bytes 构建 tracked frame；普通绝对路径没有稳定 reader guard，必须先复制到受控来源。`image-refs.v1` 只按 `items` 返回，顺序先按 `result_bindings`、再按 item；`source_image` 不自动加入。

TriggerSource 的传输资源责任状态保持到协议责任已经安全转移：本机共享内存保持到结果 Dispose/ACK、取消或 deadline 后的安全回收；ZeroMQ 保持到全部已提交 physical frame tracker 完成，或未完成资源已经由发送前预留的 adapter transport-lifetime registry 持续负责且 lease 进入 Broker 回收链。这里约束的是一次调用的数据资源生命周期，不是禁止后续 Trigger 调用。图执行和 handoff 完成后可以先释放 Runtime token，但不能因 socket send 失败就提前复用仍被 tracker 或 reader guard 持有的 lease。

幂等只重放稳定结果：JSON-only 结果可在 TTL 内重放；带临时 attachment 的重复请求不重跑 Workflow、也不重放旧引用，返回 `idempotent_attachment_result_not_replayable` 和原 `workflow_run_id`；只有 ObjectStore 持久结果可按查询链路重放。

图中直接图片输出表示 attachment；`Image Base64 Encode` 表示受响应容量限制的 JSON；`Image Encode` 决定 JPEG/PNG/BMP/WebP 等编码表示。adapter 不暗中改变图片格式。完整决策见 [ADR-0007](../decisions/ADR-0007-local-shared-memory-workflow-trigger.md)，当前协议见[本机共享内存 Trigger](../architecture/workflows/local-shared-memory-trigger.md)。

ZeroMQ 不增加 `reply_protocol` 或 JSON/multipart mode。统一 format id 为 `amvision.workflow-trigger-result.v1`，成功、失败和 adapter 错误使用相同 manifest；成功状态固定为 `error: null`，失败状态使用单一 `error.code/message/details` 对象。独立 error envelope、旧根错误字段、metadata 错误字段、只解析第一帧和双协议兼容分支均已删除。每个唯一物理 payload 使用 tracked frame，多个逻辑 attachment 可以共享同一 frame index。adapter 在发送 Frame 0 前预留有界 transport-lifetime registry 容量；发送受 reply deadline、`SNDTIMEO`、单物理 payload/逻辑 attachment/物理 frame/总容量和 registry entry/bytes 限制。失败时先以 `linger=0` 关闭 REP socket，再确认全部已提交 tracker；未完成 Frame/view/snapshot/guard 继续由 adapter registry 持有，lease 进入 REVOKING/QUARANTINED，不能立即释放。Broker 不管理 libzmq tracker。

Workflow TriggerSource result mapping REST payload 与 `amvision.workflow-trigger-result.v1` 当前属于发布前开发契约。本次错误对象调整不改变内部数据库字段，不需要 Alembic migration；后端、前端、.NET SDK、fixture 和文档使用同一 v1 结构，不保留旧公开字段或双读代码。该声明只约束 Workflow Trigger 结果契约，不代表其他 REST `/api/v1` 接口不承诺兼容。

## 诊断

health 至少区分 desired/observed state、adapter 是否注册和运行、绑定 Runtime、验证 generation、endpoint、heartbeat 与最近错误。

执行分阶段耗时默认关闭。TriggerSource 的 `default_execution_metadata.return_timing_metadata_enabled=true` 时，当前同步 Result 的 `metadata.timings` 可以包含 mailbox prepare/request detect、Broker 原子 publish + input owner handoff、Runtime admission、Workflow execute/persist、图片首次 decode 或 raw view、显式 Image Encode、output handoff、JSON serialize 和总耗时。`workflow_image_decode_ms` 只记录 encoded 图片首次 cache miss；`workflow_raw_view_ms` 不包含 codec 解码；`response_image_encode_ms` 只来自图中显式 `Image Encode` 节点。

ZeroMQ 的 frame send、tracker cleanup 和后续 lease reclaim 发生在 transport 交付阶段，其中 reply 已发送后才能确定的 `tracker_cleanup_ms`、`lease_reclaim_ms` 只显示在 adapter health 的 `transport_timings` 中。local-shared-memory mailbox health 的 `latest_timings` 也只保留最近一次数字摘要。两者均不得包含图片、路径或业务参数。

## 本地目录示例

两个正式 Postman 场景覆盖本地目录接入：

- `09-industrial-local-directory-watch-detection-position-gate/`：目录变化通知，应用文件为 `industrial_local_directory_watch_detection_position_gate.application.json`；示例配置 `event_types`、3 秒固定窗口、10 个最近样本和以目录事件 id 为来源的幂等键。事件通过可选 `request_json` 输入，Workflow 内显式执行 `Directory Scan`，目录事件不承担稳定文件批次输入。
- `11-industrial-local-directory-poll-detection-position-gate/`：周期扫描，应用文件为 `industrial_local_directory_poll_detection_position_gate.application.json`，并显式配置 `scan_interval_seconds`。

目录检测示例继续通过 `input_binding_mapping.deployment_request.value` 注入固定 Deployment 请求；目录变化本身只映射到 `request_json`。

目录变化事件使用自身唯一 id 去重：`"idempotency_key_path": "payload.directory_event_value.value.event_id"`。该字段是事件 JSON 的取值路径，不是磁盘路径；它读取当前目录变化批次的 `event_id`，只用于在短期内复用同一事件的重复提交结果。不同窗口生成不同 id，仍会分别触发执行。不再以文件批次或路径列表构造幂等键。Postman 在 Windows 本地验证中显式使用 `force_polling = true`；生产配置可以保留自动 watcher。可选 `request_roi` 仍由调用方按需要提供。

TriggerSource 默认使用 `workflow_run_record_mode=none`，避免长期运行持续增加 WorkflowRun 数据。目录变化的 `async + event-only` 调用使用瞬时异步执行，不提供后续 run 查询；需要执行历史时显式切换为 `minimal` 或 `full`。

完整请求、环境变量和现场占位值见 [Workflow Postman](postman/workflows/README.md)。示例中的目录、Deployment id 和 token 必须替换为当前环境值。

Postman 与场景示例见 [Workflow Postman](postman/workflows/README.md)，.NET 调用见 [Workflow SDK](workflow-sdks.md)。
