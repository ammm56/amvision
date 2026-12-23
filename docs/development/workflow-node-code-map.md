# 工作流节点的实现与海康接入核对

本文为接入前调查记录。现行受管安装、作者 SDK、执行身份与工作台加载路径见[节点系统](../architecture/workflows/node-system.md)和[实施进度](../nodes/node-pack-progress.md)。真实相机性能待接入硬件后验收。

这份记录沿源码追踪一个节点如何出现在工作台、进入工作流、执行和释放资源。核对基于当前工作区，Git 基线为 `c1cf4509`，包含本地未提交修改。目录数量是这次加载的观测值，随安装和启用集变化。下文目录统计与内存实验记录的是开发前基线。后续新增的[海康节点包](../../custom_nodes/hikrobot_mvs_nodes/README.md)默认禁用，实际注册及图执行验证见[模拟测试](../../tests/test_hikrobot_mvs_nodes.py)。

## 1. 先分清三个对象

| 对象 | 在项目里表示什么 | 同一相机拍三张时 |
| --- | --- | --- |
| `NodeDefinition` | 用 `node_type_id` 标识可选节点类型，定义端口、参数、实现来源、执行方式和并发策略 | 一种“触发并采集”类型，只需一份定义和一个处理函数 |
| `WorkflowGraphNode` | 模板内的节点实例，保存 `node_id`、类型、参数、启用状态和界面信息 | A、B、C 是三个实例，曝光、工艺步骤和输入边可以不同 |
| `WorkflowNodeExecutionRequest` | 执行器为本次处理函数调用构造的请求 | 每次执行有独立 `node_invocation_id`。循环里同一节点多次调用，`node_id` 保持不变 |

前两者定义在[工作流契约](../../backend/contracts/workflows/workflow_graph.py)，第三个见[执行请求与记录](../../backend/service/application/workflows/execution/contracts.py)。Core 和 Custom 是节点定义的两种来源。工作流通过同一套实例、边和调用接口使用它们。`implementation_kind` 描述来源，`runtime_kind` 决定查哪个处理函数表。`worker-task` 本身不保证创建新进程，实际行为还需查看处理函数。

```text
核心模块 CORE_NODE_SPEC ──→ 核心定义 ───┐
自定义包 manifest → catalog.json ─────┴→ NodeCatalogRegistry → 目录 API → 工作台
                                             │
核心 handler + 包入口 register(context) → WorkflowNodeRuntimeRegistry
                                             │
模板实例与边 → 应用绑定 → 预览或发布快照 → WorkflowGraphExecutor → handler(request)
                                             │
                                  图片交接、执行记录、资源回收
```

本机合并目录实测有 **235 个核心节点、311 个自定义节点、73 种 payload 契约**。12 个自定义节点包处于 `loaded` 状态，现有 `camera.nodes` 提供 9 个 USB/UVC 节点。核心处理函数中 222 个为 `python-callable`，13 个为 `worker-task`。这些数字不能作为已实现海康取图的依据。

## 2. 节点如何进入目录和运行时

### 核心节点

1. [`get_core_node_specs`](../../backend/nodes/core_nodes/__init__.py) 递归扫描 `backend/nodes/core_nodes`，跳过包、以 `_` 开头的路径段和 `support`，按模块名排序，导入并检查 `CORE_NODE_SPEC`，结果在进程内缓存。普通辅助模块误放入扫描路径可能导致启动失败。
2. [`CoreNodeSpec`](../../backend/nodes/core_nodes/support/base.py) 将定义与处理函数放在一起。[核心目录](../../backend/nodes/core_catalog.py)汇总节点和公共 payload，[核心注册入口](../../backend/nodes/core_runtime_handlers.py)逐项注册处理函数。
3. [`core.logic.object-pick`](../../backend/nodes/core_nodes/logic/objects/object_pick.py) 是可直接跟读的例子。它校验输入对象和所选路径，经 `build_value_payload` 输出对象。在多光源例子中可只保留步骤标识，避免把上一步通信参数传给下一个 PLC 节点。

### 自定义节点包

| 阶段 | 源码入口与实际行为 | 海康接入 |
| --- | --- | --- |
| 发现 | [`LocalNodePackLoader.refresh`](../../backend/nodes/local_node_pack_loader.py) 扫描一级目录，跳过隐藏、下划线开头等目录。构造函数只初始化空快照。刷新时分别处理清单和可加载目录 | 使用独立有效的 Python 包目录。发现 manifest 只是第一步。检查状态、节点定义和已注册处理函数三者 |
| 清单 | [`NodePackManifest`](../../backend/contracts/nodes/node_pack_manifest.py) 限制字段。加载时检查启用、重复 ID、兼容性、包依赖、节点包身份和分类根。部分异常会跳过该包，具体原因在状态检查中查看 | 不添加顶层 `configSchema` 或任意 SDK 路径。字段约束写入节点 `parameter_schema`，厂商前提写入说明及元数据。`dependencies` 表达其他节点包 |
| 生成目录 | [相机目录生成器](../../custom_nodes/camera_nodes/workflow/catalog_builder.py)合并 provider 定义，校验包内 payload 加核心 payload，写出 `workflow/catalog.json`。加载器读取最终文件 | 独立生成器对应独立包，源定义、生成文件和版本同步提交。默认禁用时仍用 `validate_node_pack_directory` 显式校验目录 |
| 合并 | [`NodeCatalogRegistry`](../../backend/nodes/node_catalog_registry.py) 合并核心和已加载定义，补充展示信息与并发策略。相同 ID 的定义不一致会失败。目录快照有自己的缓存和 revision | 会话使用独立类型。构建测试覆盖相同 ID 冲突，不能只测单个 JSON 能解析 |
| 注册 | [`WorkflowNodeRuntimeRegistryLoader.refresh`](../../backend/service/application/workflows/runtime_registry_loader.py) 在新表中登记定义和核心处理函数、按包加载入口，核对模块前缀、来源和该包所有可执行节点的处理函数，全部通过才替换旧表 | 入口 `register(context)` 使用 `context.register_python_callable`。注册必须能在无 MVS、无设备的普通环境成功。导入、目录生成和注册不探测硬件 |
| 调用 | [`WorkflowNodeRuntimeRegistry`](../../backend/service/application/workflows/execution/registry.py) 按类型和运行方式解析处理函数，拒绝冲突定义和重复的不同处理函数 | 在实际调用中按需装载绑定。连接和采集操作分别由对应节点发起，不能在模块顶层打开相机 |

**加载范围有差异。** [服务启动](../../backend/service/api/bootstrap.py)和[预览 Worker](../../backend/service/application/workflows/preview/worker.py)都会装载自定义处理函数。[正式 Worker](../../backend/service/application/workflows/worker/process.py)根据快照中启用的节点类型筛选包，命中一个类型仍会注册整包。本次仅指定 `custom.camera.usb.capture-frame` 时，注册表里有 235 个核心处理函数和全部 9 个 UVC 处理函数。传入空集合时只有核心处理函数。未指定筛选范围时按全部可加载包处理。

[安装事务](../../backend/nodes/node_pack_lifecycle.py)在禁用安装时只校验静态内容。启用安装会在服务进程调用[暂存包校验](../../backend/nodes/node_pack_runtime_validation.py)，注册结束后恢复原模块。加载失败也保留先前的模块和注册表。入口不能在导入时加载设备驱动或创建连接。

## 3. 从工作台到发布快照

### 工作台能从定义获得什么

- [目录接口](../../backend/service/api/rest/v1/routes/workflows/node_catalog.py) `GET /api/v1/workflows/node-catalog` 从合并快照返回定义。`resolve_parameter_ui=false` 的只读请求可使用 ETag，动态渲染请求返回 `no-store`。工作台通过[目录服务](../../frontend/web-ui/src/workflows/workflow-editor/services/node-catalog.service.ts)读取。
- [参数 UI 生成器](../../backend/service/api/rest/v1/routes/workflows/node_catalog_helpers.py)从 `parameter_schema`、`x-amvision-ui` 及显式 `parameter_ui_schema` 合并字段。当前扩展控件支持 `auto`、`color-map`，动态枚举解析有明确的来源清单。厂商设备列表、设备当前范围和可写状态不会因写入自定义 `enum_source` 自动出现。
- [参数端口显示](../../frontend/web-ui/src/workflows/workflow-editor/parameters/parameter-input-bindings.ts)把绑定端口移到可见字段旁边，隐藏字段的端口仍可在普通端口区出现。[连线规则](../../frontend/web-ui/src/workflows/workflow-editor/connections/useWorkflowConnectionRules.ts)按 payload 类型检查，单输入重新连线可替换原边。`multiple=false` 限制输入端，不限制同一输出分给多少个消费者。
- [工作台预检](../../frontend/web-ui/src/workflows/workflow-editor/validation/useWorkflowPreflight.ts)和[必填连线检查](../../frontend/web-ui/src/workflows/workflow-editor/validation/required-inputs.ts)覆盖常规结构。海康首版宜用枚举、能力查询、读取节点显式输出信息，参数表单保存配置。实时联动设备范围、框选 ROI、预览前列出拍摄次数均需另做工作台能力验证。

### 不同阶段检查的内容

| 阶段 | 项目现有检查 | 仍由节点包或模板承担 |
| --- | --- | --- |
| 定义与目录 | [工作流契约](../../backend/contracts/workflows/workflow_graph.py)校验自定义节点版本、包身份、端口与动态绑定，`validate_node_definition_catalog` 可核对引用的 payload 类型 | 专用 payload 的字段、可用模式和真实设备约束 |
| 模板保存 | [模板服务](../../backend/service/application/workflows/documents/templates.py)调用图结构校验、Parallel 策略检查及特定文件显示校验。图校验核对节点类型、端口名和类型、输入来源数量、无环等 | 条件必填、相机身份、单会话顺序、灯光反馈对应关系。草稿可保留未接完的输入 |
| 应用与发布 | [应用服务](../../backend/service/application/workflows/documents/applications.py)核对模板与公开 binding。[发布服务](../../backend/service/application/workflows/app_version_service.py)额外通过 `validate_required_input_connections` 检查必填来源 | 不要把设备会话作为模板输入或输出。可选端口在某模式下必须连接，需要额外检查 |
| 执行 | [应用输入验证](../../backend/service/application/workflows/input_contracts.py)处理外部 binding 的 payload、请求 schema 和部分资源规则。[图执行器](../../backend/service/application/workflows/graph_executor.py)重新校验图并解析每个节点的输入 | 内部边不自动对每个值执行完整 JSON Schema。节点仍须验证接到的结构和当前设备状态 |

**模板输入 / 输出与节点端口有不同用途。** `FlowApplication` 的公开绑定指向模板端口。`synchronize_flow_application_bindings` 会同步模板的公开端口。不能把可操作的会话暴露为模板结果，再假设应用会隐藏它。现有 [`NodePackEntrypointRegistrationContext`](../../backend/service/application/workflows/runtime_registry_loader.py) 提供处理函数、模型会话和输入检查器注册，未提供通用的整图发布校验回调。仅在节点包里定义一个检查函数，保存、预览和发布不会自动调用它。

建议先在包内提供纯检查函数，供示例、测试、交付模板核验使用。若需所有自编工作流都在发令前拒绝非法拓扑，应评估通用的图约束扩展及预览、发布、执行三处接入，保持核心不依赖相机厂商。运行时检查过期会话只能阻止后来的操作，无法撤销已发生的第一次拍摄。

## 4. 一次节点调用究竟做了什么

[`WorkflowGraphExecutor.execute`](../../backend/service/application/workflows/graph_executor.py) 先校验模板与入口值，建立输入索引、拓扑顺序和执行范围，再执行普通节点或进入控制边界。下面跟踪一个配置节点和它后面的采集节点。

1. [`resolve_node_inputs`](../../backend/service/application/workflows/execution/inputs.py) 根据 `(node_id, port)` 取模板输入和上游输出。禁用节点的边从执行索引移除。未接的可选单输入为 `None`，多输入为元组。已连接且启用的来源未产出该端口时，即使目标端口可选也会报错。
2. [`resolve_node_parameters`](../../backend/service/application/workflows/execution/parameters.py) 先复制固定参数，再处理 `parameter_input_bindings` 中的字段。来源顺序为 `value.v1` 的 `value`、固定值、属性默认值，最后检查缺失的必填动态字段。被绑定的属性按 Draft 2020-12 校验。合法连线优先，非法输入报错，不降级为固定值。
3. **没有动态绑定的字段不会自动补默认值或经过这一属性校验。** 同一节点已绑定曝光也不会顺带校验未绑定的增益与 ROI。包内应先用统一的配置模型校验完整对象、互斥模式、单位和有限数，再核对设备范围。必须区分 `None`、`0`、`false` 和未设置。不能把 `session`、`image` 等专用端口声明为动态参数输入。
4. `_invoke_node_handler` 为本次调用分配 `node_invocation_id`，组合时限并构造请求。处理函数通过 `request.parameters` 读取生效参数，通过 `request.input_values` 读取业务端口，经 `execution_metadata` 取得本次资源，通过 `runtime_context` 访问运行时服务。进度可使用 `request.report_progress`。输入检查器是独立调用路径，不等同于普通执行。
5. 返回值按输出端口名组织。`image` 是图像引用，`summary` 由 `build_value_payload` 包装，`session` 按包内契约直接返回。执行器拒绝未声明的输出名。实测若未返回某个必填输出且没有消费者，普通执行路径可以结束。若返回了错误结构，也可能原样传给下游。包内应验证成功输出的完整性和字段类型，失败抛出带阶段信息的业务异常。
6. 执行记录和显示事件有独立策略。`retain_node_records_enabled=false`、`workflow_run_record_mode=none` 或 `trace_level=none` 会影响节点记录中输入输出的保留。已发令的事实不能只靠成功返回的摘要和可选跟踪记录保存。

### 端口和参数的最小验证

本次在内存中使用拟定的 `set-exposure-gain` 定义，将 `exposure_us` 绑定可选、单值的 `exposure_input: value.v1`。没有动态输入时分别得到默认 600 和固定 1200，连线输入 2500 覆盖固定 1200，负数被属性约束拒绝。未绑定的测试字段 `gain` 虽有 schema 默认值，处理函数前的参数解析并未自动带入。

| 注入的情况 | 实际观测 | 海康实现要求 |
| --- | --- | --- |
| 禁用 `ready` 上游，目标为可选端口 | 处理函数收到 `None` | 要求放行的模式缺确认即失败，不能按“没有灯控”执行 |
| 同一情况改为必填端口 | 发布用的必填检查拒绝 | 始终需要会话的节点应将会话输入直接标为必填 |
| 固定参数不符合 schema，未声明动态绑定 | 测试处理函数收到原值 | 在任何硬件动作前做完整配置校验 |
| 输出端口拼写错误、输出缺失、内容类型错误 | 三种错误被发现的阶段不同 | 测试返回结构，消费端也独立验证 |

## 5. 如何决定会拍几次

[拓扑与执行范围](../../backend/service/application/workflows/execution/topology.py)按边计算先后顺序。完整执行从模板输出及未标记 `execution.pure` 的启用节点追溯祖先。局部执行从指定目标追溯。画布顺序、节点组、输出是否悬空都不能替代明确的业务依赖。预览内部节点还要处理所在的循环、并行等结构边界。

| 结构 | 已有代码行为 | 对多光源拍摄的影响 |
| --- | --- | --- |
| 普通 DAG | 同一输出可分给多个下游，消费者不会各自重跑来源节点 | 同一张图片分给多种算法只拍一次，A、B、C 三个采集节点各自取图。设备顺序由 `session` 边约束，切光和本拍放行由摘要及 `ready` 边约束 |
| [Selection](../../backend/service/application/workflows/execution/selection.py) | 仅执行选中分支，分支不能任意跨界输出，外部依赖要在 Start 之前就绪 | 条件复拍节点必须在相应分支体内。仅把下游结果接入条件选择无法阻止已执行的曝光 |
| [For Each](../../backend/service/application/workflows/execution/foreach_plans.py) | 执行器按输入数组逐项执行，迭代共享本次运行的元数据。[End 的 result](../../backend/nodes/core_nodes/logic/control/for_each_end.py) 为 `value.v1`，体内节点不能直接充当模板输出 | 收集拍摄摘要或检测值。迭代内打开的相机须在迭代内显式关闭，只依赖 Run 结束清理会影响下一轮。不能把同一旧会话引用反复送入各轮 |
| [Parallel](../../backend/service/application/workflows/execution/parallel.py) | 显式分支执行，边界校验限制交叉连线和越界输出。分支浅复制执行元数据，执行器事先准备共享锁 | 同机操作以一条链串联。两台相机是否能并发，还取决于节点类型策略、SDK、总线和内存 |

[并发策略推导](../../backend/nodes/concurrency_policy.py)只提升已核对的类别。[并行调用保护](../../backend/service/application/workflows/execution/parallel_safety.py)只有处在显式 Parallel 分支内才按策略加锁。`serialized` 按 `node_type_id` 共享锁，`exclusive` 的节点使用一个共享的排他锁，`thread-safe` 直接调用，`unsupported-in-parallel` 拒绝进入分支。排他锁与按类型锁彼此独立。两者均不按相机序列号区分，也不跨独立 Run、进程或主机。

**海康接入**　首版保留保守并发策略，按序列号跨进程独占和厂商独占打开独立实现。即使类型锁串行化两次拍摄，也不能保证整个“配置 → 换光 → 拍摄”链不被其他操作插入。并行等待锁会占用节点预算，获得设备操作权后必须再次检查取消与剩余时间。不同序列号同类型节点的真正并发需另行验证。

### 三光源执行器实测

在内存中组装 21 个节点和 23 条边。使用实际 `WorkflowNodeRuntimeRegistry`、`WorkflowGraphExecutor`、`core.logic.object-pick`、图像注册表和工作流资源作用域。相机及 PLC 处理函数为模拟实现，PLC 端口来自现有目录。局部执行先用 `build_node_execution_scope_template` 裁剪。测试驱动在执行器外显式调用 `finalize_workflow_resources`，没有启动服务或 Worker。

| 输入或故障 | 模拟拍摄序列 | 资源处理 |
| --- | --- | --- |
| 完整执行 | A、B、C，分别读回正确图像 | 图内关闭一次，外层不重复关闭 |
| 以 B 为局部执行目标 | A、B | 下游关闭不在目标范围，外层释放一次 |
| 以 ROI 为目标 | 无 | 打开和配置后外层释放一次 |
| B 的等灯节点失败 | 仅 A | 未发 B、C 的命令，外层释放一次 |

上述结果覆盖图执行、映射、阶段失败和清理衔接。真实灯控、SDK、设备异常退出、预览界面提示和已发布实例的时序均未验证。尤其要注意，作用域只能关闭已登记的资源，不会自动执行遗漏的“关灯”业务节点。

## 6. 资源、图像和超时

### 会话与清理

SDK 迁移后的 UVC 路径可按[入口](../../custom_nodes/camera_nodes/backend/entry.py) → [打开节点](../../custom_nodes/camera_nodes/providers/usb_uvc/backend/nodes/open_device.py) → [会话表](../../custom_nodes/camera_nodes/providers/usb_uvc/backend/runtime/sessions.py) → [显式关闭](../../custom_nodes/camera_nodes/providers/usb_uvc/backend/nodes/close_device.py)跟读。会话表通过[作者 SDK](../nodes/author-sdk-v1.md) 的 `request.run_resource` 在工作流运行范围内复用，并登记兜底清理。`camera-session.v1` 限定 USB/UVC，UVC 的后台流和最新帧语义不能证明 MVS 收到的是本次曝光。

- [`SnapshotExecutionService`](../../backend/service/application/workflows/snapshot_execution.py) 在进入图之前取得工作流作用域，准备图像注册表、时限和执行上下文，在外层 `finally` 调用[资源回收](../../backend/service/application/workflows/resource_finalization.py)。单独调用 `WorkflowGraphExecutor.execute` 时必须由调用方提供同等清理。直接测试 handler 更不能假设真实 Worker 自动接管资源。
- [`ResourceScope`](../../backend/service/application/runtime/resource_scope.py) 支持回收登记、幂等关闭和失败保留。`close_resource` 会调用关闭函数，`unregister` 只解除登记。显式关闭选择一种路径，避免双重释放。`get_or_create` 在锁内执行工厂，仅适合创建轻量会话表。会话按本次作用域查找，验证真实对象归属、代次和顺序号后才能操作。
- 清理先处理标为 `before_external_cleanup` 的借用，再处理外部清理任务，最后逆序关闭剩余资源。关闭失败会保留到进程作用域并产生 `WorkflowResourceCleanupError`。关闭函数本身需有界。Worker 被强制结束时不能依赖 Python 的 `finally`。
- [持久化脱敏](../../backend/service/application/workflows/runtime_payload_sanitizer.py)针对部分特殊字段。实测 `image_handle` 被替换，模拟 `session_handle` 原样保留。[预览端口值](../../backend/service/application/workflows/preview/values.py)也可能交付可序列化对象。会话引用只携带当次执行内可核验的非敏感标识，禁止写入原生指针、凭据、可跨进程重开的标识或设备控制命令。

### 图像从相机到工作台

[`register_image_matrix`](../../backend/nodes/runtime_support.py)规范化矩阵后交给 `ExecutionImageRegistry`，记录图像属性和内容摘要，返回 `transport_kind=memory` 的 `image-ref.v1`。本次以连续的 `uint8` 灰度和彩色数组验证，登记后原数组与注册表矩阵共享内存。清零源数组后读回内容也变成零。**必须在归还 SDK 缓冲之前完成独立复制，或让转换器直接写入自有数组。** 登记后保持矩阵只读，禁止复用其存储拍下一张。

[预览生命周期](../../backend/service/application/workflows/preview/lifetime.py)根据消费者释放引用，对自定义节点的已知输入还会保守持有到相应作用域结束。预览应将图像连接到 [`custom.amvar.ui.image-preview`](../../backend/nodes/core_nodes/io/image/image_preview.py)生成显示 body。普通图像引用、可显示的响应和长期存储对象各有单独用途。[Trigger 结果交接](../../backend/service/application/workflows/trigger_sources/output_delivery.py)在执行资源清理前准备被选中的图片，支持范围取决于调用方式。跨 Run 需要原图时使用明确的保存节点。

### 超时和取消

[超时策略](../../backend/service/application/workflows/execution/node_pack_timeout.py)按包 ID 和版本匹配 `defaultSeconds` 及 `killGraceSeconds`。`maxSeconds` 不会自动给某一节点延长时间。[执行控制](../../backend/service/application/workflows/execution/execution_control.py)取整图、节点和操作预算的最早截止时间。节点采用 `build_node_execution_control`、`raise_if_cancelled_or_expired` 和有界等待，发令前、等待中、转换及返回前均检查。执行器在处理函数返回后还会检查超时，外部可能得到失败而相机已经曝光。

[预览进程池](../../backend/service/application/workflows/preview/pool.py)和[正式 Worker 管理器](../../backend/service/application/workflows/worker/manager.py)按节点调用标识跟踪生命周期，超时先通知取消，宽限耗尽可终止所属进程。正常调用直接执行处理函数。不能把进程终止理解为某一个节点回滚，也不能据此自动补拍。

## 7. 预览、发布与升级

| 路径 | 代码事实 | 验证重点 |
| --- | --- | --- |
| 编辑预览 | [预览执行服务](../../backend/service/application/workflows/preview/execution.py)复用快照执行，按目标裁剪范围。预览 Worker 在空闲边界刷新，比较已启用 manifest 的序列化签名，变化时重新装配注册表。仅增删禁用包会保留模型和图像缓存 | 仅修改 Python 或目录文件不能依赖清单签名触发热更新。开发验证需确认实际加载版本，必要时重启测试 Worker。局部预览会执行上游有副作用节点 |
| 正式发布 | [依赖快照](../../backend/service/application/workflows/app_version_service.py)收集模板内所有节点类型，包含禁用的实例，记录节点定义摘要、版本、直接与传递包依赖和清单摘要 | 节点实例禁用与节点包禁用是两层机制。禁用一个实例不会自动消除模板的包依赖。冻结的依赖记录不包含厂商 DLL 或相机配置实测结果 |
| 启动复核 | `require_current_execution_identity` 对当前或冻结身份标有 `requires_execution_review` 的节点比较执行身份，变化时要求重新审核发布。正式 Worker 另核对快照指纹 | 建议对改参、拍照和 IO 等具有现场副作用的定义设置 `metadata.requires_execution_review=true` 并测试旧发布行为。此项不提供源码逐文件校验，代码变更仍需升版 |
| 安装、启停与回滚 | [管理路由](../../backend/service/api/rest/v1/routes/workflows/node_pack_admin.py)、[变更控制](../../backend/service/api/rest/v1/routes/workflows/node_pack_changes.py)与[影响分析](../../backend/service/application/workflows/node_pack_impact.py)处理影响检查、活动实例、操作记录和目录刷新。版本库拒绝同版不同内容 | 验证禁用状态下的安装、启用后诊断、运行中变更阻断、失败回退、恢复及重新打开设备。停止入口并结束在途操作后再变更 |
| 发行 | [发行装配](../../backend/maintenance/release_assembly.py)会复制 `custom_nodes` 源目录 | 禁用不等于从发行文件移除。SDK 与驱动单独管理，不将本机开发环境、设备配置、现场日志或测试图像写进包目录 |

## 8. 接入检查顺序

1. **用最小包验证入口**。同时检查默认禁用、启用但无 SDK、诊断失败时其他节点可用。校验目录生成一致性、节点 ID 与处理函数集合、包版本与节点版本、依赖及分类。参考[本地加载器测试](../../tests/test_local_node_pack_loader.py)、[运行注册测试](../../tests/test_workflow_runtime_registry_loader.py)和[包集合测试](../../tests/test_node_pack_taxonomy.py)。现已将独立包纳入显式包集合。
2. **再验证纯配置和模拟会话**。借鉴 [UVC 模拟测试](../../tests/test_usb_uvc_nodes.py)，把零拍、单拍、连续多拍、禁用上游、同机冲突、旧引用、预览截断、错误关闭纳入包内回归。测试直接调用处理函数、真实图执行器，以及完整预览和正式 Worker 三个层次。仅模拟 SDK 和外部灯控。
3. **最后接实机**。先试单拍，再做参数切换后首帧、三光源、掉线、超时、强停和重新接管。每次记录工件、拍次、当前及目标配置、实际帧信息、关灯和释放结果。详见[海康节点包设计](hikrobot-mvs-camera.md)与[参数及 ROI 设计](hikrobot-mvs-parameters.md)。

### 接入前回归记录

本次选取 26 个测试文件，共 224 个不同用例。两批首次运行合计 219 项通过、5 项失败。3 项安装事务测试在 Windows 临时目录执行 `os.replace` 时出现 `WinError 5`，更换临时目录并单独复测后均通过，原因尚未确定。其余 2 项与当前目录基线有关，未改动源码或测试断言。

- [核心分类测试](../../tests/test_node_catalog_taxonomy.py)仍期望 232 个核心节点。提交 `f1e473f3` 新增 `core.logic.anomaly-results-batch-to-items`、`core.model.anomaly` 和 `core.model.anomaly-batch`。实际 `core.logic.transform` 为 31 个，`core.model.inference` 为 15 个，预期分别为 30 和 13。新增 MVS 包只应影响自定义包集合及已启用时的目录，不应改变核心节点数。
- [目录条件请求测试](../../tests/test_node_catalog_conditional_requests.py)期望 `Vary` 精确等于 `Authorization`，实测为 `Authorization, Origin`。该用例在首个响应头断言停止。另用测试客户端分别携带和省略 Origin 发起读取，均返回 200。随后携带原 ETag 或 `*` 均收到保留 ETag 的空 304，`Vary` 仍包括这两项。此次补验未覆盖权限分支。

后续验证可从仓库根目录执行以下聚焦测试。命令只覆盖节点和图执行的主要路径，不包含厂商 SDK 或现场联调。

```powershell
conda activate amvision
python -m pytest -q tests/test_workflow_graph_executor.py tests/test_workflow_parameter_inputs.py tests/test_workflow_runtime_registry_loader.py tests/test_usb_uvc_nodes.py tests/test_workflow_resource_scope.py tests/test_workflow_parallel_nodes.py tests/test_workflow_selection_nodes.py tests/test_workflow_for_each_node.py
```
