# 节点包作者 SDK 与工作流执行设计

**已实现范围见 [Python 作者 SDK v1](author-sdk-v1.md)。** SDK 1.2.0 已接入图像集合、运行资源、模型会话、三维计量输入检查、设备启动与交互预览。本文保留设计目标，具体可调用接口以 [SDK 定义](../../sdks/node/python/src/amvar_node_sdk/__init__.py)和[宿主适配](../../backend/service/application/workflows/node_sdk_adapter.py)为准。现有[工作流调用 SDK](../api/workflow-sdks.md)与[连接配置包](../api/sdk-config-packages.md)面向应用调用者，继续各自管理。相关设计见[管理与市场](node-pack-marketplace.md)、[制品契约](node-pack-extension-contracts.md)和[工作台接口](node-pack-workbench.md)。

## 1. 从现有依赖确定迁移范围

### SDK 1.2.0 迁移结果

以下为 E1 阶段记录，当前包清单见[逐包验收](node-pack-progress.md)。当时按 `custom_nodes/*/manifest.json` 的 `customNodeCatalogPath` 汇总，13 个包均已声明 `sdk: ">=1.2,<2"`，共 326 个节点定义和 34 条包内 payload 声明。各包版本与实测范围见[实施进度](node-pack-progress.md)。迁移时按各包 `files` 逐项扫描 589 个登记的 Python 文件，未发现行首直接写出的 `import backend` 或 `from backend`。源码树中仍有依赖宿主的目录生成脚本，扫描不覆盖动态导入。此统计反映源码迁移，不代表现场已切版。

| 用途 | 包目录与节点数 |
| --- | --- |
| 基础、通信与集成 | hello_world_nodes 1、database_nodes 1、http_nodes 1、plc_nodes 4 |
| 采集 | camera_nodes 9、hikrobot_mvs_nodes 15 |
| 视觉与计量 | barcode_nodes 49、connector_nodes 2、opencv_nodes 195、metrology3d_nodes 37 |
| 模型 | locateanything_nodes 4、sam3_segment_nodes 5、yoloe_open_vocab_nodes 3 |

### 迁移前调查基线

静态核对以 `custom_nodes/*/manifest.json` 所在的 13 个目录为准，递归扫描 Python 文件的 import 语句，含构建器及类型导入，排除脚手架和其他安装库。动态导入和宿主反向调用不在此计数内。485 个文件直接导入了 `backend`，涉及 123 个模块和 428 个去重的模块与符号组合。由此不能推断有 428 个接口需要公开。

| 现有目录 | Python 文件 | 直接依赖宿主的文件 | 宿主导入语句 | 迁移验证重点 |
| --- | ---: | ---: | ---: | --- |
| hello_world_nodes | 1 | 1 | 3 | 仓库外定义、注册、单次调用 |
| barcode_nodes | 86 | 16 | 34 | 图像借用、码值、边界与绘图 |
| camera_nodes | 34 | 21 | 33 | 通用设备占用、取消与释放 |
| connector_nodes | 17 | 5 | 18 | 跨包算法、数据契约、配方编辑 |
| database_nodes | 22 | 9 | 19 | 外部驱动、凭据引用、事务结果未知 |
| hikrobot_mvs_nodes | 19 | 14 | 28 | 多设备、预览、启动钩子与长期资源 |
| http_nodes | 27 | 13 | 29 | 请求截止时间、取消和副作用 |
| locateanything_nodes | 7 | 3 | 8 | 模型加载、量化条件及能力选择 |
| metrology3d_nodes | 152 | 140 | 622 | 点云、输入检查、资源与显示 |
| opencv_nodes | 257 | 207 | 602 | 图像、坐标、算法公开接口和并发 |
| plc_nodes | 33 | 19 | 36 | 外部写入、时序、回执和恢复 |
| sam3_segment_nodes | 38 | 17 | 32 | 模型会话和自动标注 |
| yoloe_open_vocab_nodes | 35 | 20 | 34 | 延迟加载、词表和模型结果 |
| 合计 | 728 | 485 | 1498 | 以上为调查基线，迁移前重新盘点 |

迁移前 326 个定义均使用 `python-callable`。节点端口共引用 55 个不同类型 ID，其中 21 个未由这批包声明。35 个包内 payload 都声明为 `inline-json`，含会话和数据引用，`transform3d.v1` 没有在这批端口上使用。类型目录与端口使用集合不能互推。导出时按定义及依赖追踪，不能因为当前无直连端口就删掉一个公开数据协议。

迁移按用途分类。声明模型、输入输出、错误和执行上下文归基础 SDK。资源、显示、模型和设备归可选接口。具体算法、协议实现、业务文案和数据转换留在包中。对宿主私有服务的导入逐项替换或移除。SDK 不复制整个 `backend` 目录，节点包不能把宿主内部的可变对象当作公开接口。

## 2. SDK 交付、版本与注册

当前作者 wheel 提供 Python 接口、工作台 TypeScript 声明、构建器和离线样例。单包 CLI 负责核对登记文件和生成后端 ZIP，SDK 版本兼容性和依赖检查由宿主执行。可独立分发的版本化 schema、能力目录和仓库外通用模拟宿主仍属规划。作者工具和宿主需共用契约样例。

以下为设计要求。当前可用登记项以 [Registrar](../../sdks/node/python/src/amvar_node_sdk/__init__.py) 为准，尚无通用的能力版本协商接口。

- 包声明后端 API、工作台 API、各可选能力和公开数据类型的支持范围。宿主返回精确协商结果。缺必需能力时拒绝启用对应部件。可选能力只能停用已声明且可独立关闭的功能，禁止把缺项解释成默认允许。
- 外部格式、基础 API、能力、节点类型及参数 schema 各自定版。增加可忽略的返回字段可升次版本。改变默认行为、单位、所有权、错误或副作用语义时升级主版本。未知必需字段拒绝。格式升级使用显式转换与结果对照，禁止在加载生产图时原地改写数据。
- 静态清单声明节点、payload、注册键、依赖、权限、资源字段、回调范围和超时。受控注册阶段只把声明映射到实现并返回可注销记录。不得在模块顶层、注册或反注册时启动服务、连接设备、读业务数据或加载权重。注册失败按相反顺序撤销全部登记，不污染已生效目录。
- [宿主注册器](../../backend/service/application/workflows/runtime_registry_loader.py)按依赖闭包加载，向 SDK 作者提供本包定义查询和登记器。重复登记、越权登记、清单缺项、必要处理器缺失和循环依赖均失败。

| 登记入口或预留项 | SDK 的输入和输出 | 运行边界与必测项 |
| --- | --- | --- |
| `register_python_callable` | 节点类型、处理器。执行时接收 Invocation，返回按端口名组织的 Outputs | 默认进程内调用。返回前验证并转交输出所有权 |
| `register_algorithm` | 本包已声明的算法 ID、处理器。接收只读 JSON 值和 Control，返回 JSON 值 | 仅供直接声明该算法的消费者通过 `Invocation.call` 调用 |
| `register_worker_task`（预留） | 明确任务种类、输入、结果与取消协议 | SDK 1.2.0 未提供该入口 |
| `register_input_inspector` | 节点类型、输入端口名和接收 Invocation 的检查处理器，返回结构化检查结果 | 同时声明 `cloud.process` 和 `cloud.preview`。三维计量已有两个登记。仅检查输入时目标不执行，上游仍按真实副作用复核 |
| `register_model` | 提供者键、能力和 load / warmup / validate / close | SAM3、LocateAnything 已使用。适配器在宿主内部调用 `register_model_session_provider`。YOLOE 使用会话池 |
| `register_interactive_preview` | 节点类型和根据参数返回布尔值的选择函数 | 登记时仅提供判断逻辑。运行中的预览操作见[设备接口](../../sdks/node/python/src/amvar_node_sdk/devices.py) |
| `register_worker_startup` | 节点类型元组和启动回调。回调接收 StartupNode 元组和 DeviceWorker | 包决定是否预连接以及连接哪些设备。运行实例停止时释放 |
| `load_driver` | 无参数，返回宿主授权的本机驱动绑定 | 需声明 `device.driver`，不能自行传入模块名或路径 |

## 3. 节点执行请求与返回

[执行请求](../../backend/service/application/workflows/execution/contracts.py)和[运行上下文](../../backend/service/application/workflows/service_runtime/context.py)留在宿主内部。SDK 1.2.0 的 `Invocation` 提供包和节点身份、运行与调用 ID、用途、参数、输入、控制、跨包调用和已占用资源键。可选能力通过 `vision`、`cloud`、`devices`、`acquire_session`、`run_resource` 分别提供。下表描述设计目标。当前没有通用 `services` 字段、循环路径字段或作者可返回的 `Failure` 类型。

| 对象 | 内容与约束 |
| --- | --- |
| Invocation | 包、节点定义及版本、节点实例、Run、唯一调用 ID、循环路径、用途、执行身份。项目仅提供当前授权范围 |
| parameters / inputs | 解析后的只读参数与端口值，保留缺失、显式空、空集合和默认值的差别。动态选项和选择器由宿主解析，包可校验业务组合 |
| control | 单调时钟剩余预算、取消信号、检查点、限频进度、作用域清理登记。子调用只能缩短剩余时间 |
| services | 按声明和当前上下文授予的资源、模型、预览或业务操作句柄。不暴露裸凭据、数据库对象、Web 请求和全局应用 |
| Outputs | 声明端口到类型化值或引用的映射。警告、显示和跟踪单独传递。发布记录只保留允许持久化的摘要 |
| Failure | 稳定错误码、阶段、节点调用、资源键、可公开原因、处置建议、操作编号、外部动作结果状态。详细堆栈留在受控日志 |

[图执行器](../../backend/service/application/workflows/graph_executor.py)包含输入绑定、截止时间和输入检查路径，普通执行完成处显式检查未声明端口名。新契约在普通节点、循环体、检查与预览分别验证必需输出、可空性、复数端口、类型版本、尺寸与有效期。条件输出显式声明生效谓词。转换只能使用已声明的转换步骤。错误输出不能先送下游再补报失败。

**调用顺序**为固定执行身份和资源范围、绑定并校验输入、申请并发额度、执行业务、校验输出、移交有效引用、释放其余资源。任何异常沿原路释放。循环与并行分支使用不同调用 ID。预览观察者不存在时跳过显示编码和不必要的进度序列化。日志不得包含整幅图、设备口令或模型内容。

- [超时策略](../../backend/service/application/workflows/execution/node_pack_timeout.py)已有默认、最大和终止宽限时间。有效预算取上层剩余时间、节点配置与包上限的最小值，覆盖排队、锁等待和外部调用。跨进程传剩余预算并扣除已耗时间。取消后拒绝新副作用，超时后的迟到结果不得进入下一次调用。
- Python 调用与原生阻塞分开处理。宽限期后由进程管理器收回受影响执行单元，核实进程树和设备状态。外部动作分为未发出、确认成功、确认失败与结果未知。最后一种只允许查证和受控恢复。不得自动重拍、重复写寄存器或重复提交部署。
- [现有并发推导](../../backend/nodes/concurrency_policy.py)排除带 `author_sdk` 标记的自定义节点，默认串行节点不会因分类前缀获得并发。显式声明无状态、按资源键串行或有界并发后分别验证。同一物理设备的互斥跨节点、服务、工作流和预览生效。多设备固定获取次序，部分失败释放已获资源。互不相关的设备不得使用全局取图锁。

## 4. 数据、资源与模型

| 范围 | 生命周期与失效规则 | 现有场景 |
| --- | --- | --- |
| JSON 值 | 限深度、数量和字节数。可持久化与仅运行时字段分开。拒绝不可表示的数值、任意 Python 对象与隐式路径 | 小型标量、表格、业务结果 |
| 图像、点云、张量 | 生产者交付只读借用或明确转移所有权。声明格式、shape、dtype、步幅、平面、设备、坐标系与单位。修改需申请输出缓冲。跨进程只传有期限且绑定所有者的引用 | 下游扇出、显示与推理并行，最后一个读者完成后才能复用缓冲 |
| 显示 | 宿主分配显示预算、变换描述、区域与版本，允许限频、降采样、取消和背压。显示数据不能作为原始生产输入 | 用显式显示接口替换海康的 `_runtime_preview_capture` 和计量的 `_editor_preview_image_sink`、`_input_display_options` |
| 会话、逻辑设备 | 引用包含作用域、代次和能力。Run 结束归还逻辑借用，Worker 可保留包选择的物理连接。跨 Run、重连或代次变化后拒绝旧句柄 | 同图多机、多光源多次触发、断线后重新校验参数及帧序 |
| 稳定资源 | 声明字段路径、条件、读写、资源类型、版本、归属、导出和重映射规则。发布固定版本，导入在目标项目重新授权 | [计量资源](../../backend/service/application/workflows/documents/measurement_resources.py)和[点云应用](../../backend/service/application/workflows/cloud_package.py)当前有按类型的处理 |

对嵌套资源声明，至少用一组源、目标及数组路径验证。读取已有资产时记录版本和摘要，写新版本时记录目标、基准版本和操作编号。切换资源种类必须清理互斥字段。条件不满足的隐含路径不能产生访问权。运行时会话、临时帧、目标机路径、连接授权和密码不得写进模板或随应用导出。

**模型使用分两条路径。** 已发布部署经原有推理网关选择已授权实例和已验证的 Build。包内模型用[会话契约](../../backend/service/application/workflows/model_sessions/contracts.py)管理加载、预热、自检和关闭。[现有会话管理器](../../backend/service/application/workflows/model_sessions/manager.py)校验引用范围和代次。新缓存身份还应包含实际模型摘要、提供者实现、构建、设备、精度、相关配置、预处理和能力版本。更换设备或权限不得沿用旧句柄。显存不足须明确失败。不能自动改变输入格式、设备或精度。

## 5. 包之间怎样复用

13 个源码包中仅[连接器清单](../../custom_nodes/connector_nodes/manifest.json)声明包间依赖，要求 `opencv.nodes` 版本 `>=0.1.10 <0.2` 提供 `image-pose.v1` 和 `geometric-features.v1`。图像身份、定位和测量复用 [SDK 量测模块](../../sdks/node/python/src/amvar_node_sdk/metrology/)。[目录生成脚本](../../custom_nodes/connector_nodes/workflow/catalog_builder.py)仍引用 OpenCV 包的类型定义，未列入交付文件。宿主加载已登记的 JSON 目录。

这批包没有声明跨包算法。[两个独立样例](../../sdks/node/python/src/amvar_node_sdk/examples/build.py)演示 `example.double` 的提供和消费，[契约测试](../../tests/test_author_node_sdk.py)覆盖直接授权与输入输出校验。当前算法只传 JSON，不传图像缓冲或设备句柄。以下为扩展设计。

已确认允许调用其他节点包明确发布并标版本的算法和数据类型。建议以一项公开能力为最小单位。每项导出声明提供包、稳定 ID、主版本、输入与输出 schema、单位、所有权、错误、并发与副作用范围。消费者明确声明依赖版本范围、能力及所需类型。构建期校验声明，安装期解析无环依赖，发布时固定提供者、实际版本、内容和接口摘要。数据类型重复定义、同名冒用、缺项、未授权或双方版本无交集时给出完整依赖路径。

- 数据与纯算法分开授权。纯算法在同一受信 Worker 中预先解析为受限调用句柄，复用输入缓冲、截止时间与取消信号，禁止把任意模块名或表达式交给宿主执行。提供方不能借调用取得消费者权限。设备写入和部署变更不能伪装成计算函数。
- 只使用连接器节点的图也要能加载其实际依赖的 OpenCV 能力。不能依赖图中恰有另一个 OpenCV 节点或父进程已经导入过对应模块。撤下提供包前查全部反向依赖，允许显式联合变更。
- 首轮用两个实际提供节点的包验证接口，不额外推出无节点的通用库包。接口缺失时明确报告依赖，禁止自动导入提供者内部模块。

**连接器迁移验证。** 仅包含连接器节点的样例图也要解析 OpenCV 包提供的两种类型。对同一组工件逐项比对姿态、区域、得分与判定。替换类型提供包时验证发布指纹改变、旧调用被拒、禁用影响清单完整、无关图仍可执行。合成工件对照范围见[实施进度](node-pack-progress.md)，生产样本留待工位验收。

## 6. 工作流发布、启动和回滚

[执行锁](../../backend/service/application/workflows/node_pack_execution.py)现行格式为 `amvision.node-pack-execution.v1`，记录节点所属包与定义摘要，以及依赖闭包内的包版本、内容摘要、依赖版本和环境摘要。下文对模型、资源和现场回读的完整追踪属于设计目标，不能仅凭该锁证明。

| 位置 | 现状 | 新契约必须覆盖 |
| --- | --- | --- |
| [发布服务](../../backend/service/application/workflows/app_version_service.py) | 涉及受管包时将 `execution_lock` 写入依赖并纳入内容指纹及完整性重算 | 所有包执行身份一致性检查和高风险操作复核分别保留 |
| [应用导出](../../backend/service/application/workflows/app_package_export.py)及[导入](../../backend/service/application/workflows/app_package_import.py) | 依赖投影包含节点定义摘要和包 manifest 摘要 | 现有应用独立导入时须核对依赖，旧投影不足以证明执行身份。材料不足时只供检查，不能据此启动。节点包单独传递，联合打包留待系统稳定后评估 |
| [正式进程](../../backend/service/application/workflows/worker/process.py) | 冻结发布路径先刷新包目录，重算快照指纹并核对执行身份，再刷新运行时注册器 | 使用同一快照的使用凭证，初始化及复核就绪。失败逆序释放 |
| [预览进程](../../backend/service/application/workflows/preview/worker.py) | 当前按启用包签名刷新，可能同时清缓存 | 按本次预览实际执行闭包核对。控制消息要求匹配原会话，失效只清理相关资源。原生状态无法分离时回收所属进程 |
| [资源监测](../../backend/service/application/workflows/service_runtime/worker_resources.py)及[维护动作](../../backend/service/application/workflows/worker/device_actions.py) | 已有 provider、资源键、Worker 身份与可用动作检查 | 核验安装身份、提供者、占有者和动作代次。包决定设备参数、连接方式与恢复。宿主不解释序列号和节点私有参数 |

执行锁的最小内容为格式版本、宿主执行协议、涉及的节点与定义摘要、后端发布与全部执行文件摘要、已解析依赖边及能力版本、必要宿主能力实测身份、静态模型和资源版本、影响结果的配置和复核策略。排除 UI、网站信息、无关包、瞬时资源句柄、时间戳与全局目录代次。动态输入和实际设备回读进入单次执行追踪。不可重现的动态选择需明确选择范围与后续审计方式。

**变更判定示例。** 只有界面更新时，已获准的工作流继续运行。传递算法提供者修改代码时，即使所有节点参数不变，旧发布也不能被新版实现接管。经管理员恢复完整旧组合并重新验证后，可使用匹配的发布。若继续使用新版则显式复核并重发。拒绝同版本异物，不能把重新发布当作绕过同版冲突的途径。

## 7. 作者验收样例

1. 仅安装作者 SDK 和已声明的宿主能力，在仓库外从零注册最小节点。检查重复键、缺处理器、错误端口、空值、取消、清理及错误脱敏。
2. 用独立样例复现图像扇出和循环，提前结束一支、取消另一支，校验引用释放、旧帧拒绝与无隐式复制。增加只读检查与上游副作用复核。
3. 用两包验证传递依赖、单独升级提供者、冲突、卸载、回滚和仅 UI 变化。旧发布、旧控制、旧能力句柄和新调用分别验证。
4. 模拟设备和模型验证多项目、跨 Run 复用、重复请求、回读失败、超时后结果未知、启动取消、异常退出及撤销。生产硬件与模型还需通过[工位验收](node-pack-acceptance.md)。
