# 工作流 JSON 规则

## 文档目的

本文档用于定义四类稳定对象：WorkflowPayloadContract、NodeDefinition、WorkflowGraphTemplate 和 FlowApplication。

目标不是把执行器一次做完，而是先把保存、加载、校验和后续执行依赖的 JSON 规则定下来，避免流程编辑器、custom nodes、API 绑定和 worker 执行各自发明一套结构。

## 适用范围

- payload 规则的最小字段
- NodeDefinition 的最小字段
- 图模板与可执行流程应用的边界
- custom_nodes 目录与 node pack 规则的关系
- Python 环境中的保存、加载和校验方式

## 边界结论

- Workflow 使用版本化 JSON 契约保存和加载图、节点和 binding，交互方向与 ComfyUI workflow 类似
- 可执行 Workflow App 是运行环境加载的不可变发布快照，不是单独的 exe 产物
- 图模板只负责节点图结构、参数状态、逻辑输入输出和编辑器状态
- 流程应用只负责引用哪一份图模板，并把模板暴露的逻辑输入输出绑定到 API、HTTP 回包、ZeroMQ、PLC、上传等现场端点
- 训练、验证、转换、推理这些重任务仍然由独立 worker 进程承担，不把节点图执行器设计成替代它们的一体化单进程运行器
- deployment 资源创建与运行态控制应继续依赖 backend-service 已装配的 deployment control plane，而不是在 workflow execute 过程中另起一套 workflow-local deployment 服务

## 对象分层

### 1. WorkflowPayloadContract

payload 规则定义“端口上传的是什么”。

当前最小字段包括：

- payload_type_id：稳定类型 id，例如 image-ref.v1、image-refs.v1、detections.v1、contours.v1、measurements.v1、response-body.v1、http-response.v1
- transport_kind：传输方式，例如 inline-json、artifact-ref、hybrid
- json_schema：结构说明
- artifact_kinds：涉及的 artifact 类型，例如 image、report、preview

这里不要求所有图片都以内联 base64 在节点之间流动。对于图片、预览图、裁剪图、模型产物等大对象，推荐传 artifact 引用，而不是把大二进制塞进节点边。

### 2. NodeDefinition

NodeDefinition 定义“节点能接什么、吐什么、怎么运行”。

当前最小字段包括：

- node_type_id：稳定节点类型 id
- category：节点分类。Core 与 OpenCV 使用 namespace、一级分类、二级分类三段 key，
  例如 `core.model.inference`、`opencv.image.color`、`opencv.output.render`
- implementation_kind：core-node 或 custom-node
- runtime_kind：python-callable、worker-task、service-call
- version：单个节点实现版本；Custom Node 必须在源定义中显式填写，Core Node 未填写时才允许使用当前后端版本
- input_ports / output_ports：端口定义，端口直接引用 payload_type_id
- parameter_schema：参数 schema
- parameter_input_bindings：显式声明可由可选 `value.v1` 输入端口在运行时覆盖的参数；未声明的参数保持固定值
- runtime_requirements：运行依赖，例如 opencv-python、numpy、特定 worker pool
- node_pack_id / node_pack_version：仅 custom-node 需要

这层是节点目录，不是流程实例。

参数输入绑定不创建新的边格式。绑定端口仍是正式 `input_ports`，连接仍保存在 `WorkflowGraphEdge` 或 `template_inputs`；节点实例的 `parameters` 保存未连接时使用的固定回退值。运行时固定采用“连接输入、固定参数、schema default”的优先级，不允许节点自行改变优先级。

`version` 与 `node_pack_version` 不能混用：前者描述单节点实现，后者描述整个自定义节点包。一个 `0.1.4` 节点包可以同时包含 `0.1.4` 的已修改节点和 `0.1.3` 的未修改节点。两种版本都不得高于当前后端版本，避免前端展示尚不受当前运行时支持的节点能力。

拆分维护的 Custom Node 以 `workflow/catalog_sources/` 或分类目录下的单节点 JSON 为版本事实源，生成后的 `workflow/catalog.json` 只作为派生产物。节点实现或公开契约发生变化时，只递增实际变化节点的 `version`，随后重新生成 catalog；加载器和测试会拒绝缺少显式 `version` 的 Custom Node，防止后端版本升级时未修改节点被隐式改版。

### 3. WorkflowGraphTemplate

WorkflowGraphTemplate 定义“节点怎么连”。

当前最小字段包括：

- nodes：节点实例列表
- edges：节点连线
- template_inputs：模板对外暴露的逻辑输入
- template_outputs：模板对外暴露的逻辑输出
- groups：节点组 editor artifact
- notes：说明节点 editor artifact；缺少字段时按空列表加载
- nodes[].ui_state：可执行节点的编辑器状态，例如位置和折叠状态

模板保存的是图结构和编辑状态，不保存现场端点。

说明节点虽然在画布中采用节点卡片交互，但不是 `WorkflowGraphNode`，不引用 NodeDefinition，也不进入执行节点集合。`WorkflowGraphTemplate.notes` 保存说明节点；节点组使用独立的 `member_note_ids` 引用说明节点，不能把说明节点塞进 `member_node_ids` 或依赖数组位置建立关系。两个字段均有空集合默认值，旧 v1 Template 可以直接加载。详细契约、限制和验收记录见 [Workflow 说明节点](note-nodes.md)。

### 4. FlowApplication

FlowApplication 定义“这份模板在现场怎么接入和输出”。

当前最小字段包括：

- template_ref：引用哪一份模板 JSON 或模板注册记录
- runtime_mode：当前固定为 python-json-workflow
- bindings：把模板逻辑输入输出绑定到现场端点

FlowApplication 不是新的打包形式，也不是 exe。它只是另一份 JSON，用来把模板与现场端点装配起来。

当前 backend-service 的 FastAPI 触发面默认是通用 runtime invoke：

- `POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/invoke`
- `POST /api/v1/workflows/app-runtimes/{workflow_runtime_id}/invoke/upload`

FlowApplication 中 `bindings.config.route` 在现阶段主要用于描述绑定目标和后续适配方向，不等价于“保存 application 后自动生成同名专用 HTTP 路由”。

### Workflow 便携文档

Workflow 编辑器使用一份 JSON 同时导入、导出 `FlowApplication` 和它实际引用的 `WorkflowGraphTemplate`：

```json
{
  "format_id": "amvision.workflow-app-document.v1",
  "application": {},
  "template": {}
}
```

这是编辑文档文件格式，不是 Workflow App 发布版本。它只携带工作流定义、编辑器状态和现有资源引用，不携带 Project 对象、Runtime、Trigger、WorkflowRun、发布记录、服务端文档摘要或模型/图片/文件二进制内容。Application/Template id 及两者配对关系仍保留；便携文件的 template_ref 使用现有 embedded 类型引用文件内 Template，导入后改用当前保存目标。仅排除文档层的 Project 上下文和 application.metadata.project_id，不能删除节点参数中的同名资源引用。

便携文档允许空画布和运行参数尚未补齐的编辑内容，其结构解析不等于后端可执行性校验。保存、预览和发布继续使用当前接口与校验，不修改现有 Application/Template 的服务端保存要求。

导入只替换当前浏览器编辑内容，保留当前 Project、Application/Template id 和保存目标；不自动保存、发布或改变 Runtime/Trigger。历史版本内容载入复用同一 Application/Template 载入路径，不新增恢复协议。完整字段、交互、实施顺序和验收基线见 [Workflow 文档导入、导出与统一载入器](../../design/frontend/workflow-document-import-export.md)。该格式、空白画布右键导入/导出和历史载入入口已实现，并经过自动测试与独立 Workflow 页面验收。

### 编辑版本与生产发布版本

`WorkflowGraphTemplate.template_version` 是模板文档的保存和引用版本，FlowApplication 是可继续编辑的应用文档。两者都不能单独代表完整、不可变的生产发布版本。

`WorkflowAppVersion` 在发布时同时固定 Application、实际解析出的 Template、公开输入输出契约和节点/节点包依赖。WorkflowAppRuntime 通过 revision 选择这个不可变整体，ExecutionPolicy 按 revision 单独固定。完整规则见 [docs/architecture/workflows/app-versioning.md](app-versioning.md)。

## service 节点语义分组

当前直接对接后端服务的 workflow 节点按语义分成两组：

- 任务节点：按现有公开服务接口直接提交训练、转换、评估、导出、异步推理等后台任务。节点参数和 API 请求体保持同一组业务字段，真正的重任务执行仍交给独立 worker、queue backend 和后台任务管理器。
- deployment 资源与控制节点：`custom.amvar.system.model-deployment.create` 负责创建 DeploymentInstance 资源；start、warmup、status、health、stop、reset 负责控制或观察已有 deployment 运行态。当前 execute API 会在 backend-service 当前运行时中执行这组节点，节点调用的仍是服务进程已有的 deployment supervisor，而不是 workflow-local supervisor。

这组边界的目标是把 workflow 节点保持为“参数化的服务调用编排”，而不是让 workflow 执行器演变成另一套独立部署 runtime。

## 模板与应用的关系

推荐固定为下面的边界：

1. 模板负责：图结构、节点参数、逻辑输入输出、编辑器布局。
2. 应用负责：选择模板版本、绑定 API、ZeroMQ、PLC、上传等端点、声明运行模式。
3. 执行器负责：在 Python 环境中加载模板 JSON 和应用 JSON，完成校验、实例化和执行。

这意味着同一份模板可以派生出多份流程应用：

- 一份绑定 HTTP API 输入和 HTTP 响应输出
- 一份绑定 ZeroMQ 输入和 PLC 写入输出
- 一份绑定本地文件输入和上传输出

模板不需要复制，只有应用绑定不同。

## 节点目录与 custom_nodes 的关系

- backend/nodes/core_catalog.py 提供内建 core nodes 与 core payload 规则
- LocalNodePackLoader 扫描 custom_nodes 根目录，读取每个 node pack 的 manifest.json 与 workflow/catalog.json
- node pack 内部可以把 catalog 源拆到 workflow/catalog_sources/ 下的多个碎片文件，再通过生成步骤汇总成 workflow/catalog.json
- NodeCatalogRegistry 把 core nodes 与 custom nodes 合并成统一目录
- WorkflowGraphTemplate 和 FlowApplication 的校验始终针对统一节点目录，而不是只看某一个 node pack

### barcode.nodes 当前维护方式

barcode.nodes 现在采用和 opencv.nodes 一致的分类目录维护方式：

- categories/<category>/backend/nodes/*.py 放对应分类的节点执行实现、NODE_TYPE_ID 和 handle_node
- categories/<category>/workflow/nodes/*.json 单独维护对应分类的 NodeDefinition
- workflow/catalog_sources/payload_contracts.json 维护额外 payload 规则
- workflow/catalog_sources/metadata.json 维护节点包元数据
- 根 workflow/catalog.json 汇总全部分类，供 manifest.json 的 customNodeCatalogPath 引用

其中 custom_nodes/barcode_nodes/workflow/catalog_builder.py 提供两层调用：

- build_custom_node_catalog_payload：把 workflow/catalog_sources 下的定义组装成可序列化 JSON 结构
- write_custom_node_catalog：把组装结果写回 workflow/catalog.json

custom_nodes/barcode_nodes/workflow/generate_catalog.py 是面向日常维护的命令入口。开发阶段不依赖自动任务；当节点定义变化或新增节点后，由开发人员手动执行生成步骤回写 catalog.json。

### barcode.nodes 手动生成流程

对于 barcode.nodes，catalog.json 的维护流程分成两类：

1. decode 节点规格发生变化

这类变化通常来自 custom_nodes/barcode_nodes/specs.py，例如新增条码制式、修改 display_name、description、capability_tags 或公共参数 schema。此时需要先更新批量生成的 backend 节点模块和对应 node JSON，再回写 catalog.json。

```powershell
conda activate amvision
python -m custom_nodes.barcode_nodes.backend.generate_decode_node_modules
python -m custom_nodes.barcode_nodes.workflow.generate_catalog
```

2. 非 decode 节点发生变化

这类节点包括 filter-results、match-exists、results-summary、draw-results 和 display-response 等手写节点。修改方式是分别维护：

- categories/<category>/backend/nodes/<node>.py
- categories/<category>/workflow/nodes/<node>.json

完成修改后只需要回写 catalog.json：

```powershell
conda activate amvision
python -m custom_nodes.barcode_nodes.workflow.generate_catalog
```

### 维护约定

- workflow/catalog.json 视为发布产物，不直接手工编辑
- categories/*/workflow/nodes/*.json 才是 barcode.nodes 的 NodeDefinition 源文件
- categories/*/backend/nodes/*.py 和 categories/*/workflow/nodes/*.json 需要保持一一对应
- 新增节点时，应先补执行实现和对应 node JSON，再手动执行 generate_catalog.py 回写 catalog.json
- 如变更来自 specs.py，还应先执行 generate_decode_node_modules.py，避免 backend/nodes 与 node JSON 漂移

## 图模型规则

- 图模板按 DAG 校验，不允许环路
- 节点边连接时，源输出端口和目标输入端口必须引用同一个 payload_type_id
- 单输入端口默认只允许一个上游输入；只有 multiple=true 的端口才允许多个输入
- 模板输入本质上也是外部来源注入，因此会与上游边共享同一套输入数量校验

这里的 DAG 是节点执行图，不是 RAG，也不建议用 LangGraph 作为平台主干。

## OpenCV 自定义节点

OpenCV 节点不应直接写死在推理 runtime 里，而应通过 custom-node 接入统一节点目录。

当前 OpenCV custom node 已统一收口为一个 `opencv.nodes` pack，版本与系统版本保持一致，当前为 `0.1.3`。
代码按实现模块维护，公开 133 个 `custom.opencv.*` 节点。Catalog 固定使用
Image、Mask、Segmentation、Feature、Matching、Geometry、Calibration、
Measurement、Inspection、Output 十个一级分类，并在每个一级分类下使用简短的
二级分类。完整节点归属和数量见
[节点包边界和节点分类](node-taxonomy.md)。

其中 `opencv.nodes` 负责 `contour -> contours.v1`、`min-area-rect -> rotated-rects.v1`、`hough-lines / fit-line -> lines.v1`、`hough-circles / min-enclosing-circle -> circles.v1` 与 `contours-to-regions -> regions.v1` 这条结构化几何抽取主线；`opencv.nodes` 中的 `connected-components` 也直接输出 `regions.v1`，`gallery-preview` 输出 `response-body.v1`；`opencv.nodes` 当前则负责 `orb-keypoints -> local-features.v1`、`orb-match -> feature-matches.v1` 与 `homography-estimate -> planar-transform.v1` 这条更重的参考对位链；`opencv.nodes` 则继续通过 `planar-transform-bridge` 把 `planar-transform.v1` 显式桥接回 `image-ref.v1 / roi.v1`，便于继续接量测、模板定位和 ROI 规则链；而 `image-diff -> absdiff-threshold -> connected-components` 已经可以形成一条完整的传统差异检测上游链，继续接到 `core.output.http-response` 或既有工业规则链。当前这组 OpenCV 自定义 payload 规则 也已统一收进 `custom_nodes/opencv_nodes/shared/workflow/payload_contracts.json`，由多个 pack 共享生成并在运行时按相同定义去重合并。

`point-distance / point-to-line-distance / line-angle / circle-diameter / parallelism-metrics / concentricity-metrics / slot-width` 当前则直接输出可进规则链的 `value.v1 + summary(value.v1)`，适合继续接 `threshold-check / range-check / process-decision`。`draw-contours / draw-lines / draw-circles / draw-roi / draw-measurements / draw-regions` 则统一输出 `image-ref.v1`，用于把轮廓、直线、圆、ROI、分割覆盖层和量测依据直接画回原图做现场调试。

`draw-regions` 从节点定义 `0.1.5` 起提供可选整数参数 `label_offset_x` 和 `label_offset_y`，单位为原图像素，默认均为 `0`。文字基线为 `(round(x1) + label_offset_x, max(14, round(y1) - 6) + label_offset_y)`：X 正值向右、负值向左，Y 正值向下、负值向上。偏移只作用于文字，框、polygon、mask 和结构化结果保持原坐标；关闭 `draw_labels` 时不绘制文字，关闭 `draw_boxes` 不影响文字定位。画布外文字由 OpenCV 裁剪，不进行自动避让。参数范围采用 OpenCV 坐标的有符号 int32 范围，最终基线溢出该范围时跳过画布外文字。这是坐标格式约束，不改变仅支持 64-bit 进程的部署要求。旧流程缺省仍使用原有基线；使用新参数的 App 需按现有版本发布流程更新 Runtime。

这些节点统一通过 NodeDefinition 声明 runtime_requirements，例如：

- python_packages: [opencv-python, numpy]
- node_pack_id: opencv.nodes
- node_pack_version: 0.1.3
- capability_tags：继续按能力检索使用，不参与 Category 层级生成

`capability_tags` 中的 `execution.pure` 是图执行优化契约。节点只有在不写文件、不修改变量、不发外部请求、不控制运行时，也不依赖“是否执行”这一可观察行为时才能声明该标签。图执行器会保守地执行未声明该标签的节点；纯节点仅在其输出进入模板输出或被启用的可观察节点消费时执行。这样禁用 Preview 后可以连同只服务于该 Preview 的绘制链一起跳过，又不会误跳过 HTTP、协议、持久化和状态更新节点。

## 模型 Batch payload 设计

> 状态：以下 contract 已进入当前 Core Catalog；实现状态以[视觉并行与模型批量节点设计](vision-parallel-and-model-batch.md)和实际 Catalog 为准。

六类模型 Batch 节点共用外层结构，批量结果和单项结果各有对应类型。

| Batch payload | 单项 result payload | task_type |
| --- | --- | --- |
| `detections-batch.v1` | `detections.v1` | `detection` |
| `categories-batch.v1` | `categories.v1` | `classification` |
| `segments-batch.v1` | `segments.v1` | `segmentation` |
| `poses-batch.v1` | `poses.v1` | `pose` |
| `obbs-batch.v1` | `obbs.v1` | `obb` |
| `anomaly-results-batch.v1` | `anomaly-result.v1` | `anomaly` |

统一字段为 `format_id`、`task_type`、`result_payload_type_id`、`count`、有序 `items`、`batch_latency_ms` 和 `metadata`。每个 item 固定包含从 0 开始的 `item_index`、稳定 `item_id`、不含临时 locator 的 `source` 和符合对应单项 contract 的 `result`。

Batch payload 是 inline JSON，不得嵌套 memory image handle、BufferRef、FrameRef 或其他需要 lease 的临时图片引用。需要图片输出时，Workflow App 必须另外公开顶层 `image-ref.v1` 或 `image-refs.v1` binding。

每个 Batch payload 提供对应的 `Batch To Items` 转换节点，唯一输出是包含完整
`item_index/item_id/source/result` 的 `value.v1` List。需要纯结果时显式使用
`Map List(path=result)`，之后可通过 `Get List Item` 和
`Value To Detections/Categories/Segments/Poses/OBBs` 恢复单项强类型结果。

异常检测通过独立端口传递图像。`core.model.anomaly` 输出 `anomaly`、`heatmap_image` 和 `mask_image`，`core.model.anomaly-batch` 按输入顺序输出 `anomaly_batch`、`heatmap_images` 和 `mask_images`。热图和掩膜在单图时使用 `image-ref.v1`，批量时使用 `image-refs.v1`。使用 `core.logic.anomaly-results-batch-to-items` 拆分批量判定。结构化判定和图像的连线见[双轨复判示例](../../examples/workflows/anomaly-dual-track-inspection.md)。

ROI crop 的 `source` 额外携带 `source_image_identity`，用于跨 Parallel 和模型调用校验父图身份。分类结果绘制回父图时，`Classification Items To Regions` 必须按
`source.roi_id` 严格一一连接，并要求父图 `content_sha256` 一致；不能按数组位置、拖动后的画布位置、分支完成顺序或仅图片尺寸推断。

第一版 Batch 固定 fail-fast，不在同一个 payload 中混合未声明的 success/error union。完整节点、runtime 和验收规则见[视觉并行与模型批量节点设计](vision-parallel-and-model-batch.md)。

## App Entry 当前输入边界

App Entry 的 `request_*` 名称是 Application 的公开 binding id，不是 payload type。Catalog 已注册 `text.v1`、`file-ref.v1` 和 `file-refs.v1`；App Contract v1 可以同时发布图片引用、Base64 图片、结构化 JSON、文本、单文件和有序多文件输入。Runtime JSON 请求可以提交 inline payload 或已有 ObjectStore 引用，Runtime multipart 请求可以流式上传图片、单文件和多文件，并通过 `input_bindings_json` 同时提交 JSON、文本或 Base64 图片。

调用能力按 transport 固定，不要求每一种 transport 承担全部 payload：

| 调用面 | 允许输入 | 边界 |
| --- | --- | --- |
| HTTP Runtime JSON/multipart | `image-ref.v1`、`image-base64.v1`、`value.v1`、`text.v1`、`file-ref.v1`、`file-refs.v1` | 通用调用面；支持多 binding 组合和文件流式上传 |
| ZeroMQ Trigger | `image-ref.v1`、`value.v1`、`text.v1` | 图片使用唯一 binary frame，JSON/文本位于 envelope payload |
| local-shared-memory Trigger | `image-ref.v1`、`value.v1`、`text.v1` | 图片使用 LocalBuffer；纯 JSON/文本使用 event-only 请求，两者均为 v1 |

ZeroMQ 与 local-shared-memory 不映射 `image-base64.v1`、`file-ref.v1` 或 `file-refs.v1`。普通文件不复用图片 binary frame、LocalBuffer 或 mailbox；需要这些输入时使用 HTTP Runtime。完整实现状态、SDK 调用边界和验收规则见 [Workflow App 输入契约](app-inputs.md)。

## 最小 JSON 例子

### NodeDefinition

```json
{
  "format_id": "amvision.node-definition.v1",
  "node_type_id": "custom.opencv.draw-detections",
  "display_name": "Draw Detections",
  "category": "opencv.output.render",
  "description": "通过 OpenCV 把 detection 结果叠加到图片上。",
  "implementation_kind": "custom-node",
  "runtime_kind": "python-callable",
  "input_ports": [
    {
      "name": "image",
      "display_name": "Image",
      "payload_type_id": "image-ref.v1",
      "required": true,
      "multiple": false,
      "metadata": {}
    },
    {
      "name": "detections",
      "display_name": "Detections",
      "payload_type_id": "detections.v1",
      "required": true,
      "multiple": false,
      "metadata": {}
    }
  ],
  "output_ports": [
    {
      "name": "image",
      "display_name": "Image",
      "payload_type_id": "image-ref.v1",
      "required": true,
      "multiple": false,
      "metadata": {}
    }
  ],
  "parameter_schema": {
    "type": "object",
    "properties": {
      "line_thickness": {"type": "integer", "minimum": 1},
      "font_scale": {"type": "number", "minimum": 0},
      "draw_scores": {"type": "boolean"},
      "save_location": {"type": "string"}
    }
  },
  "capability_tags": ["opencv.draw", "vision.render"],
  "runtime_requirements": {
    "python_packages": ["opencv-python", "numpy"]
  },
  "node_pack_id": "opencv.nodes",
  "node_pack_version": "0.1.0",
  "metadata": {}
}
```

### NodePack manifest

```json
{
  "format_id": "amvision.node-pack-manifest.v1",
  "id": "opencv.nodes",
  "version": "0.1.0",
  "displayName": "OpenCV Basic Nodes",
  "category": "custom-node-pack",
  "capabilities": ["pipeline.node", "vision.filter", "vision.render", "vision.analysis", "vision.preview"],
  "enabledByDefault": true,
  "customNodeCatalogPath": "workflow/catalog.json"
}
```

对于需要拆分维护的 node pack，推荐把每个 NodeDefinition 单独维护在 workflow/catalog_sources/nodes/ 下，把额外 payload 规则 维护在 workflow/catalog_sources/payload_contracts.json，然后通过类似 custom_nodes/opencv_nodes/categories/basic/workflow/generate_catalog.py 的生成步骤汇总出最终的 workflow/catalog.json。

barcode.nodes 当前已经采用这套维护方式，并固定通过 custom_nodes/barcode_nodes/workflow/generate_catalog.py 手动回写 workflow/catalog.json。

### FlowApplication

```json
{
  "format_id": "amvision.flow-application.v1",
  "application_id": "inspection-api-app",
  "display_name": "Inspection API App",
  "template_ref": {
    "template_id": "inspection-demo",
    "template_version": "1.0.0",
    "source_kind": "json-file",
    "source_uri": "workflows/inspection-demo.template.json",
    "metadata": {}
  },
  "runtime_mode": "python-json-workflow",
  "description": "应用只负责端点绑定。",
  "bindings": [
    {
      "binding_id": "api-entry",
      "direction": "input",
      "template_port_id": "request_image_base64",
      "binding_kind": "api-request",
      "config": {"route": "/api/v1/inspect", "method": "POST"},
      "metadata": {}
    },
    {
      "binding_id": "api-return",
      "direction": "output",
      "template_port_id": "inspection_response",
      "binding_kind": "http-response",
      "config": {"status_code": 200},
      "metadata": {}
    }
  ],
  "metadata": {}
}
```

### Deployment lifecycle detection 示例

一组可直接保存的最小 JSON 示例已放在下面两个文件：

- [docs/examples/workflows/detection_deployment_lifecycle.template.json](../../examples/workflows/detection_deployment_lifecycle.template.json)
- [docs/examples/workflows/detection_deployment_lifecycle.application.json](../../examples/workflows/detection_deployment_lifecycle.application.json)

这组示例复用已有 deployment_instance_id，按 sync deployment 通道执行 start -> warmup -> detection -> health -> stop，并把 start、warmup、detections、health、stop 五个结果作为 template outputs 暴露给 FlowApplication。

在语义上，这组示例包含两类节点：

- deployment 控制节点：start、warmup、health、stop
- 模型使用节点：detect

当前示例不把 create 节点编排进同一条链路。DeploymentInstance 资源可先通过 deployment create API 或 create 节点单独准备，再由当前示例负责控制和使用。当前 deployment lifecycle 控制节点还没有显式控制输入端口，因此该示例通过 template.nodes 的声明顺序表达执行先后。当前最小执行器会按零入度节点的声明顺序稳定执行，所以这组 JSON 在现有实现下是可验证且可执行的；如果后续引入专门的 control-edge 或 trigger payload，这组示例应改成显式边连接。

通过 execute API 调用这份 FlowApplication 时，最小输入 payload 形状如下：

```json
{
  "input_bindings": {
    "request_image_base64": {
      "object_key": "projects/project-1/inputs/source.jpg"
    }
  }
}
```

这里的 `projects/project-1/inputs/source.jpg` 用来表达“传入一个 Project 管理的 storage object key”。请求期临时输入不应复用这个目录，而应进入 `runtime/inputs/{consumer}/{request_id}/...`。

上面两份文件保持 contract 示例角色，继续使用 docs/examples 下的演示路径。面向真实 workflow object key 路径、真实 save、app-runtime create 和 invoke 请求体，以及 Postman 手工测试的独立 JSON 示例，已另外放到下面这些文件：

- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-template.request.json](../../api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-template.request.json)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-application.request.json](../../api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/save-application.request.json)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.create.request.json](../../api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.create.request.json)
- [docs/api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.invoke.request.json](../../api/examples/workflows/00-short-dev-examples/detection_deployment_lifecycle_real_path/app-runtime.invoke.request.json)
- [docs/api/workflows.md](../../api/workflows.md)
- [docs/api/postman/workflow-runtime.postman_collection.json](../../api/postman/workflow-runtime.postman_collection.json)

## 当前落地范围

- `WorkflowPayloadContract`、`NodeDefinition`、`WorkflowGraphTemplate` 与 `FlowApplication` 已形成版本化 Python/JSON 契约。
- NodeCatalogRegistry 合并 Core Node 与 Custom Node Pack，并校验 manifest、端口、payload 和 handler。
- Template/Application 通过单一 bundle 保存；节点组作为 editor artifact 持久化，不进入执行节点集合。
- 说明节点已作为 editor artifact 实现并完成真实 App 验收；它只进入版本化 Template 文档，不进入 Node Catalog、执行节点集合或 Runtime 记录。
- Preview、Workflow App Version、Runtime revision、generation、Run 来源和 Trigger 已形成完整链路。
- Custom Node 与 Core Node 均视为本地受信代码并同进程执行；长期故障边界由 Workflow Runtime Worker 提供，不为每个节点创建子进程。
- Custom Node Pack、Catalog 与 manifest 由 `assemble-release` 纳入发行目录。
- 图执行结果通过同步响应、Run 详情和事件接口公开；是否保留详细 trace 由 execution policy 控制。

版本与运行来源规则见 [Workflow App 版本管理](app-versioning.md)。
