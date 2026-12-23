# 工作台运行时扩展与作者 SDK v1

工作台从[本机安装库](../api/node-pack-installation.md)按需装载界面。首次采用这套机制需要部署带加载器的宿主。之后交付符合当前契约的节点包只需要导入一个 ZIP。新增包、单独更换界面、停用和回滚都不需要改宿主源码、维护编译清单、运行 npm 或重建工作台。新增宿主 API 仍随平台版本发布。

## 现场使用

1. 管理员在“节点 → 节点包”选择“安装节点包”。一个 ZIP 可以只含后端、只含界面或两者。检查发布者、包 ID、版本、选择的部分、依赖、影响范围和占用情况。可先预存候选，也可勾选“安装后启用”。只在本机导入已核实来源的代码。
2. 同一台机器的项目共用当前选择。一个包同时最多启用一个后端和一个界面版本。没有匹配后端时界面等待配对，不能执行脚本。普通节点缺少专用界面时仍可用通用参数控件。需要复核的操作缺少匹配复核视图时禁止执行。
3. 从包详情启用、停用、更新、回滚或卸载所选部分。后端切换前停止受影响实例并确认释放。只换界面时正常生产继续，仍需结束占用该界面的交互预览或维护操作。预检失效需重新检查。未适配的已发布工作流保留原文档和执行身份，禁止直接启动。
4. 变更先记录操作编号。提交中断后按编号查回执，不能根据超时推断失败并重发。卸载解除本机选择，保留发布者归属、原件记录、历史和审计。重新安装同版本须使用一致内容。未卸载的发布物可下载导入时的原 ZIP。
5. “节点包”只统计本机仍安装后端或界面的包。禁用或仅卸载一侧后仍可查看，全部卸载后不再出现在列表、搜索和问题诊断中。包详情按组件显示当前版本，在“安装包”按安装时间和发布编号区分同版本的不同构建、下载原 ZIP，在“技术信息”核对 SHA-256。
6. 常驻流程在[图编辑](../architecture/workflows/workflow-entries.md)中编排，在应用页按实例启停。

默认服务使用独立安装库。显式使用旧源码目录的回归环境不叠加 v2 安装库。开发目录不能直接压缩后交给工作台。已有包按各自的构建步骤生成 ZIP，旧工作流另行核对执行身份和发布版本。

### 依赖检查与处理

安装、启用、升级和回滚先执行预检。提示“启用前需处理”时，可先保存停用的包或预存新版。提示“已阻止”时，先核对报错包和版本。升级提供包时，报错包可能是使用它的其他包。节点包详情可沿依赖关系查看当前加载失败的原因。

- 缺少节点包时，导入符合范围的 ZIP 并启用后端。已有兼容版本但处于停用状态时，只需启用对应后端。存在版本冲突时，先检查同机其他使用方和工作流，再选择兼容版本或更新使用方。
- Python 分发与节点包分别检查。例如 `opencv.nodes` 是节点包，`opencv-python` 是提供 `cv2` 的 Python 分发。开发环境核对 `amvision`，发行环境核对随应用交付的解释器。宿主依赖由管理员在维护窗口统一处理，工作台不会自动安装或替换。
- 包版本匹配但缺少公开算法或数据类型时，核对提供包实际发布的接口。清单声明不完整或存在循环依赖时，需由包作者修订并重新发布。
- 完成处理后重新预检，核对影响范围后再提交。诊断字段与状态码见[安装 API](../api/node-pack-installation.md#依赖诊断)。

检查结果按包和版本归组，使用工作台状态标签区分“已阻止”和“启用前需处理”。同一组内相同的处理建议只显示一次。没有关联应用、草稿或运行实例时隐藏空统计。展开“技术信息”可查看代次、预检有效期、操作后选用版本和原件摘要。

预存新版保留当前选择。升级列表只显示高于当前选版的本机候选，仍可从 ZIP 升级。回滚从已安装的其他版本中选择。两种切换都会重新检查依赖。参见[无硬件验收记录](node-pack-acceptance.md#工作台无硬件验收)。

在仓库根目录执行以下命令可使用本机 Chrome 回归依赖诊断。工作台使用本次构建，验收服务使用独立的临时数据库、安装库和回环端口。脚本验证缺包预存、提供包停用、Python 依赖错误、跨包升级与回滚冲突、恢复后的选版，以及阻断时未提交变更。

```powershell
conda activate amvision
Push-Location frontend/web-ui
node node_modules/vite/bin/vite.js build --outDir ../../.tmp/pack-check/dist
Pop-Location
python -B -m tests.node_pack_workbench_smoke --dependencies --dist .tmp/pack-check/dist --screenshots .tmp/pack-check/screens
```

## 工作台实现与验证范围

[节点包管理页](../../frontend/web-ui/src/modules/custom-nodes/pages/NodePackLibrary.vue)负责选择发布物和管理版本。[运行时](../../frontend/web-ui/src/platform/extensions/runtime.ts)按授权目录解析扩展，[加载器](../../frontend/web-ui/src/platform/extensions/module-loader.ts)在使用时读取制品。[页面与面板清单](../../frontend/web-ui/src/platform/extensions/capabilities.ts)限定可复用的宿主功能。[工作流编辑器](../../frontend/web-ui/src/workflows/workflow-editor/components/WorkflowNodeExtension.vue)按节点或字段挂载匹配视图，保留通用控件和撤销入口。

[工作台和网络恢复记录](node-pack-stage-d.md#工作台和网络恢复)覆盖同一宿主构建上的示例包切换、跨标签页变更和 1000 轮部署选择面板断网恢复。该结果只覆盖软件场景。相机实采节拍、物理断网恢复和 GPU 资源占用待接入工位后验证。已有包的界面迁移进度单独列出。

| 节点包 | 界面交付范围 |
| --- | --- |
| [海康 MVS](../../custom_nodes/hikrobot_mvs_nodes/README.md) | 复用 [Vue 构建脚本](../../sdks/node/python/src/amvar_node_sdk/examples/vue_workbench/build.mjs)，由[打包脚本](../../custom_nodes/hikrobot_mvs_nodes/frontend/package_ui.py)生成联合 ZIP，按后端内容摘要配对检查器、预览复核和维护声明 |
| [三维计量](../../custom_nodes/metrology3d_nodes/README.md#安装与更新) | 使用[包内构建脚本](../../custom_nodes/metrology3d_nodes/frontend/build.mjs)和[打包脚本](../../custom_nodes/metrology3d_nodes/frontend/package_ui.py)交付联合 ZIP 或仅界面 ZIP，按节点和字段注册检查器及参数编辑器 |
| [二维连接器](../../custom_nodes/connector_nodes/README.md#作者构建与验证) | [独立入口](../../custom_nodes/connector_nodes/frontend/index.ts)为 PIN 布局和测量项注册字段编辑器，支持定位模板、参考图点选、检查项与配方提示。通过[打包脚本](../../custom_nodes/connector_nodes/frontend/package_ui.py)交付联合 ZIP 或纯界面 ZIP。依赖 OpenCV 提供包和工作台 API 1.1 |

### F 阶段交付边界

[E1 交付记录](node-pack-progress.md)中的三个联合包均在工作流编辑器内提供专用控件。三者都没有声明独立页面、`previewDisplay` 或 `resultView`。安装后应选择对应节点查看控件。独立页面、声明式面板和读数显示可用下节的量规示例分别核对。

[F 阶段发行记录](node-pack-release.md)覆盖 Windows x64 CPU。standalone 和 workstation 已核对三个联合包的授权目录、脚本和样式。无界面的 edge 只安装联合包中的后端。[跨目录接管测试](../../tests/node_pack_f_handoff.py)核对了连接器界面升级和回滚期间两个后端的摘要。上述发行检查未操作浏览器。D 阶段的工作台测试和 E1 的连接器模拟宿主测试不能代替发行目录上的浏览器验收。

在具备条件的带界面发行环境中，建议使用隔离项目复测以下步骤，并记录宿主版本、包版本、浏览器、操作编号和运行 ID。

1. 先启用 OpenCV 提供包，再安装连接器联合包。打开定位模板，点选参考图并提交参数，检查撤销与保存后回读。另开标签页只切换界面再回滚，核对已应用的草稿与后端摘要。
2. 使用三维计量的点云输入完成预览和拾取，切换项目后确认旧显示不可继续操作。用量规示例核对预览与运行结果显示。
3. 海康实采、连续调参、取消后设备释放和维护动作留到具备驱动与设备的工位，按[工位测试方案](node-pack-acceptance.md)验收。其他发行环境另行记录。在线市场不在本阶段范围内。

## 在无硬件环境试用

开发工具先执行 `conda activate amvision`。在作者开发机安装[离线 SDK](author-sdk-v1.md)或使用仓库中的 SDK 运行以下命令。

```powershell
python -m amvar_node_sdk.examples.workbench ./packages
```

| 单独导入的文件 | 验证内容 |
| --- | --- |
| `station-joint-1.0.0.zip` | 安装并启用量规后端、专用参数编辑器、读数显示和页面。选择项目后在侧栏打开“量规校验” |
| `station-ui-1.1.0.zip` | 在已保存的工作流中修改补偿量，从另一标签页单独切换界面并回滚。后端保持 1.0.0 |
| `station-backend-1.1.0.zip` | 单独切换后端。示例界面同时允许这两个后端的精确摘要 |
| `station-declarative-1.2.0.zip` | 仅用声明嵌入宿主的部署选择面板，无需加载界面脚本 |
| `station-backend-1.0.0.zip`、`station-ui-1.0.0.zip` | 卸载后分别安装两侧，也可先导入界面再补后端 |
| [Vue 示例](../../sdks/node/python/src/amvar_node_sdk/examples/vue_workbench/README.md)另行构建的 `station-vue-1.3.0.zip` | 与 1.0.0 后端配对，访问 `/extensions/example.station/vue-gauge`。组件与 Vue 运行时均在该包内 |

量规用 20 mm 固定标准值模拟。输入 1.25 mm 后应显示 21.25 mm。在工作流画布选择 `custom.example.station`，点击“应用补偿”只修改草稿，保存仍用工作台按钮。独立页面的输入只用于试算。“选择检测部署”打开当前项目的面板。“打开编辑器”按已保存的工作流应用 ID 定位目标。[自动化验收步骤](node-pack-acceptance.md#工作台无硬件验收)使用临时数据库，不改开发机的节点安装库。

## 文件和注册

[打包函数](../../sdks/node/python/src/amvar_node_sdk/packaging.py)接受一个包的描述和文件字节。`build_backend` 生成后端，`build_ui` 生成界面，`build_distribution` 可组合两者。`backend_digest` 生成精确配对的内容摘要。完整例子见[构建器](../../sdks/node/python/src/amvar_node_sdk/examples/workbench.py)、[独立入口](../../sdks/node/python/src/amvar_node_sdk/examples/workbench_assets/station.mjs)和[TypeScript 声明](../../sdks/node/python/src/amvar_node_sdk/workbench.d.ts)。

- `ui/extension.json` 使用 `amvision.node-pack-ui.v1`，声明 `id`、`version`、`workbenchApi`、`backend`、`hostCapabilities`、`pages`、`contributions` 和资产。打包函数生成资源表。不在静态文件中写本机 API 地址或令牌。
- `backend.versionRange` 与摘要同时满足才配对。`match: "content"` 列出 `contentSha256`。普通节点可用 `match: "contract"` 配合 `contractSha256`。受保护的复核、调试控制、设备维护的包需要精确内容匹配。
- 一个包可带一个独立 ESM 入口和一份可选 CSS，分别至多 8 MiB。作者侧可用 Vue 3、TypeScript、Vite 编译组件并内联私有依赖。禁止外部模块、额外分块、远程资源和源映射。Vue 生产代码内置的 XML 命名空间与固定错误说明模板可以保留。
- `pages[]` 声明唯一的 `id`、`title`，可指定 `group`、`scopes` 和 `options`。`exportId`、`open`、`panel` 三选一。前者挂载脚本视图，后两者分别提供显式导航按钮或内嵌宿主面板。纯声明页面可省略全部 JS 和 CSS。页面地址为 `/extensions/:packId/:pageId`。
- `contributions[]` 只引用本包节点和参数。`parameterEditor` 指定 `nodeType`、`parameter` 和 `exportId`。`inspector`、`previewReview`、`previewDisplay`、`resultView` 分别对应整节点检查器、预览复核、预览显示和结果显示，按 `nodeType` 与 `exportId` 注册。显示视图仅接收来源匹配的只读快照，大图和点云原始数据仍由宿主管理。
- `appWidget` 对应[现场操作控件](../architecture/workflows/runtime-display.md#现场操作控件)，工作台 API 1.2 起可用。界面必须按后端内容摘要配对。交互时需声明 `widget.send`，只读控件无需此能力。
- 节点选择器按节点包和分类分组。分类路径三层及以上时首段用作命名空间。自定义节点可在节点定义的 `metadata` 中提供整数 `catalogOrder`，同分类取最小值，未声明时按分类名称排列在已排序的分类之后。同分类节点全部声明相同的非空 `catalogPreset` 文本（最多 128 字符）时显示预设下拉框。搜索覆盖所有符合当前连线要求的来源，按包显示命中数量和独立节点，切换来源保留关键词。两项均为可选展示信息，不改变执行。

最小视图入口如下。`views` 的键须与声明中的 `exportId` 一致。模块顶层不启动定时器、连接或设备动作。

```js
export const apiMajor = 1
export const views = {
  station(root, { signal, host, projectId }) {
    const button = document.createElement('button')
    button.textContent = '查看任务'
    const status = document.createElement('span')
    let taskId
    button.addEventListener('click', async () => {
      const result = await host.openPage('tasks.detail.open', { taskId, projectId })
      if (!signal.aborted) status.textContent = result.status
    }, { signal })
    root.append(button, status)
    return {
      update(snapshot) {
        taskId = snapshot.parameters?.task_id
        button.disabled = !taskId
      },
      dispose() { root.replaceChildren() },
    }
  },
}
```

此例用于含 `task_id` 参数的节点检查器，需声明 `tasks.detail.open`。独立页面快照提供项目信息、包和页面标识，业务对象由页面选择。Vue 组件以私有 `createApp` 挂载，在 `dispose` 调用 `unmount`。

## 页面和面板

工作台 API 1.1 增加了 `resources.read`，脚本仍导出 `apiMajor = 1`。首次使用该能力需部署支持 1.1 的工作台和后端。之后各包的独立更新不需要重新编译宿主。读取沿用当前项目和工作流页面访问范围，取消、切换项目、撤权或视图销毁后不接收迟到结果。

宿主根据 `hostCapabilities`、当前项目、账号页面和业务权限提供能力。独立页面沿用节点页面权限，声明的 `scopes` 只会进一步限制可见性。菜单、直达地址、资源读取和业务操作分别检查。项目由宿主固定，禁止任意 URL 和跨项目引用。

| 调用 | 选项与返回值 |
| --- | --- |
| `host.openPage('workflows.editor.open', options)` | `applicationId` 定位已保存应用 |
| `host.openPage('models.deployments.open', options)` | `deploymentId` 定位部署实例 |
| `host.openPage('tasks.detail.open', options)` | `taskId` 定位任务 |
| `host.mountPanel('deployments.select', slot, options)` | `taskType` 及可选 `deploymentId`，选择后返回 `deploymentId` 和 `taskType` |
| `host.mountPanel('resources.select', slot, options)` | `kind` 可为 `planar-calibration`、`localization-template`、`point-cloud`，可选正整数 `version`。选择后返回 `reference` |
| `host.listMeasurementResources(signal?)` | 声明 `resources.read` 后列出当前项目可用的计量资源版本，不含待重建的数据 |
| `host.readMeasurementResource(reference, signal?)` | 核对项目、资源、版本、类型与 SHA-256，返回指定版本的文档 |
| `host.readMeasurementResourceImage(reference, signal?)` | 仅限定位模板，返回原图 Blob。编辑器负责在替换和关闭时撤销对象 URL |
| `host.mountPanel('images.view', slot, options)` | 用 `resourceId`、`version` 指定当前项目可用的定位模板图像，在宿主图像查看器中打开 |
| `host.mountPanel('roi.edit', slot, options)` | 同上，返回基于原图像素的整数 `bboxXyxy`，越界和空矩形不可提交 |
| `host.mountPanel('tasks.progress', slot, options)` | `taskId` 指定任务，运行期间约每 2.5 秒更新，关闭即停止 |

导航结果的 `status` 为 `opened`、`cancelled`、`missing`、`forbidden`、`conflict`、`invalid` 或 `unsupported`。目标页面确认展示正确对象后才返回 `opened`。目标查询完成后，路由加载和页面确认合计最多等待 15 秒。超时返回 `conflict`，不自动重试。页面可通过 `host.setDirty(true)` 请求离开确认。

`slot` 是当前视图根元素内的独立容器。返回句柄提供 `update(options)`、`cancel()`、`dispose()` 和 `result`。选择成功的结果含 `status: "selected"`、`projectId` 及上表字段。关闭时返回 `status: "cancelled"`。选择本身不会修改工作流。关闭视图或移除容器时宿主回收面板、订阅和临时图像 URL。

## 扩展接口与宿主职责

[制品契约设计](node-pack-extension-contracts.md)列出的扩展点多于当前 [TypeScript 声明](../../sdks/node/python/src/amvar_node_sdk/workbench.d.ts)和[运行时注册表](../../frontend/web-ui/src/platform/extensions/registry.ts)接受的五种 `contributions`。独立页面和维护分别使用 `pages`、`maintenance`。目前不能单独注册 `graphIssue`、`recipeValidation`、`numericItems`、`resultReasons` 或 `tableColumns`。可在编辑器内展示配方提示，在结果视图内解释输出。影响保存或发布的规则仍需后端校验。后续新增注册类型时应同步更新安装校验、宿主加载、作者声明和兼容测试。

- **页面复用**限于上表三种导航和五种面板。打开工作流编辑器只定位已有应用。作者接口没有发布或启动生产工作流的方法。外部系统执行应用使用[工作流调用 SDK](../api/workflow-sdks.md)。
- **结果显示**按[执行记录](../../frontend/web-ui/src/workflows/workflow-editor/preview/extension-output.ts)核对包摘要、节点类型和输出端口。预览优先用 `previewDisplay`，未注册时尝试 `resultView`。运行结果使用 `resultView`。过期输出或执行摘要不匹配时不挂载专用视图。旧记录不会触发加载旧脚本。

## 参数、预览和维护

扩展通过 `host.action(name, payload)` 请求下列三种[交互预览动作](../../frontend/web-ui/src/workflows/workflow-editor/preview/useExtensionPreview.ts)。保存、发布和生产运行仍由宿主处理。

- 参数视图通过 `ctx.snapshot` 和 `update` 接收只读快照，包含项目、应用、节点、参数、schema、直接上游、`expected`、`readonly` 及可用的预览状态。`host.commit(expected, { set, unset })` 整批核对参数归属、字段可写性、接线、取值和关联清理。删除、空值与数值零分开处理。更改可从工作台撤销，保存仍走原有流程。
- `applied` 和 `unchanged` 返回变更字段及修订。`conflict`、`invalid`、`readonly` 均不写入。用户显式应用前，控件可用 `host.writeDraft('schema.v1', data)` 暂存普通对象，`host.readDraft('schema.v1')` 读取，传 `null` 删除。恢复时应比对原参数，不能自动提交或补发指令。
- 临时输入仅保留在本标签页内存，限独立页面或有应用与节点身份的编辑器。按授权、项目、包、后端内容、当前文档和视图位置隔离。节点快照中的 `documentId` 仅在本次编辑中有效，导入或替换文档后即使应用和节点 ID 相同也不会带回旧输入。最多 32 条，每条 UTF-8 JSON 至多 16 KiB，有效期 30 分钟。正常离开、退出登录、切换项目或刷新浏览器后不依赖这份输入。已应用的工作流草稿由宿主保留。
- `preview.start` 接收 `{ expected, set?, unset? }`。先核对本次运行及上游的实际执行范围，再按[复核协议](node-pack-backend.md#预览复核)确认。临时覆盖不写回图。`accepted` 返回 `runId`。提交后未确认且没有匹配事件时返回 `unknown` 和 `requestId`，需查询状态，禁止自动重发。
- `preview.control` 接收 `{ runId, revision, parameters }`。修订号递增，字段必须属于节点 `metadata.preview_control_fields`，每次提交相对初始设置的完整覆盖。受理后以 `appliedRevision`、`parameterError` 和 `settings` 回读为准。`preview.cancel` 接收 `{ runId }`，请求取消不代表设备已释放。每次交互运行只允许发起视图控制自己的目标。
- 独立页面与结果视图没有调试控制权限。节点检查器或参数视图需要本包的匹配复核视图、后端 `requires_preview_review` 和已授权的预览能力。设备维护单独通过 `maintenance` 声明提供方、状态与确认动作，按[服务端接口](../api/node-pack-installation.md)复核当前使用者和动作。核心没有设备驱动与接线逻辑。

## 点云编辑器

带点云端口的节点编辑器可从 `EditorSnapshot.cloudDisplays` 读取当前成功预览的显示 ID、坐标系、范围等摘要。`cloudInputs` 给出点云输入端口，`cloudRunId` 标识本次预览。可用显示仅来自当前项目、节点或直接连接的点云来源。快照不包含原始点云和资产读取凭据。

通过可选的 `host.mountCloudPreview(slot, displayId, event)` 在当前视图内挂载宿主查看器。返回的面板通过 `update(options)` 更新 ROI、选中区域、拾取模式和可选对比显示 ID，通过 `dispose()` 释放。回调事件包括 `candidate`、`roi-change`、`arc-change` 和 `feature-selection`。参数写回仍使用 `commit`。项目或预览失效、视图关闭时原显示不可再用。没有此接口时表单应保留手工输入。支持该可选接口的工作台需要部署对应前端构建。

## 装载、撤销和故障

1. 当前目录来自本机授权 API。浏览器登录、切换项目和权限变化会重建作用域。其他标签页发出的通知只提示重新读取。正常轮询间隔前台约 10 秒，后台约 30 秒，约每两分钟完整核对。网络异常采用 2 至 30 秒退避，恢复联网或重新可见时主动核对。提交前额外复核，不能依靠轮询阻止旧页操作。
2. 读取目录和打开管理页不下载脚本。首次实际使用时并发读取入口和样式，校验 MIME、实际长度和 SHA-256，经短期 Blob URL 执行同一份字节。每个视图一个 ShadowRoot，模块按包共享。短时断线先销毁挂载，重新确认同一授权、代次、内容和声明后可复用已校验工厂。新版本、重新启用、切换账号、切换项目和显式重试会获得新身份。
3. 更新串行执行，繁忙时只保留最新显示快照。撤销时先中止 `ctx.signal`、封锁写操作、撤下 DOM 并关闭面板，再调用 `dispose`。扩展自行停止计时器、监听、渲染循环和第三方资源。授权或版本变化后迟到的回调不得更新当前视图。
4. 目录与资源读取各限 15 秒，模块求值 8 秒，工厂挂载 10 秒，单次更新 6 秒，清理等待 2.5 秒。最后一个等待资源的视图关闭后取消下载。已开始执行的动态导入无法强制中止，迟到模块不得挂载。加载异常显示原因和重新加载入口。脚本错误时保留通用控件，缺包时保留原始参数和连线。不可用视图不能代替必要的复核。包管理请求的浏览器等待上限为读取 20 秒、普通写入 120 秒、ZIP 或表单传输 300 秒。超时不会回滚服务端已受理的操作。
5. 部署使用 64 位同目录 Python 和工作台静态文件。脚本装载要求支持 Web Crypto、ESM、Shadow DOM 的现代浏览器，在本机回环地址或受信 HTTPS 上运行。配置 CSP 时须允许相应 Blob 模块。现场不依赖 CDN、Node、npm 或包源码。设备驱动和厂商运行库按工位安装。
6. 同页面脚本为可信代码，能访问当前页面环境。Shadow DOM 只隔离样式。静态资源检查不能证明任意代码安全，同线程定时器也无法终止同步死循环。此类故障需在其他正常工作台停用问题界面，再恢复受影响的浏览器。现场长测和真实设备验收仍按[工位测试方案](node-pack-acceptance.md)执行。
