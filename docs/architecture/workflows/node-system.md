# 节点系统

## 系统操作与显示节点

amvar 已有的业务功能通过节点参与编排。节点映射端口和参数，调用工作台与 SDK 共用的应用服务，再将结果交给下游。业务校验、任务提交、状态查询和资源生命周期由原服务负责。新增操作时先核对已有接口，缺少的通用能力在原服务中补齐。

同一部署的同一调用通道由一个管理方负责。不同应用可共同使用，Worker 不创建模型部署管理器。控制应用退出后，其他应用仍可调用已启动的共享部署。详见[部署控制与状态](../models/deployment-runtime.md#部署控制与状态)。

系统业务包和工作台界面包分别交付，使用[公开 SDK](../../../sdks/node/README.md)登记端口、参数、显示方式及操作。宿主保留授权、项目范围、任务续接、设备共享、图像传输和离线渲染。官方操作在绑定时校验包、节点、端口及参数签名。第三方显示节点使用自己的执行函数和 `display_v1` 输出声明，无需申请系统操作权限。

已有快照保留原标识并复用宿主处理器。新图从受管包目录选取节点，应用导出记录包依赖。迁移时复制原图，在副本中替换节点并检查连线，先验证再发布新版本。切换实例由操作人员决定。参见[联调记录](workflow-entries-validation.md)。

> 当前状态：本页描述已经落地的可信节点执行边界。Preview 在独立可复用的 Preview Worker 内执行，先协作取消，必要时终止所属 Worker；正式 Runtime 使用 generation 级共享取消信号，并以整个 Runtime worker 作为 Node Pack 超时后的强制终止和自动恢复边界。实现不创建每节点进程或隐藏重试。

## 自定义节点执行

自定义后端必须通过 SDK 清单、目录、依赖和源文件检查，由 `Registrar` 登记。宿主只向节点传递本次调用的输入、参数和已获授权的能力。节点包可以单独安装，应用发布时记录所用包的内容摘要。修改草稿不会改变运行实例绑定的发布版本。

受管后端包的版本目录只读。首次导入和运行中延迟导入都从已校验的源码编译，不在包内读写字节码缓存。版本目录出现额外文件时，重新加载会拒绝该包。

同一次后端启动中，服务进程通过内部启动通道把已通过的静态检查摘要交给受管 Workflow Worker。源码检查按文件内容、包内路径及允许导入的模块区分。内存中最多保留 4,096 条摘要。未命中时重新检查，服务重启后从空集合开始。

JSON Schema 每份声明都检查引用、循环和展开规模。完整定义按原内容计算摘要。检查属性声明是否符合 Draft 2020-12 时，字符串标题和说明、允许任意 JSON 的默认值和常量可复用相同规则的检查结果。该处理只作用于当前属性的元模式检查，保留嵌套字段、实际参数校验、常量约束和发布指纹。类型错误的标题和说明仍会被拒绝。

Worker 仍读取实际文件并核对安装指针、制品摘要、依赖来源及发布执行锁。静态摘要不来自应用包、项目参数或磁盘缓存，不授予执行权限。普通启动、故障恢复和预留进程首次分配使用同一规则。Conda 开发环境与随包 Python 共用实现，不需要新增服务、依赖或数据库表。

三维计算使用 `amvar_node_sdk.cloud` 的数据契约。宿主按项目和运行身份核对文件与数组，按节点权限控制资产保存、导出和预览。延迟读取使用当前消费节点的时限。点云预览的多路证据和显示数据受 `point_cloud.preview.max_body_bytes` 限制。几何特征与测量证据的结构和 SDK 完全一致时，宿主使用对应的模型严格校验。构建与依赖见[三维节点包](../../../custom_nodes/metrology3d_nodes/README.md)。

## 定位

核心扫描、自定义节点注册、工作流执行和资源释放的源码入口与验证记录见[工作流节点实现核对](../../development/workflow-node-code-map.md)。

节点系统是 amvar 的可组合能力边界。平台通过统一 NodeDefinition、Node Catalog、payload contract 和执行器，把 Core Node 与安装的 Custom Node 放入同一张 Workflow 图。场景化协议、硬件桥接、行业规则和大型扩展模型优先进入 Node Pack，不写入平台主链。

节点分类和一级 pack 拆分见 [节点分类](node-taxonomy.md)，manifest 字段见 [Node Pack manifest](../../nodes/node-pack-manifest.md)。

目录最新文件、变化样本、本地文件记录和有界读取规则见 [本地文件选择与读取](local-file-reading.md)。

## 组成

| 组成 | 职责 |
| --- | --- |
| Core Node | 平台稳定的逻辑、集合、图片、ROI、模型调用和控制节点 |
| Custom Node | Node Pack 提供的协议、设备、算法或行业节点 |
| Node Pack | manifest、Catalog、Python handler、依赖和资产的分发单元 |
| Node Catalog | 前后端共享的节点、端口、参数和能力目录 |
| Runtime Registry | 把 `node_type_id` 映射到可信 Python handler |
| Workflow Executor | 按图、结构节点和 enabled 状态调度 handler |

## 依赖方向

```text
manifest + catalog
       ↓ load / validate
NodeCatalogRegistry + RuntimeRegistry
       ↓
Workflow Template → Executor → Node handler
       ↑                    ↓
frontend editor       payload / result
```

- 前端只消费 Catalog，不复制 Python 节点定义。
- Template 保存节点实例、参数、边、分组和 UI state，不内嵌完整 NodeDefinition。
- 执行器按 payload type 检查连线与运行输入，节点不自行修改图结构。
- Node Pack 不直接拥有 Task、ModelVersion、Deployment 或 Workflow Runtime 等平台资源。

## Core 与 Custom 边界

Core 保留：

- 通用图执行、集合、条件、结构控制和 payload bridge。
- 标准图片引用、ROI、结果类型和模型 Deployment 调用。
- Node Pack 生命周期、版本、Catalog 合并和错误映射。

Node Pack 承担：

- OpenCV 专项算法、YOLOE、SAM3 等可选能力。
- HTTP、数据库、PLC、目录、USB/UVC、厂商 SDK 和 MES 集成。
- 客户或行业特定的规则、结果变换和回调。

相机、PLC、传感器和机械臂驱动不是核心平台能力。需要直连时由明确安装和启用的 Node Pack 实现。

## Manifest 与依赖

本地 ZIP 的 `distribution.json` 标识发布者、包和发布编号。后端和界面各自定版，至少交付一侧。界面使用 `ui/extension.json`。后端使用 `backend/manifest.json`，主要字段如下。

- `id`、SemVer `version`、category 和 display metadata
- capabilities 与 pack dependencies
- workflow catalog 和 backend entrypoint
- 节点配置 schema 通过 Catalog 中的 `parameter_schema` 声明，清单中提供 timeout 与 `enabledByDefault`
- 平台/Python/操作系统或厂商 runtime 的兼容范围

依赖包单独导入。Python 库和本机运行库由宿主预置，安装和回滚不运行 pip、npm 或安装钩子。启用时检查依赖与兼容范围，应用发布时冻结所用后端和传递依赖。缺少依赖或版本不匹配时，报告受影响的能力及原因，无关节点仍可使用。

## 可信执行模型

本地工业视觉部署把 Node Pack 的安装与启用视为使用者已经完成的信任选择：

- Core、内置和第三方节点使用同一套进程内 handler 调用。
- Preview 在独立 Preview Worker 内直接执行可信节点；backend-service 管理会话、容量与显示交付。
- 正式 Workflow App 在长期 Runtime worker 内直接执行节点。
- 普通节点直接调用 handler，不为每个节点创建进程。节点只能使用宿主授予的 SDK 能力。
- 安装预检不导入包代码。提交时，宿主在独立子进程中验证将启用的后端入口和处理函数。预存其他版本时也可能执行注册检查，依赖未满足时延至启用时复核。注册阶段不得打开设备或启动采集。

Workflow Runtime worker、Deployment 常驻进程和后台 Worker 是服务生命周期与故障恢复边界，不是节点权限沙箱。未经信任的代码必须使用独立服务或操作系统级 container/sandbox，不用 manifest 字段伪装成安全隔离。

## Node Pack timeout

Node Pack manifest 的 `timeout` 固定包含 `defaultSeconds`、`maxSeconds` 和 `killGraceSeconds`。默认使用 `defaultSeconds`。仅满足[交互预览条件](../../nodes/node-pack-manifest.md)的调用使用 `maxSeconds`。当前没有节点实例级 override。HTTP、数据库、相机等节点参数中的 timeout 是业务 I/O timeout，不能覆盖执行器 timeout。

有效执行 deadline 取 Workflow 剩余时间与本次调用适用预算的较小值。先到期的一方决定超时类型。

Preview 的执行边界如下：

- execution context 向 handler 提供 monotonic deadline 和 cancellation Event；
- handler 可在连接等待、循环或分批处理的安全点协作退出；
- 超过协作退出期限时终止对应 Preview Worker，确认执行退出后释放资源和容量；
- 不创建每节点子进程，不自动重放执行；会话和并发限制见 [编辑态 Preview 执行](preview-execution.md)。

正式 Runtime 的强制边界如下：

1. 每个 worker generation 创建一个新的 `multiprocessing.Event`，分派 Run 前由 manager 清理。
2. 只有能按 pack id 和精确版本解析 timeout policy 的 Node Pack handler 才通过现有 response queue 发送 `node-started` / `node-ended`；Core Node 不发送这组控制消息。
3. 每次实际 handler 调用使用一个 32 位十六进制 `node_invocation_id`。ForEach 重复调用和 Parallel 并行调用分别登记，互不覆盖。
4. manager 在一个 invocation map 中观察最早 deadline，不创建每节点 timer。第一次超时原因一经固化便不能被迟到的 `node-ended` 清除；其他并行超时只能缩短强制终止时刻。
5. 到期时 manager 设置共享 Event，取消整个 Run。`killGraceSeconds` 到期仍无结果时终止该 generation，持久化 `timed_out` 和 `runtime.node_timed_out`，再按 Runtime 的 `desired_state` 自动拉起新 worker。
6. 超时 Run 不自动重放，避免重复执行文件写入、PLC、HTTP 回调等有副作用节点。旧 generation 的生命周期消息和 Event 不能作用于新 generation。

生命周期消息只属于控制面，不进入节点 payload。跨进程图片继续走 LocalBuffer，执行内 memory image-ref 由 registry 管理；timeout 协议不会复制图片或改变节点公开输入输出。

## 外部调用

HTTP、数据库、PLC、相机、ObjectStore 和模型资源由节点通过项目公开接口或对应 SDK 直接使用。节点负责：

- 明确连接、读取、执行和取消超时。
- 把外部错误映射为稳定节点错误。
- 对有副作用操作使用业务可识别的幂等键。
- 不加入隐藏排队、无限重试或吞掉错误的降级路径。

Trigger adapter 负责把外部事件转换成 Workflow Run 请求；业务图仍由稳定 Workflow Runtime 执行，监听器不复制一套图执行器。

## 参数与端口

- JSON Schema 是参数约束事实来源，UI schema 只描述控件呈现。
- `number` 应显式声明适用的 `multipleOf` 和范围。前端可提供控件步长回退。后端[动态参数解析](../../../backend/service/application/workflows/execution/parameters.py)校验已绑定的属性，未绑定的静态参数和跨字段规则仍需节点自身验证。
- 输入输出端口必须声明版本化 payload type。
- 隐式类型转换禁止；需要转换时使用明确 bridge 节点。
- `node_type_id`、端口或 payload 的破坏性变化必须同步版本、示例、迁移和测试。
- 需要在运行时由其他节点或 App Entry 赋值的参数必须通过 `parameter_input_bindings` 显式绑定到可选 `value.v1` 输入端口；连接值覆盖固定参数，断开后恢复固定参数。
- 参数输入框与参数端口在编辑器中共存。未声明绑定的参数保持固定值，不根据名称或 schema 自动暴露端口。
- Parallel、ForEach、Selection 的执行计划参数以及资源、安全和 timeout 参数默认不得动态绑定。

详细契约、运行时优先级和验收门禁见 [Workflow 参数输入](parameter-inputs.md)。

### 通用参数编辑器

节点不能通过 `node_type_id` 在前端硬编码专用参数面板。需要比基础 string、number、boolean 或 JSON 文本框更明确的编辑方式时，由 parameter schema 的 `x-amvision-ui.widget` 声明受控控件类型，Catalog 编译为稳定 `NodeParameterUiField.widget` 后由编辑器统一渲染。未声明时固定使用 `auto`。

`color-map` 用于 `名称 → #RRGGBB` 的通用颜色映射。参数本身必须继续使用 JSON object，键名是业务关联事实，行位置和画布位置没有运行时语义。schema 应同时声明 `propertyNames` 和 `additionalProperties`，颜色值保留 `^#[0-9A-Fa-f]{6}$` 校验。例如：

```json
{
  "type": "object",
  "propertyNames": {
    "type": "string",
    "minLength": 1,
    "title": "Class Name"
  },
  "additionalProperties": {
    "type": "string",
    "title": "Color",
    "format": "color",
    "pattern": "^#[0-9A-Fa-f]{6}$"
  },
  "default": {},
  "x-amvision-ui": {
    "widget": "color-map"
  }
}
```

编辑器以紧凑摘要显示颜色数量和色块，在独立编辑层中按键名增删和选色；只有点击应用才原子写回参数。空键、重复键、非字符串值和错误 HEX 必须阻止提交，高级 JSON 编辑也不得静默接受重复键。参数端口连接后控件只读，连接值仍按统一优先级完整覆盖固定 object，不执行隐式合并。Draw Regions、检测框、分割区域、Pose、OBB 和后续状态颜色节点复用同一控件及 object 契约。

### 文本、JSON 与文件输入组合

App Entry 输入进入图以后继续使用现有版本化 payload，不创建按 binding id 命名的专用数据类型。通用组合规则如下：

- `text.v1` 通过 `core.logic.text-to-value` 显式取得正文字符串，再进入 `value.v1` 字符串节点；
- `core.logic.string-concat` 只拼接两个字符串，不解析占位符，也不把数字、布尔、对象或数组隐式转成字符串；
- `core.logic.scalar-to-string` 只显式转换字符串、有限数字和布尔值，`null`、对象和数组必须选择其他明确节点；
- `value.v1` 对象通过 Extract Value Field、Object 和 List 节点读取或重组，字段路径和其他运行时参数仍通过显式参数端口覆盖；
- `file-ref.v1` 只有经过 File Read Text、File Read JSON 等有界节点才读取内容；`file-refs.v1` 可以按动态索引取单项，也可以只导出有序元数据列表；
- 不提供 `value.v1 → file-ref.v1` 反向转换，避免普通 JSON 伪造 ObjectStore 文件引用。

`String Value`、`Number Value` 和 `Boolean Value` 是无输入的固定值源，不承担转换或拼接。运行时数据处理由独立纯函数节点完成，避免固定参数和连接值优先级重复。

### 确定性对象与列表装配

Workflow 不得用多输入端口的数组位置推断字段名、更新路径、覆盖方向或列表序号。节点在画布中的坐标、拖动顺序和 Template JSON 数组顺序都不是业务数据。通用结构节点采用以下显式契约：

- `core.logic.object-field` 把一个顶层字面量 `key` 和一个 `value.v1` 封装为不可拆分的 `object-field.v1`；`key` 可以是固定参数，也可以由可选参数端口动态提供，不把点号解释为嵌套路径。
- `core.logic.object-build` 只接收 `object-field.v1` 集合和可选静态 `fields`。字段重复时明确失败，不用连线先后决定覆盖结果。
- `core.logic.object-set-path` 每次只按一个明确 `path` 更新一个值；多个更新通过节点串联表达执行顺序。
- `core.logic.object-merge-pair` 使用固定的 `Base` 与 `Overlay` 端口表达覆盖方向；冲突策略必须显式选择。
- `core.logic.list-item` 把一个非负 `index` 和一个 `value.v1` 封装为 `list-item.v1`；`core.logic.list-build` 按显式 index 排序，重复或不连续时明确失败。

`object-field.v1` 和 `list-item.v1` 是通用 Core payload，不属于某个业务节点；两者都可以通过 Payload To Value 显式进入普通 `value.v1` 对象处理链。执行器保存的输入顺序只用于执行既有端口语义，不得作为字段和值等业务关系的表达方式。

旧版 `core.logic.object-create`、`core.logic.object-update`、`core.logic.object-merge` 和 `core.logic.list-create` 只用于既有发布快照兼容执行，在新节点面板中隐藏。新建或重新发布的 Workflow 必须迁移到上述显式节点，不能继续生成位置配对结构。

### 通用日期时间模板

节点需要把运行时本地时间写入文本、目录或文件名时，统一使用 `backend.nodes.render_date_time_template`，不得在各节点内重复实现 `strftime`、正则替换或专用 token。大括号表示一个日期时间格式块，不表示固定字符串；块可以组合，也可以拆成多个块，例如：

- `{YYYYMMDDhh}`
- `{DDMMYYYY hhmmss}`
- `{YY}`、`{YYY}`、`{Y}`
- `saveimage-{YYYY}-{MM}-{DD}-{hh}-{mm}-{ss}-{SSS}.jpg`

字段大小写敏感。`Y` 最多四位，`M`、`D`、`h`、`m`、`s` 最多两位，`S` 最多三位；短字段从固定宽度值右侧取对应位数，例如 2026 年的 `{YY}` 为 `26`，21 日的 `{D}` 为 `1`。因此 `{DDD}`、`{YYYYY}`、`{MMM}` 和 `{SSSS}` 必须明确失败。一个模板中的所有块使用一次性捕获的同一时间点；调用节点可以通过显式 `context` 映射复用 `{node_id}` 等上下文占位符。

通用解析器允许日期时间文本常用的空格、`T`、`-`、`_`、`.`、`:` 和 `/` 分隔符。具体节点仍必须在展开后执行自身边界校验，例如 Save 节点文件名禁止目录分隔符和 Windows 非法字符，保存目录则可以使用 `/` 形成日期层级。

`core.logic.format-date-time` 把通用日期时间模板公开为 `value.v1` 字符串节点。节点每次执行只捕获一个 runtime 主机本地时间点；需要多个下游节点使用完全相同的时间文本时，应复用同一个节点输出。`core.logic.string-concat` 会原样保留日期块，因此也可以先拼接，再交给明确支持日期模板的下游节点展开。

### Save 节点保存契约

`core.io.image-save`、`core.io.video-save`、`core.output.json-save-local` 和 `core.output.text-save-local` 统一使用 `save_directory` 与 `file_name`：前者只表示保存目录，后者只表示完整单级文件名。两个参数都提供显式可选 `value.v1` 输入端口，连接值优先，未连接时使用节点保存的固定值。目录和文件名在一次节点执行中共用同一个时间点与上述通用日期时间模板；固定名称和 `result-{YYYY}-{MM}-{DD}-{hh}-{mm}-{ss}-{SSS}.json` 这类组合名称使用同一套规则。

Save Image、Save Video 和 Save JSON 还统一公开 `overwrite` 参数及可选动态输入。关闭覆盖时先尝试原名，再依次尝试扩展名前的 `_001`、`_002`；最终创建使用原子不覆盖操作，多个 workflow/runtime 同时写入同一目录时不能通过“先 exists、后覆盖写”的竞争窗口丢失文件。视频文件始终按 1 MiB 分块流式复制，不因冲突编号把完整视频加载进内存。Save Text 保留文本特有的 `overwrite`、`append`、`fail-if-exists` mode 和追加幂等 journal，不引入第二套目录或文件名规则。

文件格式边界仍由各节点明确校验：Save Image 校验图片编码与扩展名，Save Video 校验 `.mp4`/`.avi` 与 container，Save JSON 只接受 `.json`，Save Text 不限制文本扩展名。最终实际路径通过 `saved_output.object_key` 或 `saved_output.local_path` 返回。该策略不增加 workflow 调用队列、隐藏重试或等待。

生产结果按保存时间、最大文件数量或两者组合执行的清理由独立 `core.io.storage-retention-cleanup` 节点处理，不向各 Save 节点增加隐式删除配置。清理节点保持普通 Core Node 的调用语义：调用时执行一次，不创建定时线程，不提供内部检查间隔。完整参数、路径安全、跨 Runtime 并发和验收边界见 [保存结果保留清理节点](storage-retention-cleanup.md)。

## App Entry 多类型输入

App Entry 是公开 binding 边界，不是新的节点执行器。当前 `request_image_ref`、`request_image_base64` 等名称只是可重命名的默认 binding id；节点连线和 Runtime 校验仍由 `image-ref.v1`、`image-base64.v1`、`value.v1` 等版本化 payload 决定。

当前 Runtime JSON 请求可以同时提交多个已声明 binding，结构化值使用 `value.v1`。HTTP Runtime、Trigger、LocalBuffer、前端和 .NET SDK 的已交付边界与验证记录见 [Workflow App 输入契约](app-inputs.md)。

## Parallel、ForEach 与节点组

- Parallel 和 ForEach 是 Core 结构节点的执行语义，不由普通 Node Pack 自行实现调度器。
- `max_concurrency` 限制显式 Parallel 分支并发数。[当前执行器](../../../backend/service/application/workflows/graph_executor.py)中的 For Each 按输入顺序逐项执行，普通 DAG 不自动并行。
- 普通节点不提供 `parallel` 开关；同类节点能否同时执行由显式 Parallel 边界和 NodeDefinition `concurrency_policy` 共同决定。
- `Payload To Value` 能接收的正式结构化 payload 应具有对称的 `Value To ...` 恢复路径，确保 Parallel、ForEach 和集合节点不会形成只能生成、不能继续消费的数据孤岛。
- 画布节点组只影响布局与成员的最终 enabled 状态，不创建运行时子图或隔离进程。

详见 [Parallel 分支](parallel-branches.md)、[视觉并行与模型批量节点设计](vision-parallel-and-model-batch.md)与 [Workflow 编辑器](editor.md)。

## 说明节点与执行边界

Workflow 说明节点用于画布内文档，不属于 Core Node 或 Custom Node：不注册 NodeDefinition、不实现 handler、不声明 payload 和 runtime requirements，也不进入拓扑、Parallel、ForEach、Selection、Node Pack 依赖或 node record。

说明节点作为 `WorkflowGraphTemplate.notes` editor artifact 随 App Version 固化。修改说明会改变版本快照 fingerprint，但不会改变公开输入输出契约、Trigger mapping、SDK 调用格式或 Runtime 执行结果。说明内容不允许连接端口，也不能用说明节点替代 String Value、Text To Value 或其他实际文本数据节点。

详细字段、安全渲染、节点组成员关系和验收记录见 [Workflow 说明节点](note-nodes.md)。当前代码和真实 Workflow App 验收已完成。

## 生命周期

默认服务使用[本机安装 API v2](../../api/node-pack-installation.md)和整机受管安装库。后端和界面可以单独或联合安装、启停、升级、回滚和卸载。[工作台扩展 SDK](../../nodes/node-pack-workbench.md)按当前授权目录按需加载独立模块，也可直接复用宿主页面和面板。普通包变更无需重新构建工作台。

同机各进程共享安装根下的 `.amvision-node-packs/`。原始 ZIP 按摘要归档，每个包在所有项目中共用一套生效选择。管理员可下载仍有安装部分的原件。市场平台由其他仓库开发，amvar 暂缓[在线客户端接入](../../nodes/node-pack-marketplace.md)。

独立交付允许包间复用。工程师可以在图上连接来自不同包的节点。作者也可以通过 `dependencies` 声明对其他包公开算法或数据类型的依赖，提供方无需作为节点出现在图上。宿主在启用时检查版本和公开能力，发布时固定实际使用的依赖，变更时检查反向依赖。参见[连接器与 OpenCV 的实例](../../nodes/node-pack-progress.md#遗留问题与实施顺序)。

1. 静态预检 ZIP、声明、依赖、目录和受影响的项目。可先保存候选与原件。
2. 切换后端前检查目标包及反向依赖，要求相关服务、运行实例、触发与预览释放。提交时通过[跨进程使用锁](../../../backend/nodes/node_pack_leases.py)检查占用，在控制锁内复核代次与影响并原子替换生效指针。
3. 仅更换界面不改变生产执行身份。按包撤销旧视图，工作台保留图和参数草稿。界面失配、损坏或停用时提供通用编辑，必要的预览复核不可跳过。
4. 中断后对照持久记录与指针恢复操作回执。已发布应用按冻结依赖核对版本，未适配时禁止启动。卸载保留归属与审计。
5. 显式选择旧源码目录只用于独立开发和参考测试。旧包迁移后再使用新交付方式。

### 常驻应用与图入口

节点包提供节点和资源回调。工作流应用负责发布、实例启停、资源使用、健康检查和恢复。图定义各入口的执行范围，集成模块把外部协议接到指定入口。见[多入口应用](workflow-entries.md)。

## 验收

[D 阶段无硬件验收](../../nodes/node-pack-stage-d.md)记录软件专项结果。[F 阶段发行验证](../../nodes/node-pack-release.md)已在 Windows x64 CPU 的三种部署形态收尾。真机节拍、误漏检、长期稳定性和其他发行环境另验。厂商绑定授权、发行构建输入和业务集成各自的使用边界见[实施进度](../../nodes/node-pack-progress.md#遗留问题与实施顺序)。

- Core 与 Custom Node 在 Preview 和正式 Runtime 中使用同一 payload/参数语义。
- Catalog、Runtime Registry、前端端口和保存文档一致。
- 节点执行不产生 per-node 进程启动延迟或大图 Base64 复制。
- timeout、取消、异常和 Runtime 停止能释放文件、连接与 LocalBuffer 引用。
- Node Pack 超时只产生一个权威 `timed_out` 结果，整代 worker 自动恢复且不重放原 Run。
- pack 安装、禁用、升级、回滚和启动恢复保留明确版本与错误记录。
- 缺失外部依赖不会让无关 pack 或 backend-service 启动失败。

扩展开发入口见 [节点扩展](../../nodes/README.md)。
