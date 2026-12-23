# Workflow 接口文档

迁移已保存草稿、发布版本、运行实例及触发入口见[工作流应用包](workflow-app-packages.md)。

## 文档目的

本文档用于说明当前已经公开的 workflow template、FlowApplication、node catalog 和 workflow runtime 正式接口边界。

本文档聚焦对外接口规则、真实存储路径和最小请求体例子，不展开执行器内部实现细节。

## 适用范围

- workflow template validate、save、get、list、latest、copy、version browse、delete version 接口
- FlowApplication validate、save、get、list、copy、delete 接口
- workflow node catalog 读取、过滤和 palette 分组结果
- PreviewSession、WorkflowAppRuntime、WorkflowRun、execution policy 和实时事件流的当前公开边界
- workflow 请求头鉴权规则
- workflow service 节点语义分组
- 真实 workflow object key 路径
- 独立 JSON 请求体示例

## 相关 runtime 文档

workflow runtime 控制面当前已经公开 preview-sessions、app-runtimes、runs、execution-policies、TriggerSource 和对应 WebSocket 事件流。

FlowApplication 是可变保存文档；生产发布使用不可变 WorkflowAppVersion，WorkflowAppRuntime 再通过 revision 选择准确版本。版本切换保留稳定 Runtime/Trigger id，规则见 [docs/api/workflow-app-versions.md](workflow-app-versions.md) 和 [docs/architecture/workflows/app-versioning.md](../architecture/workflows/app-versioning.md)。本文档中的 `template_version` 不等于完整生产发布版本。

- [docs/api/workflow-preview-sessions.md](workflow-preview-sessions.md)
- [docs/api/workflow-app-runtimes.md](workflow-app-runtimes.md)
- [docs/api/workflow-runs.md](workflow-runs.md)
- [docs/api/workflow-execution-policies.md](workflow-execution-policies.md)
- [docs/api/workflow-trigger-sources.md](workflow-trigger-sources.md)
- [Workflow 计量资源](workflow-measurement-resources.md)

## service 节点语义

当前 workflow 中直接复用后端服务能力的节点分成两组：

- 任务节点：例如 custom.amvar.system.model-training.submit、custom.amvar.system.model-conversion.submit、custom.amvar.system.model-evaluation.submit、custom.amvar.system.dataset-export.submit、custom.amvar.system.model-inference.submit。这组节点直接调用现有应用服务并提交后台任务，训练、转换、评估、导出和异步推理仍由独立 worker 与 queue backend 执行。
- deployment 资源与控制节点：custom.amvar.system.model-deployment.create 负责创建 DeploymentInstance 资源；custom.amvar.system.model-deployment.start、warmup、status、health、stop、reset 负责控制或观察已有 deployment 运行态。这组节点控制的是 backend-service 已装配的 deployment control plane，在编辑态内存快照或 app-runtime 固定 snapshot 内执行，不会临时发布另一套 deployment 服务。

## 接口入口

- FastAPI Swagger UI：/docs
- FastAPI OpenAPI JSON：/openapi.json
- 版本前缀：/api/v1
- 资源分组：/workflows

## 鉴权规则

### 最小请求头

- Authorization: Bearer <token>
- 使用当前环境实际 Bearer token

### scope 要求

- template/application 的 validate、get、list，以及 node-catalog、preview-sessions、app-runtimes、runs 的读取接口需要 workflows:read
- template/application 的 save、delete，以及 preview-sessions create/delete、app-runtimes create/start/stop/invoke 需要 workflows:write
- 如果需要先查询可用 deployment_instance_id，还需要 models:read 和 models:write

## 真实 workflow 路径

当前 workflow 文件保存到 LocalDatasetStorage，路径规则固定如下：

- template：workflows/projects/{project_id}/templates/{template_id}/versions/{template_version}/template.json
- template sidecar：workflows/projects/{project_id}/templates/{template_id}/versions/{template_version}/template.summary.json
- application：workflows/projects/{project_id}/applications/{application_id}/application.json
- application sidecar：workflows/projects/{project_id}/applications/{application_id}/application.summary.json
- app runtime snapshot：workflows/runtime/app-runtimes/{workflow_runtime_id}/

- Workflow App 发布版本：`workflows/projects/{project_id}/applications/{application_id}/versions/{workflow_app_version_id}/`

Runtime revision 通过数据库记录引用上面的不可变发布对象；ExecutionPolicy snapshot 继续保存在 Runtime 自己的受控目录。完整路径和 manifest 规则见 [docs/architecture/workflows/app-versioning.md](../architecture/workflows/app-versioning.md)。

本文档配套的 deployment lifecycle detection 手工调试示例使用下面这组真实 object key：

- template object key：workflows/projects/project-1/templates/detection-deployment-lifecycle-real-path/versions/1.0.0/template.json
- application object key：workflows/projects/project-1/applications/detection-deployment-lifecycle-real-path-app/application.json

## 独立 JSON 示例

下面两份文件是可直接拷贝到 HTTP 客户端请求体中的独立 JSON 示例：

- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-template.request.json](examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-template.request.json)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-application.request.json](examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-application.request.json)

上面这组 JSON 的特点是：

- template 与 application 使用真实 workflow object key 路径
- application.template_ref.source_uri 直接写成真实 template object key
- deployment_instance_id 保留为占位字符串，需要替换成真实可用实例 id
- 当前示例只覆盖 Template/Application 持久化输入边界；Runtime 调用见 [App Runtime](workflow-app-runtimes.md) 与 [Workflow Run](workflow-runs.md)。

## 接口清单

### GET /api/v1/workflows/node-catalog

- 需要 workflows:read
- 可选查询参数：
  - category：按节点分类前缀过滤
  - node_pack_id：按节点包 id 过滤
  - payload_type_id：按端口 payload 类型过滤
  - q：按 node_type_id、display_name、description、category 搜索
  - resolve_parameter_ui：默认 true，补齐编辑器参数 UI；只读目录可设为 false
  - include_palette_definitions：默认 true，保持原有完整分组响应；设为 false 时，`palette_groups[].node_definitions` 为空数组，分类、名称及 `item_count` 保持完整。全部节点定义仍在顶层 `node_definitions` 中，不影响筛选、端口规则或参数 UI
- 返回字段：
  - node_pack_manifests
  - payload_contracts
  - node_definitions
  - palette_groups：按 category 整理后的前端可直接消费分组结果
- `resolve_parameter_ui=false` 的响应带 `ETag`、`Cache-Control: private, no-cache` 和 `Vary: Authorization`。客户端可用 `If-None-Match` 校验；目录版本及全部筛选参数、分组表示一致时返回 `304`，无响应体，客户端复用原响应。每次请求仍执行认证和 `workflows:read` 权限校验。
- 节点包重载、启用、禁用或服务重启后旧校验值失效；不同筛选和分组表示不共用校验值。默认的动态参数 UI 响应使用 `no-store`，不应用此条件缓存。响应字段及不带条件头时的 `200` 行为不变。

### 受管节点包

默认服务通过 [v2 安装库](node-pack-installation.md)管理节点包，通过 [Workflow App](../architecture/workflows/workflow-entries.md)管理常驻流程和触发入口。v1 节点目录仍用于读图和工作流校验。下方 v1 的 `node-pack-status` 与 `node-packs/*` 管理接口只在显式指定源码目录的开发环境注册。

### GET /api/v1/workflows/node-pack-status

节点管理页面的刷新读取目录和状态快照。节点包重载通过显式的管理操作执行。

- 需要 workflows:read
- 返回本地 node pack loader 状态，不访问在线市场，也不安装或导入节点包
- 返回字段：
  - generated_at
  - custom_nodes_root_dir
  - items：每个 node pack 的状态，包含 state、enabled、source_dir、manifest_path、custom_node_catalog_path、loaded_at、node_count、dependencies、issues、logs
  - logs：本次状态扫描的聚合日志
- 同一节点标识由多个包或内建目录声明时，相关包的 `issues` 包含 `node_registration_conflict`、冲突标识和各来源。来源列表中的 `null` 表示内建节点。

### POST /api/v1/workflows/node-packs/reload

- 需要 workflows:write
- 重新扫描 custom_nodes 目录并刷新 workflow node runtime registry
- 全局重载检查所有包和活跃实例。仅启用或禁用单包可使用对应接口，按该包及反向依赖检查影响。
- 成功状态码：200 OK
- 返回字段同 node-pack-status

### POST /api/v1/workflows/node-packs/{node_pack_id}/validate

- 需要 workflows:read
- 只读校验指定 node pack，不修改 manifest
- 成功状态码：200 OK
- 返回字段同 node-pack-status，但 items 只包含指定 node pack

### POST /api/v1/workflows/node-packs/{node_pack_id}/enable

- 需要 workflows:write
- 只支持修改 JSON manifest 的 enabledByDefault 字段
- 启用前会检查依赖节点包是否存在、启用且版本满足要求
- 成功状态码：200 OK
- 返回字段同 node-pack-status

### POST /api/v1/workflows/node-packs/{node_pack_id}/disable

- 需要 workflows:write
- 只支持修改 JSON manifest 的 enabledByDefault 字段
- 禁用前会检查是否仍有已启用节点包依赖当前节点包
- 成功后撤下该包节点、预览判断和启动回调。禁用不删除文件或修改存量工作流。当前没有在线删除接口，移出活动目录应在禁用并确认所有占用已结束后进行。
- 成功状态码：200 OK
- 返回字段同 node-pack-status

### GET /api/v1/workflows/node-packs/{node_pack_id}/logs

- 需要 workflows:read
- 返回指定 node pack 最近一次 loader 状态日志

### GET /api/v1/workflows/node-packs/audit

- 需要 `workflows:read`。返回最近操作在前的记录数组。
- 支持按 `node_pack_id`、`action` 和 `status` 筛选，再按 `offset` 和 `limit` 分页。默认偏移为 0，每页 200 条。`limit` 范围为 1 到 1000。分页响应头中 `x-total-count` 是筛选后的总条数。
- 未传新筛选或分页参数的调用仍按原格式返回最近记录。

### GET /api/v1/workflows/node-packs/{node_pack_id}/versions/{version}/download

- 需要 `workflows:write`。从当前安装目录或保留的版本文件导出指定版本，返回 `application/zip` 附件，文件名为 `<节点包标识>-<版本>.zip`。
- 下载文件可交给现有安装预检。归档排除 Python 缓存，并遵守安装入口的大小、文件数量和路径限制。含链接文件、常见本地配置或私钥文件的包会返回错误。
- 版本列表中的 `download_available` 表示该版本有保留文件。下载时会再次核对版本和文件，操作不改变安装状态。

### 节点包变更预检和结果查询

- `POST /api/v1/workflows/node-packs/install/preview` 接收 multipart 字段 `package`。返回包名称、待安装版本、当前版本、节点数、依赖、兼容条件、ZIP 摘要和变更影响。校验只读取 ZIP 和本地状态，不导入节点入口。相同版本同内容通过 `unchanged` 表示。格式无效、版本内容冲突、环境不兼容、依赖或节点标识冲突在 `error.details.reason` 和对应字段中说明。
- `POST /api/v1/workflows/node-packs/change-preview` 接收 `action`、按操作需要提供的 `node_pack_id` 和 `target_version`。支持 `enable`、`disable`、`rollback`、`reload`。返回确认版本 `revision`、反向依赖涉及的包、关联应用及实例、是否阻止变更。影响检查覆盖全部项目，明细按调用者的项目权限展示。启用条件未满足时，`blocker` 返回原因及可用的诊断字段。
- 管理页面提交现有安装、启用、禁用、重载和回滚接口时，带 UUID `operation_id`、预检得到的 `expected_revision`。安装同时带查询参数 `archive_sha256`、multipart 字段 `trusted_source` 和 `enabled`。页面默认禁用安装后的启用选项。状态或影响变化返回 `409`。已确认禁用时保留反向依赖包的原启用配置，依赖不满足会出现在诊断中。
- 禁用安装校验静态内容，启用后才执行注册。启用安装会先在暂存目录校验入口。注册失败保留先前的运行时注册表。活动目录已由其他包使用时拒绝替换。
- `GET /api/v1/workflows/node-packs/operations/{operation_id}` 需要 `workflows:read`，供发起者回查实际结果。同编号重复提交返回已持久化的响应，或提示查询结果。断线后查询成功、失败、已恢复或需诊断状态。成功结果在能从该操作的响应或审计确认时返回 `current_version`。若服务尚未收到提交，可用 `POST /api/v1/workflows/node-packs/operations/{operation_id}/close-unreceived?action=...` 关掉该编号，迟到的同编号请求会被拒绝。
- 两类预检和写操作需要 `workflows:write`。旧调用仍可使用现有请求形态，服务端统一阻止影响活动实例或状态不明实例的变更。操作记录复用本地节点包管理目录，首次操作自动创建，无数据库迁移。

### POST /api/v1/workflows/templates/validate

- Content-Type：application/json
- 需要 workflows:read
- 请求体字段：
  - template
- 成功状态码：200 OK
- 返回字段：
  - valid
  - template_id
  - template_version
  - node_count
  - edge_count
  - template_input_ids
  - template_output_ids
  - referenced_node_type_ids

### PUT /api/v1/workflows/projects/{project_id}/templates/{template_id}/versions/{template_version}

- Content-Type：application/json
- 需要 workflows:write
- 路径参数中的 template_id 和 template_version 必须与请求体中的 template 一致
- Template PUT、COPY 和 DELETE 都占用该 `template_id/template_version` 的持久化资源状态门；与 bundle 保存或版本发布竞争时立即返回 409，不排队
- 成功状态码：201 Created
- 返回字段：
  - project_id
  - object_key
  - created_at
  - updated_at
  - created_by
  - updated_by
  - template
  - validate 接口中的同名校验摘要字段

### GET /api/v1/workflows/projects/{project_id}/templates/{template_id}/versions/{template_version}

- 需要 workflows:read
- 返回字段：
  - project_id
  - object_key
  - created_at
  - updated_at
  - created_by
  - updated_by
  - template
  - validate 接口中的同名校验摘要字段

### GET /api/v1/workflows/projects/{project_id}/templates

- 需要 workflows:read
- 返回字段：
  - project_id
  - template_id
  - display_name
  - description
  - created_at
  - updated_at
  - created_by
  - updated_by
  - latest_template_version
  - version_count
  - versions
- 默认排序：updated_at 倒序；同一时间下按 template_id 排序

### GET /api/v1/workflows/projects/{project_id}/templates/{template_id}/versions

- 需要 workflows:read
- 返回字段：
  - project_id
  - object_key
  - template_id
  - template_version
  - display_name
  - description
  - created_at
  - updated_at
  - created_by
  - updated_by
  - node_count
  - edge_count
  - template_input_ids
  - template_output_ids
  - referenced_node_type_ids

### DELETE /api/v1/workflows/projects/{project_id}/templates/{template_id}/versions/{template_version}

- 需要 workflows:write
- 成功状态码：204 No Content
- 仍有 Runtime 时返回 409；Runtime 若绑定 TriggerSource，必须先删除 TriggerSource，再删除 Runtime
- `created/running` Preview 会暂时阻止删除；终态 Preview 和 WorkflowRun 不阻止
- 成功后物理删除 Application、全部发布版本、终态 Preview/Run、Prompt Mask 及对应磁盘目录；只由该 Workflow 使用的 Template 版本一并删除，共享 Template 保留
- 删除不保留 Workflow tombstone 或版本序号；之后重建同一 Application id 从 v1 开始

### POST /api/v1/workflows/applications/validate

- Content-Type：application/json
- 需要 workflows:read
- 请求体字段：
  - project_id
  - application
  - template，可选
- 当 template 为空时，服务会按 application.template_ref 读取已保存 template
- 成功状态码：200 OK
- 返回字段：
  - valid
  - application_id
  - template_id
  - template_version
  - binding_count
  - input_binding_ids
  - output_binding_ids

### PUT /api/v1/workflows/projects/{project_id}/applications/{application_id}

- Content-Type：application/json
- 需要 workflows:write
- 路径参数中的 application_id 必须与请求体中的 application.application_id 一致
- 请求体字段：
  - application
  - template，可选；提供时必须与 `application.template_ref` 的 id/version 完全一致
- 提供 template 时，该请求是编辑器的单一 bundle 保存入口：服务先完成 Template 与 Application 交叉校验，再在 Application→Template 两级持久化状态门内保存两份 JSON。修改权威文件前会把两份 JSON 与 sidecar 的原像写入持久 journal；普通异常立即回滚，进程退出或断电后由启动恢复先回滚未 committed journal，再释放写入状态门，因此不会把混合草稿用于发布或旧 Runtime 自动导入
- 不提供 template 时保持原有只保存 Application 的兼容行为，此时引用的 Template 必须已经存在
- 成功状态码：201 Created
- 服务保存 application 时会把 application.template_ref.source_uri 规范化为实际保存后的 template object key
- 返回字段：
  - project_id
  - object_key
  - created_at
  - updated_at
  - created_by
  - updated_by
  - template_summary：引用模板的一跳摘要
  - application
  - saved_template：仅 bundle 保存时返回本次一致保存的完整 Template 文档
  - validate 接口中的同名校验摘要字段

### GET /api/v1/workflows/projects/{project_id}/applications/{application_id}

- 需要 workflows:read
- 返回字段：
  - project_id
  - object_key
  - created_at
  - updated_at
  - created_by
  - updated_by
  - template_summary：引用模板的一跳摘要
  - application
  - validate 接口中的同名校验摘要字段

### GET /api/v1/workflows/projects/{project_id}/applications

- 需要 workflows:read
- 返回字段：
  - project_id
  - object_key
  - application_id
  - display_name
  - description
  - created_at
  - updated_at
  - created_by
  - updated_by
  - template_id
  - template_version
  - template_summary：引用模板的一跳摘要
  - binding_count
  - input_binding_ids
  - output_binding_ids
- 默认排序：updated_at 倒序；同一时间下按 application_id 排序

### DELETE /api/v1/workflows/projects/{project_id}/applications/{application_id}

- 需要 workflows:write
- 成功状态码：204 No Content

### FlowApplication 绑定说明

- `application.bindings[].config.route` 当前用于描述目标接入形态和后续适配方向。
- 当前 backend-service 不会在保存 application 后自动生成同名专用 FastAPI 路由。
- 现阶段 FastAPI 默认触发入口仍是通用 runtime invoke：`POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/invoke`。

## workflow runtime 当前公开路径

- POST /api/v1/workflows/preview-sessions：创建编辑器内存会话；订阅后通过 sessions/{session_id}/runs 提交快照。
- POST /api/v1/workflows/preview-sessions/{session_id}/runs/{run_id}/controls 提交当前交互节点的最新参数快照，需要 workflows:write，详见[交互参数](workflow-preview-sessions.md#交互参数)。
- DELETE /api/v1/workflows/preview-sessions/{session_id}：释放会话，停止本次 Preview 后回收内存。
- POST /api/v1/workflows/execution-policies：创建一条 WorkflowExecutionPolicy
- GET /api/v1/workflows/execution-policies：按 Project 列出 WorkflowExecutionPolicy
- GET /api/v1/workflows/execution-policies/{execution_policy_id}：读取一条 WorkflowExecutionPolicy
- POST /api/v1/workflows/app-runtimes：创建一条 WorkflowAppRuntime
- GET /api/v1/workflows/app-runtimes：按 Project 列出 WorkflowAppRuntime
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}：读取一条 WorkflowAppRuntime
- DELETE /api/v1/workflows/app-runtimes/{workflow_runtime_id}：删除一条 WorkflowAppRuntime 和对应 snapshot 目录
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/events：读取 app runtime 事件历史，支持 after_sequence 和 limit
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/start：启动单实例 runtime worker
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/stop：停止单实例 runtime worker
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/restart：重启单实例 runtime worker
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/health：查询 runtime 当前健康状态
- GET /api/v1/workflows/app-runtimes/{workflow_runtime_id}/instances：读取 runtime 当前实例摘要
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/invoke：通过 runtime 发起一次同步调用
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/invoke/upload：通过 multipart/form-data 发起一次同步调用
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/runs：创建一条异步 WorkflowRun
- POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/runs/upload：通过 multipart/form-data 创建一条异步 WorkflowRun
- GET /api/v1/workflows/runs/{workflow_run_id}：默认读取公开 App Result；`response_mode=run` 读取运行回执；`response_mode=debug` 读取完整调试 trace
- GET /api/v1/workflows/runs/{workflow_run_id}/events：读取 WorkflowRun 事件历史，支持 after_sequence 和 limit
- POST /api/v1/workflows/runs/{workflow_run_id}/cancel：取消一条异步 WorkflowRun
- /ws/v1/workflows/preview-sessions/{session_id}：订阅 preview run 实时事件
- /ws/v1/workflows/app-runtimes/events：订阅 app runtime 实时事件
- /ws/v1/workflows/runs/events：订阅 WorkflowRun 实时事件

这组路径的字段、状态和最小返回规则见 [docs/api/conventions.md](conventions.md)、[docs/api/workflow-preview-sessions.md](workflow-preview-sessions.md)、[docs/api/workflow-app-runtimes.md](workflow-app-runtimes.md)、[docs/api/workflow-runs.md](workflow-runs.md) 和 [docs/architecture/platform/websocket.md](../architecture/platform/websocket.md)。

## 当前边界说明

- 旧的 FlowApplication execute 路由已经删除，不再作为公开兼容入口。
- 编辑态试跑与已发布应用运行已经拆成 PreviewSession、AppRuntime、WorkflowRun 三类资源。
- 当前公开面覆盖 execution policy、app runtime restart/instances、WorkflowRun 事件分页，以及 preview-session、run、app-runtime WebSocket。PreviewSession 直接推送状态和值，图片按 Blob 分块请求；没有 Preview 事件分页或磁盘结果读取。

## 常见调试点

- Save Flow Application 成功后，如果返回体里的 application.template_ref.source_uri 与请求体不同，以返回体里的规范化 object key 为准
- PreviewSession 或 WorkflowRun 使用图片 object_key 失败时，优先检查 data/files 下是否真的有对应文件
- PreviewSession 和 WorkflowRun 都不会在 workflow worker 里重新发布 deployment 服务；如果 start、warmup、health、stop 行为异常，应优先检查 backend-service 当前进程里的 deployment supervisor 是否已经完成启动
- detection 节点当前把 auto_start_process 设为 false，目的是让 workflow 明确依赖前面的 start 节点；如果跳过 start 或 warmup，预期会在 detection 处暴露 deployment 运行状态问题
- 当前示例只覆盖 sync deployment detection 链路，不覆盖 async inference-tasks

## 相关文件

- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-template.request.json](examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-template.request.json)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-application.request.json](examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-application.request.json)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/runtime-execution-policy.create.request.json](examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/runtime-execution-policy.create.request.json)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.create.request.json](examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.create.request.json)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.invoke.request.json](examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.invoke.request.json)
- [docs/api/postman/workflows/README.md](postman/workflows/README.md)
- [docs/api/postman/workflow-runtime.postman_collection.json](postman/workflow-runtime.postman_collection.json)
- [docs/api/conventions.md](conventions.md)
- [docs/architecture/workflows/json-contracts.md](../architecture/workflows/json-contracts.md)
- [docs/architecture/workflows/runtime.md](../architecture/workflows/runtime.md)
- [docs/architecture/platform/websocket.md](../architecture/platform/websocket.md)



## 调用来源前置条件

现有 Runtime JSON 与 multipart 的 `/runs`、`/invoke` 入口支持两个可选头：

- `X-Amvision-Expected-App-Version`：预期应用版本 ID（1–128 字符）。
- `X-Amvision-Expected-Runtime-Generation`：预期运行代次（非负整数）。

两个条件均在生命周期锁内、固定实际执行快照时校验，冲突返回 409，`details.reason=workflow_source_changed`，不创建新的运行记录或占用执行槽位。请求不传条件时保持原行为；不在 JSON 顶层新增保留字段，既有同名公开输入仍按业务输入处理。

内部 `WorkflowRuntimeInvokeRequest` 对应可选字段为 `expected_app_version_id` 和 `expected_runtime_generation`。这些前置条件不启动、停止或唤醒 Runtime；不可用应用仍要求通过应用管理入口处理。标注使用固定来源时必须传递前置条件，并在冲突后重新选择和试跑。
