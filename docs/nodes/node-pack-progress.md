# 自定义节点包与作者 SDK 实施进度

## 现行源码与离线验收

按 15 份源码清单共计 366 种节点。以下结果来自本机 amvision 环境，使用受管安装器和真实候选子进程。每包在启用、升级和回滚后各执行一次代表节点，随后禁用和卸载。另在同一测试库中同时启用所有包并核对目录，检查连接器对视觉包的依赖保护。测试版本仅用于回滚验证，不改变正式版本号。

| 包 | 节点数 | 代表调用与验证范围 |
|---|---:|---|
| amvar.system-nodes | 23 | 读取任务结果，任务查询使用替身。实际业务链见[联调记录](../architecture/workflows/workflow-entries-validation.md) |
| amvar.ui-nodes | 11 | 数值显示、状态、趋势和三种输入操作。见[现场操作验收](../architecture/workflows/workflow-entries-validation.md#第六阶段现场操作) |
| barcode.nodes | 49 | 本地无条码图，二维码解码返回零个结果 |
| camera.nodes | 9 | USB 枚举，模拟视频设备 |
| connector.nodes | 2 | 本地合成图定位，核对命名点位 |
| database.nodes | 1 | SQLite 写入后读回 |
| hello.world-nodes | 1 | 传入名称，核对返回值 |
| hikrobot.mvs.nodes | 18 | 模拟厂商接口枚举相机 |
| http.nodes | 1 | 构造 POST 请求，模拟 HTTP 回应 |
| locateanything.nodes | 4 | 文本解析为两个提示词，不加载模型 |
| metrology3d.nodes | 37 | 读取本地 PLY，核对点数 |
| opencv.nodes | 195 | 本地 PNG 二值化，逐像素比较 |
| plc.nodes | 7 | 模拟 Modbus 寄存器，核对地址和值 |
| sam3.segment-nodes | 5 | 模拟模型会话，核对返回句柄 |
| yoloe.open-vocab-nodes | 3 | 本地图像和预测替身，核对尺寸及空检测结果 |

二维计量迁移后，使用 12 张本地渲染棋盘图验证相机和平面标定。对齐角点与投影点形状后，逐视图误差按角点二维距离的均方根计算。各图点数相同时，逐视图均方误差的平均值应与全局均方误差一致。此修正影响 `diagnostics.per_view_errors`，不会改写已保存的标定资源。测试还核对独立验证点超差时拒绝生成标定。

全部 15 包的代表调用和共存检查通过。海康和三维计量包另验证了同版界面补装、启停与卸载，连接器包另验证了界面独立升级、回滚及后端不匹配拦截。目录覆盖所有类型，未逐个执行业务，也未外接设备。CPU 与 NVIDIA 另验证程序目录装配和官方包初始化，未复制 Python 环境或制作正式发行物。

```powershell
conda activate amvision
python -m pip install --no-index --no-build-isolation --no-deps -r requirements_nodes.txt
python -m pytest -q tests/test_metrology_calibration_resources.py tests/test_metrology_intensity_and_correlation.py tests/test_metrology_localization.py tests/test_metrology_sampling.py
python -m pytest -q tests/test_node_pack_repository.py tests/test_sdk_pack_integrity.py tests/node_pack_e_lifecycle.py
```

入口见[节点 SDK](../../sdks/node/README.md)。以下 E1、E2、F 等阶段的数量和发行记录对应当时的版本。

## 历史记录

**F 阶段已收尾，在线节点市场及客户端暂缓。** 当前可用本地 ZIP 独立交付符合宿主契约的节点包。13 个包、326 种节点已迁移，三种 Windows x64 CPU 发行形态各完成 13 个包的生命周期验证。其他发行环境、真实设备和工位长测待条件具备后另验。

节点包可以依赖其他节点包公开的算法和数据类型。日常安装、更新、停用和卸载无需改宿主源码或重建工作台。新增宿主接口、变更受控原生依赖或接入新版本厂商绑定可能仍需更新宿主。参见[依赖复核、使用限制和后续建议](#遗留问题与实施顺序)。

本页按[原计划 A 至 G](node-pack-marketplace.md)对照仓库代码、样例和测试记录。E1 统计源码工作区和隔离安装库。E2 中本机项目、启用目录和运行实例的数量为迁移时记录。此次文档复核未重新操作现场项目。

## 已经可以使用的能力

| 阶段 | 已有实现与证据 | 使用边界 |
| --- | --- | --- |
| A1 作者契约 | [Python SDK 1.2.0](author-sdk-v1.md)、[构建入口](../../sdks/node/python/src/amvar_node_sdk/build.py)、[宿主适配](../../backend/service/application/workflows/node_sdk_adapter.py)支持节点、图像及集合、运行资源、设备、模型会话、交互预览和跨包公开能力 | Python 3.12 及以上、64 位，使用宿主依赖。依赖冲突拒绝启用。跨包复用按声明的版本、算法和数据类型解析 |
| A2 本机交付 | [安装器](../../backend/nodes/node_pack_installation.py)与[管理 API](../api/node-pack-installation.md)支持单包 ZIP 导入、原件导出、预检、启停、升级、回滚和卸载 | 一个 ZIP 可含后端、界面或两者。整机各项目共用选定版本，每侧最多启用一个版本，界面须匹配后端。可信自研包由有管理权限的用户直接启用 |
| B1–B2 执行与切换 | [执行身份](../../backend/service/application/workflows/node_pack_execution.py)覆盖传递依赖。[后端管理](node-pack-backend.md)核对占用、停止确认、变更回执和跨进程同步 | 可提前入库。管理员在关联实例停止并确认释放后统一切换。保留原发布记录，身份不符的发布禁止启动。未受影响的项目无需随之停机 |
| 常驻工作流 | [应用实例与图入口](../architecture/workflows/workflow-entries.md) | 复用运行实例、触发入口、设备占用和退出确认 |
| C 工作台 | [Vue 3 加载器与工作台 SDK](node-pack-workbench.md)支持打开已有页面、嵌入已发布面板、注册独立页面、节点和字段编辑器、预览复核、跨标签页失效与清理 | 宿主一次交付加载器。包作者预编译界面，现场不需要 npm、CDN 或重建工作台。新增宿主能力随平台发布。可信脚本在工作台同页运行 |
| D 软件验证 | [无硬件验收](node-pack-stage-d.md)覆盖多包、多项目、故障恢复、结果对照和工作台，取图专项以 [D11](node-pack-frame-delivery.md) 为最后记录 | 固定输入与模型的对照只说明被测样例一致性。误漏检、真实设备节拍和持续运行指标按工位另验 |

默认运行时只从独立安装库读取已启用版本。显式配置 `custom_nodes.root_dir` 的开发工具使用对应源码目录，不叠加安装库。将源码放进仓库不会完成现场安装。节点作者使用的 Python SDK、界面扩展接口和外部系统调用的[工作流 SDK](../api/workflow-sdks.md)各自定版。

## 仓库逐包复核

按 [custom_nodes](../../custom_nodes/) 下具有 SDK 声明的 manifest 及其 `customNodeCatalogPath` 统计。13 个包均声明 `>=1.2,<2`，共 326 个不重复节点类型。三维计量为 0.1.14，YOLOE 为 0.1.11，其余为 0.1.10。本轮核对了 602 个清单文件条目（589 个 Python 文件和 13 份节点目录），源码与 E1 归档的后端清单一致，各文件摘要及 14 个 ZIP 的 SHA-256 均匹配。迁移前后依赖核对见[作者 SDK 与执行设计](node-pack-sdk-design.md)。

| 包 ID | 节点类型 | 示例引用的不同类型 | 引用该包的图数 | 示例节点实例数 |
| --- | ---: | ---: | ---: | ---: |
| `barcode.nodes` | 49 | 4 | 3 | 9 |
| `camera.nodes` | 9 | 9 | 5 | 14 |
| `connector.nodes` | 2 | 0 | 0 | 0 |
| `database.nodes` | 1 | 1 | 1 | 1 |
| `hello.world-nodes` | 1 | 0 | 0 | 0 |
| `hikrobot.mvs.nodes` | 15 | 6 | 5 | 20 |
| `http.nodes` | 1 | 1 | 9 | 9 |
| `locateanything.nodes` | 4 | 4 | 3 | 8 |
| `metrology3d.nodes` | 37 | 23 | 9 | 177 |
| `opencv.nodes` | 195 | 45 | 30 | 100 |
| `plc.nodes` | 4 | 3 | 7 | 15 |
| `sam3.segment-nodes` | 5 | 4 | 10 | 21 |
| `yoloe.open-vocab-nodes` | 3 | 2 | 2 | 2 |

- **后端交付。** 以 SDK 的 `build_directory` 逐包构建后端 ZIP，校验归档，分别通过安装器的 `preview` 和 `commit` 导入临时空库。结果为 13 个入库、0 个启用。该检查不加载厂商驱动，不含界面构建、全部节点执行或真实依赖环境验收。
- **工作流文档。** [示例目录](../examples/workflows/)顶层的 166 个 JSON 包含 78 个独立图模板、77 份应用引用和 11 份内嵌完整文档。以仓库根目录或引用文件同目录定位模板，应用引用与模板 ID、版本一致。每份独立图和内嵌图各计一次，同一图可引用多个包。共引用 102 种自定义节点，另 224 种未在该目录中出现。连接器和 Hello 在生命周期测试中有覆盖。示例引用、自动化测试覆盖和实际执行是三个不同的统计范围。
- **候选校验。** 从各包目录提取 `node_type_id → parameter_schema`，对 89 份图逐份调用 [prepare_workflow_candidate](../../backend/maintenance/workflow_sdk_migration.py)。376 个自定义节点实例涉及 11 个包，全部通过，无需移除字段。函数在副本上处理不符合 schema 的顶层可选空值，缺少节点声明、必填项错误或非法非空值会中止。此步骤不检查连线、部署绑定、运行行为或发布身份，也不会发布或覆盖项目。

### 本次复核与复现

F 收尾后的首次复核运行下列六份测试，278 项通过。覆盖仓库示例、作者 SDK、清单、包来源、依赖图和架构识别。后续依赖复核另运行 9 项针对性测试，部分用例重叠，不合计。E1、E2、F 下方的实际执行、项目迁移与发行目录数据沿用对应阶段记录。复核没有重新切版或调用现场工作流。

```powershell
conda activate amvision
python -B -m pytest -q tests/test_e2_workflow_examples.py tests/test_sdk_pack_integrity.py tests/test_author_node_sdk.py tests/test_node_pack_manifest_contract.py tests/test_node_pack_dependency_graph.py tests/test_node_pack_release_dependencies.py
```

## E1 节点包验证结果

[离线生命周期测试](../../tests/node_pack_e_lifecycle.py)使用真实 SDK 构建、预检、提交、候选子进程、安装库和工作流注册器。13 个包逐包验证通过，单独的共存测试也通过。安装前后均不读取现场项目。测试使用临时生成的下一补丁版本，只改包和节点目录的版本身份，保持算法不变。测试升级版不交付。

- **逐包验证。** 每包从停用安装开始，依次启用、升级、回滚、禁用、卸载。原版、升级版、回滚版各执行一次[代表节点](../../tests/node_pack_e_invocations.py)，核对输出、版本、目录、摘要、运行资源释放和撤销后重新载入的结果。共覆盖 13 个代表节点的 39 次执行。326 是节点定义总数。
- **共同安装。** 13 包共用一个安装库时全部启用，326 个节点定义齐全。缺少 OpenCV 时连接器无法启用。连接器已启用时，单独禁用 OpenCV 的预检会报告阻止原因。
- **依赖图。** [多层依赖测试](../../tests/test_node_pack_dependency_graph.py)改用实际 SDK 清单、入口与公开数据类型。20 个包、36 条边的拓扑解析每条边匹配一次，完整准入另行检查 SDK 契约。循环、版本不符、停用和缺包后的隔离与恢复均有断言。
- **注册耗时。** 首轮多包混合安装曾出现注册超时。一次跟踪中三维计量 SDK 目录验证耗时约 24 秒，甚至在只注册无关包时重复发生。整机安装计划继续检查全部包的冲突，注册子进程只加载受影响包和传递依赖。相同 JSON Schema 的成功校验结果按完整内容限量复用，跨包授权、文件摘要和依赖仍逐次验证。未延长超时或加入重试。
- **连接器交付。** [两个参数编辑器](../../custom_nodes/connector_nodes/README.md#作者构建与验证)已独立构建。通过联合 ZIP、纯界面 ZIP、界面升级和回滚、后端失配隐藏与配对恢复测试。本机 Chrome 使用实际编译产物和模拟宿主验证参考图放大、点选、画线、参数回读、只读切换和销毁。配方提示与检查项在编辑器内部呈现。E2 的连接器对照使用合成工件，生产样本另验。
- **已有界面补装。** 海康和三维计量已验证先装后端、从同版联合包补装界面、单独停用与恢复界面、联合卸载。海康联合包改用独立的 `-bundle` 发布编号，避免与同版本后端单包的原件冲突。
- **YOLOE。** 0.1.11 的三个检测节点按 `value.v1` 输出 `summary.value`，同时保留已有流程读取的顶层摘要字段。模型输出由固定样本模拟，不评价真实模型精度。

| 节点包 | 代表节点的验证内容 |
| --- | --- |
| 条码、OpenCV、二维连接器 | 合成图像的 QR 空结果、阈值矩阵逐像素对照、PIN 观测及身份 |
| USB/UVC、海康 MVS | 模拟设备枚举，核对索引、设备数量及序列号 |
| 数据库、HTTP、PLC | 临时 SQLite 写入与独立回读、模拟 HTTP 请求和响应、模拟 Modbus 寄存器及地址 |
| 三维计量 | 临时 PLY 文件经工作流存储读取，核对点数 |
| LocateAnything、SAM3、YOLOE | 提示文本拆分、模拟模型会话引用、模拟检测结果与摘要 |
| Hello World | 参数输入及返回文本 |

本次开发机交付目录为 `dist/node-packs/e1/`。包含 13 个独立 ZIP 和可选的连接器纯界面 ZIP，摘要见同目录 `SHA256SUMS.txt`。连接器、海康、三维计量默认包均含界面。连接器先启用 OpenCV 提供包，再安装联合包。仅更新界面时单独使用 `-ui.zip`。使用连接器资源读取功能需部署支持工作台 API 1.1 的平台版本。包内不包含驱动、模型、项目或工作流。

在仓库根目录使用已安装工作台构建依赖的开发机运行。发行现场无需 Node。测试目录仅用于本轮隔离数据。

```powershell
conda activate amvision
python -B -m pytest -q tests/test_sdk_pack_integrity.py tests/test_workflow_sdk_migration.py tests/test_author_node_sdk.py tests/test_node_pack_manifest_contract.py tests/test_node_pack_dependency_graph.py
python -B -m pytest -v --basetemp=.tmp/e-pack-check tests/node_pack_e_lifecycle.py
```

## 项目迁移与后续步骤

### E2 工作流与项目切版

[迁移步骤与复测](workflow-sdk-migration.md)包括维护命令、状态解释、保存和切换流程。迁移不在执行器中添加旧格式分支。

- 本机 3 个项目共 31 份模板、32 份草稿、原有 123 个发布版本和 27 个实例。按当前安装库检查依赖、参数、连线、资源、发布摘要和执行身份。清理 7 份模板中的 86 个无效可选空值。新增 9 个发布，包括 2 个更新 `regions.v1` 分数类型的标注应用和 1 个未绑定实例的应用。旧发布原件保留。
- 切换 6 个原运行实例并恢复，另 2 个实例选新版后保持停止。最终 11 个运行、16 个停止，18 个触发入口状态与切换前一致。31 个有发布记录的应用最新版本和全部实例选用的版本均通过检查。运行中实例的加载指纹与活动修订一致。
- 132 个发布中 42 个通过当前检查。65 个历史版本若要恢复使用需重新发布，另 25 个涉及输出契约变化。直接保留旧发布便于审计，禁止将其当作可直接启动的当前版本。一次管理请求等待超时后，回读确认原启动已完成。运维应先核对实际活动修订和加载指纹，再决定下一步，禁止自动重放。
- [示例校验](../../tests/test_e2_workflow_examples.py)覆盖 166 个工作流 JSON、25 对 API 示例、31 对 Postman 请求。修复两份 Postman 请求中 8 个缺失的检测任务类型。
- [迁移前后对照](../../tests/e2_workflow_comparison.py)覆盖 OpenCV 保存和两种连接器的正常件、缺针件。[发布测试](../../tests/test_workflow_sdk_review.py)检查依赖更新、禁止夹带草稿、过期指纹、重复确认和新版执行。

### F 发行验证

见[交付准备、复测步骤和结果](node-pack-release.md)。standalone、workstation 和无界面 edge 分别使用独立装配的 Windows x64 CPU 发行目录和随包 Python 3.12.13。三者均通过布局校验和 Hello 工作流管理 API、发布、独立 Worker 执行、停止、禁用后拒绝启动、卸载检查。

- [三套发行验证](../../tests/node_pack_f_release.py)各通过 13 个包的完整生命周期，共 117 次代表节点执行和 240 份成功回执。程序文件前后摘要一致。[跨目录接管](../../tests/node_pack_f_handoff.py)另验证同一安装库在三个程序目录之间切换，纯界面包升级、回滚和卸载不改变后端摘要。
- [装配检查](../../tests/test_node_pack_release.py)覆盖独立安装库保护、缺失 SDK、工作台残留和无界面装配限制。[依赖测试](../../tests/test_node_pack_release_dependencies.py)覆盖 Windows 架构查询为空、分发归属和源码授权变化。
- [恢复测试](../../tests/test_node_pack_release_recovery.py)覆盖提交后进程中断、最终回执保留、日志损坏和非活动制品损坏。安装变化失败不重放调用。
- 测试使用独立数据区和本地制品。未在全新客户机、Ubuntu、NVIDIA、物理断电或真实硬件上验收。工位运行库、模型、驱动和持续运行按目标配置另验。

## 遗留问题与实施顺序

amvar 面向工业应用开发与运行。工程师在工作台组合节点，发布后由 Worker 按选定版本执行，账号、资源和设备占用由宿主管理。独立交付要求包能单独安装和管理，允许包之间有依赖。判断缺陷应以违反契约、错误执行、错误切换或影响无关应用等可复现行为为依据。

### 1. 包间依赖属于现有能力

- **图内编排。** 来自不同包的节点可以按端口契约连线。工作流负责选择和组合节点。仅在图上连接两个节点，不会要求两个包相互声明实现依赖。
- **包间复用。** [依赖清单](../../backend/contracts/nodes/node_pack_manifest.py)用包 ID、版本范围和所需的公开算法或类型声明依赖。[准入检查](../../backend/nodes/node_sdk_validation.py)核对提供者、类型和算法版本。[SDK 调用](../../backend/service/application/workflows/node_sdk_adapter.py)按直接声明授权，可调用未放入图中的提供包公开算法。传递依赖会进入[发布执行锁](../../backend/service/application/workflows/node_pack_execution.py)，不自动授予调用每一层算法的权限。当前 SDK 不开放任意包的私有 Python 实现。
- **安装与使用。** 缺少所需提供包时可以先导入停用版本，启用时必须满足依赖。更新、禁用或卸载提供包需检查反向依赖和实际占用。相关工作流保留原发布身份，不能在不匹配时自动换用其他实现。参见[组合安装](../../tests/node_pack_e_lifecycle.py)、[多层依赖](../../tests/test_node_pack_dependency_graph.py)及[公开算法测试](../../tests/test_author_node_sdk.py)。

[连接器 0.1.10](../../custom_nodes/connector_nodes/manifest.json)依赖 `opencv.nodes >=0.1.10 <0.2` 提供 `image-pose.v1` 和 `geometric-features.v1`，公共量测函数来自 SDK。Python 分发 `opencv-python` 提供 `cv2`，与节点包分别检查。原 README 把最低包版本写成 0.1.8，已按清单修正。

[目录生成脚本](../../custom_nodes/connector_nodes/workflow/catalog_builder.py)在开发时复用 OpenCV 类型定义，脚本未列入交付文件。复核时在隔离目录仅复制 SDK、清单和登记文件，关闭 site 加载，确认无法导入 `backend` 与 `custom_nodes`，再用[构建器](../../sdks/node/python/src/amvar_node_sdk/build.py)打包。生成的 16 个后端文件和清单与 E1 联合包中的对应内容逐字节一致。此项验证使用已有节点目录，重新生成目录仍需开发依赖。没有移除包间依赖的需求。

### 2. 按实际影响区分现有限制

| 范围 | 复核结论 | 需要行动的条件 |
| --- | --- | --- |
| 三维计量与发行 | [装配](../../backend/maintenance/release_assembly.py)和[布局验证](../../backend/maintenance/metrology_release.py)读取参考包清单，统一锁定受控 wheel。现场安装库与随发行交付的参考目录分离。停用或卸载已安装包不删除参考清单 | 原设计中完全不带参考包的构建仍有差距。需交付这种精简版本时再调整构建输入，保留原生库身份和计算自检 |
| 海康绑定 | [宿主](../../backend/nodes/trusted_bindings.py)限定可访问的包 ID、路径、加载顺序和 5 个文件摘要。[适配器](../../backend/service/application/workflows/node_sdk_adapter.py)按 `device.driver` 提供加载入口。相机会话、取图、配置和重连由包实现。宿主授权有明确用途 | 新绑定版本或其他厂商接入时再评估授权表维护方式。保留未授权和摘要不符时拒绝加载的[测试](../../tests/test_hikrobot_mvs_bindings.py)。绑定文件匹配不能证明真机可用 |
| 业务集成 | [计量资源收集](../../backend/service/application/workflows/documents/measurement_resources.py)与[文档导入](../../backend/service/application/workflows/cloud_package.py)处理特定节点的引用。[自动标注](../../backend/service/application/auto_annotation_workflows.py)按节点和端口识别受支持的定位及分割链路。引用类型 ID 本身不能证明引入了包内实现 | 增加新的资源类型或替代标注链路时验证识别范围。若误认其他包同名字段、漏掉引用或导致无关流程错误，再按具体用例修正 |

### 3. 依赖诊断与后续实施建议

1. **已补齐受管节点包依赖诊断。** [安装预检](../../backend/nodes/node_pack_installation.py)对预存版本模拟启用，实际切换同时检查反向依赖。[工作台](node-pack-workbench.md#依赖检查与处理)按[结构化原因](../api/node-pack-installation.md#依赖诊断)显示缺失的节点包、Python 分发、版本范围、提供包公开接口及处理方法。预存提示与切换阻断分开，运行中不自动安装依赖或重放操作。[无硬件测试](../../tests/test_node_pack_workbench_api.py)覆盖安装、启用、升级、回滚和故障隔离。未声明的动态依赖、原生库和设备故障仍需在注册或实际运行时排查。
2. **按作者需求补能力。** [作者 SDK](author-sdk-v1.md)已有打包工具、声明和样例。独立 schema、能力目录、通用模拟宿主与 `register_worker_task` 尚未作为通用接口交付。[工作台](node-pack-workbench.md)已有五种视图贡献和页面、面板复用，`graphIssue`、`recipeValidation`、`numericItems`、`resultReasons`、`tableColumns` 属于设计选项。出现明确场景后再扩展公开契约及测试。

### 4. 条件具备后另行验收

- 其他操作系统和加速器使用对应的同目录 Python、原生库与驱动。在干净客户机复测离线安装、程序区权限、浏览器渲染、独立 Worker 及回滚。宿主跨版本升级另需保留旧数据目录和发布锁，在新旧版本之间验证恢复。F 已做的是同一宿主版本不同目录的接管和节点包补丁升级。
- 物理断电、长时间连续运行、驱动和真实设备、模型误漏检及节拍以工位条件为准。保留 D11 的未达标项，不据此承诺生产节拍。

### 暂缓范围

G 在线节点市场及客户端不进入实施顺序。市场平台由其他仓库负责。[原设计](node-pack-marketplace.md)仅保留外部边界。当前维持单包 ZIP 导入导出，暂不增加多包、模型部署和工作流的联合交付。

## 接入硬件后再验收

[D11 模拟结果](node-pack-frame-delivery.md)采用四路 5120 × 5120 Mono8，每路 100 ms，相邻路相隔 25 ms。修改版三个背景负载合格窗口共 600 个计划，582 次按时、9 次超期、9 次占用未发。9 次超期后的首个可发计划均按时完成。未达到零漏拍目标。生产调用不排队、不自动重试、不补拍、不调整触发时间。调用失败由调用方明确处理。

接入真实设备后按[工位验收设计](node-pack-acceptance.md)记录相机型号、序列号、固件、MVS 版本、接口拓扑、像素格式、曝光和光源时序。先验证单拍、多光源连续拍摄、同一工作流多相机及不同工作流各用独立相机，再测预览开关、断连重连、占用冲突、断电和未决拍摄恢复。逐拍核对帧号、参数、原图、交付结果和延迟，区分占用未发、明确失败、结果未知及超期。节拍、恢复时间、误漏检阈值和长测时长按工位单独确定。
