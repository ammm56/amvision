# Node Pack Manifest 和 Capability 说明

本文保留早期源码目录和内部 manifest 说明。当前 13 个包的[源码迁移进度](node-pack-progress.md)单独记录。新包按[作者 SDK](author-sdk-v1.md)和[单包 ZIP](../api/node-pack-installation.md)交付，默认受管安装库不接收下方的源码模板。

## 文档目的

本文档用于细化 node pack manifest 的结构、字段含义和 capability 模型，作为节点包注册、启用、兼容性检查和管理的基本规则。

## 适用范围

- node pack manifest 必填字段与推荐字段
- capability 分类与依赖声明
- 版本兼容性、超时和启停管理要求
- 与 backend-service、LocalNodePackLoader、WorkflowNodeRuntimeRegistryLoader 和统一节点目录的关系

## 总体原则

- 每个 node pack 必须有唯一 manifest，且 manifest 是节点包身份和能力的正式描述
- capability 用于声明“节点包能做什么”，不参与运行时权限限制
- backend-service 根据 manifest 决定能否注册、启用、升级或回滚 node pack
- 未在 manifest 中声明的能力、触发点和外部端点访问，不应被视为可用能力
- loader 扫描时忽略只剩 `__pycache__/*.pyc` 的旧目录；空目录或仍含源码、资源的无 manifest 目录继续报告错误，不能作为有效节点包加载。

## manifest 最小结构

```json
{
  "format_id": "amvision.node-pack-manifest.v1",
  "id": "example.simple-nodes",
  "version": "0.1.0",
  "displayName": "Example Simple Nodes",
  "description": "提供一组简单的示例节点。",
  "category": "custom-node-pack",
  "categoryRoot": "example",
  "implementationLayout": "flat",
  "capabilities": [
    "pipeline.node"
  ],
  "entrypoints": {
    "backend": "custom_nodes.example_simple_nodes.backend.entry:register"
  },
  "compatibility": {
    "api": ">=0.1 <1.0",
    "runtime": ">=3.12"
  },
  "timeout": {
    "defaultSeconds": 30
  },
  "enabledByDefault": true,
  "customNodeCatalogPath": "workflow/catalog.json"
}
```

上面的模板适合没有 pack 间依赖的简单节点包，后续新增简单节点时可以直接复制后改 `id`、`displayName`、`entrypoints` 和 `capabilities`。

可直接复制的示例文件：

- [docs/nodes/examples/example.simple-node-pack.manifest.json](examples/example.simple-node-pack.manifest.json)
- [custom_nodes/_scaffold/simple_node_pack/manifest.template.json](../../custom_nodes/_scaffold/simple_node_pack/manifest.template.json)
- [custom_nodes/hello_world_nodes/manifest.json](../../custom_nodes/hello_world_nodes/manifest.json)

## manifest 依赖模板

```json
{
  "format_id": "amvision.node-pack-manifest.v1",
  "id": "example.advanced-nodes",
  "version": "0.1.0",
  "displayName": "Example Advanced Nodes",
  "description": "复用其他 node pack 能力的复杂示例节点包。",
  "category": "custom-node-pack",
  "capabilities": [
    "pipeline.node",
    "result.postprocess"
  ],
  "dependencies": [
    {
      "nodePackId": "opencv.nodes",
      "versionRange": ">=0.1.0 <1.0"
    }
  ],
  "entrypoints": {
    "backend": "custom_nodes.example_advanced_nodes.backend.entry:register"
  },
  "compatibility": {
    "api": ">=0.1 <1.0",
    "runtime": ">=3.12"
  },
  "timeout": {
    "defaultSeconds": 30
  },
  "enabledByDefault": false,
  "customNodeCatalogPath": "workflow/catalog.json",
  "metadata": {
    "dependencyNotes": [
      "复用 opencv.nodes 中已经稳定的复杂图像处理能力"
    ]
  }
}
```

依赖模板适合复杂节点包、组合节点包或桥接节点包。当前实现里 `dependencies` 是正式 manifest 字段，`metadata` 里的说明只是补充信息，不参与 loader 校验。

基于现有复杂示例 pack 的案例文件：

- [docs/nodes/examples/barcode.nodes.manifest.dependency-example.json](examples/barcode.nodes.manifest.dependency-example.json)
- [custom_nodes/_scaffold/dependent_node_pack/manifest.template.json](../../custom_nodes/_scaffold/dependent_node_pack/manifest.template.json)
- [custom_nodes/barcode_nodes/manifest.json](../../custom_nodes/barcode_nodes/manifest.json)

这个案例文件使用现有 `barcode.nodes` 的真实 pack id、entrypoint 和 capability 形状，演示当复杂条码节点链需要复用 `opencv.nodes` 时，应如何把 pack 级依赖显式写进 manifest。它是文档案例，不直接替代当前仓库运行时使用的 `custom_nodes/barcode_nodes/manifest.json`。

当前仓库还提供了真正可复制的初始化模板目录 [custom_nodes/_scaffold](../../custom_nodes/_scaffold/README.md)，以及一个已经落地的复杂依赖 pack [custom_nodes/barcode_nodes/manifest.json](../../custom_nodes/barcode_nodes/manifest.json)。前者适合新 pack 起步，后者适合参考真实的 `dependencies` 写法和 entrypoint 组织方式。

customNodeCatalogPath 指向 node pack 对外暴露的最终目录文件。对于采用碎片化维护的节点包，推荐把源文件放在 workflow/catalog_sources/ 下，再由生成步骤手动汇总成这个 catalog.json。当前 barcode.nodes 已采用这种方式，开发阶段通过以下命令手动回写目录文件：

```powershell
conda activate amvision
python -m custom_nodes.barcode_nodes.workflow.generate_catalog
```

如果 barcode.nodes 的变更来自 specs.py 中的 decode 规格，还需要先生成 backend/nodes 下的 decode 模块和 workflow/catalog_sources/nodes 下的 decode JSON，再执行 catalog 生成：

```powershell
conda activate amvision
python -m custom_nodes.barcode_nodes.backend.generate_decode_node_modules
python -m custom_nodes.barcode_nodes.workflow.generate_catalog
```

## 必填字段

- id：node pack 稳定唯一标识
- version：node pack 版本
- category：节点包主类别
- capabilities：能力声明列表
- dependencies：对其他 node pack 的正式依赖声明；没有依赖时可省略
- entrypoints：后端注册入口或等价注册入口
- compatibility：平台 API、运行时和依赖兼容范围
- timeout：默认超时策略
- enabledByDefault：静态启用开关。当前阶段不再叠加独立启停状态；loader 读取 manifest 后如果该值为 false，就直接跳过 custom node catalog 加载和后续 handler 注册。

manifest 的 `version` 是整包版本，对应 NodeDefinition 的 `node_pack_version`。NodeDefinition 的 `version` 记录节点实现版本，可以独立演进。仓库的 13 个节点包及其节点实现统一使用 `0.1.10`，其中 `hikrobot.mvs.nodes` 默认禁用。

已发布的 Workflow App 保留冻结的节点依赖。引用需审核节点的旧发布，其执行身份与当前节点不一致时，须审核草稿并重新发布。

## 推荐字段

- displayName
- description
- categoryRoot：节点定义 `category` 的稳定根路径；提供后由 loader 强制校验
- implementationLayout：包内实现采用 `flat`、`categories`、`providers` 或 `recipes`
- configSchema
- inputSchema and outputSchema
- uiSchema
- triggerPoints
- hookPoints
- externalDependencies
- assetRequirements
- healthCheck

## category 建议枚举

- custom-node-pack
- result-processor
- protocol-adapter
- runtime-callback
- hardware-bridge
- module-connector
- ui-extension

## capability 模型

### capability 的职责

- 声明 node pack 可参与的后端服务或 worker 能力
- 提供前端展示、筛选和管理的基础标签
- 为启用检查、前端筛选和兼容性检查提供依据

### capability 建议前缀

- pipeline.node
- pipeline.hook
- inference.postprocess
- task.callback
- integration.trigger
- integration.report
- hardware.bridge
- module.connect
- ui.panel

### capability 粒度建议

- 能力要足够细，避免出现一个大而泛的“all”能力
- 同时避免过度碎片化到无法管理或无法理解
- capability 应对齐 backend-service 能管理的资源和事件范围

## 可信执行模型

- 安装或启用 node pack 表示使用者信任该节点代码
- core node、内置 node pack 和第三方 node pack 使用同一套进程内直接调用路径
- manifest 不声明 permission scope，也不声明 per-node process isolation
- WorkflowAppRuntime 长期 worker 和 deployment 常驻推理进程属于服务生命周期边界，继续保留
- 外部 HTTP、数据库、PLC、相机和模型调用的连接与读取超时由对应节点实现负责

## 兼容性声明

- 必须声明平台 API 兼容范围
- 必须声明 Python runtime 兼容范围
- 如依赖特定推理后端、厂商 SDK 或操作系统能力，也应显式声明
- 升级时若超出兼容范围，backend-service 应拒绝启用或要求人工确认

可选 `compatibility.pythonDistributions` 声明所有目标共用的 Python 发行包版本要求，例如 `["trimesh==5.1.1+amvision.2"]`。每项必须包含唯一包名和版本范围，拒绝 URL、extras、环境条件和重复包名。未声明时没有额外公共 Python 包检查。

可选 `compatibility.platformPythonDistributions` 声明不同平台的发行名或版本。例如三维包使用 `{"windows":["open3d==0.20.0+amvision.1"],"linux":["open3d-cpu==0.20.0+amvision.1"]}`。声明时键必须完整覆盖 `operatingSystems`，每个平台非空且与公共依赖合并后不得重复；不能靠环境条件静默跳过准入。运行加载器按当前平台检查，发行装配器按明确目标平台检查，不按构建宿主猜测目标。未声明该字段的既有 manifest 序列化不增加空字段，不改变其发布指纹。

加载器只查询发行包元数据，不导入重型算法库，也不下载依赖。缺包、版本不符或无效版本会进入既有兼容性诊断，记录 `distribution / required / actual`，并阻止注册可执行节点。该检查不是原生库加载测试、文件内容签名或完整离线发行验收；这些仍由安装与发布验证负责。

## 依赖声明

- `dependencies`：对其他 node pack 的正式依赖声明，字段为 `nodePackId` 和可选 `versionRange`
- `versionRange` 采用和 `compatibility` 一样的版本范围写法，例如 `>=0.1.0 <1.0` 或 `==0.1.0`
- 简单节点包没有 pack 间依赖时，不需要写 `dependencies`
- 复杂节点包复用其他 pack 的成熟能力时，应把依赖写进 `dependencies`，不要只留在顶层 import 或零散说明里
- 当前 loader 会在节点包进入启用集之前检查 `dependencies` 是否存在、是否启用、版本是否满足要求
- 系统级依赖、厂商 runtime、本地服务地址或额外资源文件，不属于 `dependencies`；这类前置条件应继续写在文档、metadata 或后续专用字段里

## timeout 和生命周期管理

- manifest 必须提供 `defaultSeconds`、`maxSeconds` 和 `killGraceSeconds`
- `defaultSeconds` 是该 pack 每次实际 handler 调用的默认执行预算，必须小于等于 `maxSeconds`
- 交互预览节点须声明 `metadata.interactive_preview=true`，并通过 `register_interactive_preview(node_type_id, selector)` 登记包内判断函数。仅在带预览通道且判断为真的正常预览调用中使用 `maxSeconds`，同时按 `defaultSeconds` 监督控制轮询。普通节点、输入检查和正式执行不延长时限。
- `killGraceSeconds` 是正式 Workflow Runtime 设置协作取消信号后，等待本次 Run 返回的宽限时间；到期后终止整个 worker generation
- 有效 deadline 取 Workflow 剩余预算与本次 handler 适用预算的较小值，不延长 Workflow 总预算。
- [独立 Preview Worker](../architecture/workflows/preview-execution.md) 执行预览，先协作取消，超过退出期限时终止对应 Worker，确认退出后再释放资源和容量。
- 正式 Runtime 使用 generation 级共享 Event 和现有 response queue 的 started/ended 控制消息，不创建每节点进程、线程、队列或数据 Mailbox
- timeout 后不自动重放原 Run；manager 持久化 `timed_out` 后按 Runtime 期望状态恢复新 generation
- HTTP、数据库、相机等节点参数中的 timeout 属于业务 I/O timeout，不能覆盖本执行器策略
- node pack 必须支持 enable、disable、upgrade、rollback 这些基本管理动作
- 旧源码目录仅用于开发对照。受管安装库单独保存包的原件、选择和审计。禁用安装不导入入口。发行宿主不预装本机安装历史，独立交付格式及迁移边界见[受管节点包后端](node-pack-backend.md)。
- 工作台按当前用户和项目加载已启用且配对的界面，可按需加载独立脚本或直接复用宿主页面与面板。无需重建工作台。接口和例子见[工作台扩展 SDK](node-pack-workbench.md)。
- 对关键 node pack 建议提供 healthCheck 入口

具体运行时状态机见 [节点系统](../architecture/workflows/node-system.md)。

## backend-service 的校验职责

- 校验 id 与 version 的唯一性
- 校验节点包版本和节点实现版本的格式，以及节点包版本与节点定义中声明的所属包版本是否一致
- 校验 category 和 capabilities 是否有效
- 校验 triggerPoints、hookPoints 与平台支持的事件范围是否兼容
- 校验 compatibility 与当前平台版本、runtime profile 是否匹配
- 校验外部依赖是否满足启用前置条件
- 校验 customNodeCatalogPath 中的节点定义与 node_pack_id / node_pack_version 是否一致
- 校验 backend entrypoint 是否能完成 python-callable / worker-task handler 注册

## 推荐后续文档

- [docs/nodes/runtime-hooks-callbacks.md](runtime-hooks-callbacks.md)
- [docs/architecture/workflows/node-system.md](../architecture/workflows/node-system.md)
- [docs/architecture/platform/backend-service.md](../architecture/platform/backend-service.md)
