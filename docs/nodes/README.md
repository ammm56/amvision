# 节点扩展

本目录保存 Node Pack、Custom Node、runtime hook 和节点示例。系统分层见 [节点系统](../architecture/workflows/node-system.md)，Node Catalog 与 Workflow JSON 见 [Workflow JSON](../architecture/workflows/json-contracts.md)。

[工作流节点实现与海康接入核对](../development/workflow-node-code-map.md)沿源码说明核心节点扫描、节点包注册、端口与参数解析、预览、正式执行和资源释放，附无硬件验证结果。

## 当前进度

**F 阶段已收尾。** [Windows x64 CPU 发行验证](node-pack-release.md)在 standalone、workstation 和无界面 edge 各验证 13 个包。其他目标发行环境与真实设备具备条件后另验。在线节点市场及其客户端暂缓。

先查[节点包与作者 SDK 实施进度](node-pack-progress.md)和[依赖复核与后续建议](node-pack-progress.md#遗留问题与实施顺序)。13 个包已完成 Python SDK 源码迁移和逐包生命周期验证。节点包可以分别交付，并依赖其他包公开的算法和类型。例如二维连接器复用 OpenCV 的端口类型，同时支持[独立界面交付](../../custom_nodes/connector_nodes/README.md#作者构建与验证)。[E2 工作流与节点 SDK 迁移](workflow-sdk-migration.md)说明项目盘点、候选复核、发布和实例切换。D 阶段无硬件专项已收尾，实际相机性能待接入硬件后验收。

## 文档

- [受管节点包后端与验收](node-pack-backend.md)汇总现行边界、切版、复核和模拟测试。接口见[作者 SDK](author-sdk-v1.md)、[本机安装库](../api/node-pack-installation.md)与[工作流入口](../architecture/workflows/workflow-entries.md)。
- [工作台运行时扩展与作者 SDK](node-pack-workbench.md)说明独立交付、页面和面板、编辑器、预览与故障处理。可用[无硬件验收](node-pack-acceptance.md#工作台无硬件验收)验证完整流程。
- [源码目录的 Node Pack manifest](node-pack-manifest.md)保留早期格式与能力说明，当前构建使用[作者 SDK](author-sdk-v1.md)。
- [节点包设计评审记录](node-pack-review.md)保留立项时的产品边界和后续工作。
- [管理、离线交付与外部市场接入](node-pack-marketplace.md)说明本机生命周期和未来客户端接入边界。市场平台在其他仓库开发。详见[宿主依赖和单包 ZIP](node-pack-offline-runtime.md)。
- [作者 SDK 与执行](node-pack-sdk-design.md)、[工作流入口](../architecture/workflows/workflow-entries.md)、[工作台页面与面板](node-pack-workbench.md)分别说明开发接口、运行范围和交互约束。
- [性能、结果与长期运行验收设计](node-pack-acceptance.md)说明对照、故障模拟和工位指标。[D 阶段无硬件验收](node-pack-stage-d.md)记录复现命令、修复结果和待验证范围。
- [多工作流取图与调度](node-pack-cadence.md)区分未发送、明确拒绝、结果未知和返回超期，记录 100 ms 同步与错峰调用对照。
- [四路同步取图复核](node-pack-controlled.md)按背景负载、工作台订阅和显式双图返回对照启动时间、超期和 GC。
- [四路原图 mmap 验收](node-pack-mmap-cadence.md)覆盖正式本机 Trigger、原图校验、ACK、生产宿主与预览订阅。
- [双进程与原图传输对照](node-pack-split-cadence.md)记录工作台独立运行、生产 GC、显示连线及分块写入的开发机复测。
- [取帧复制、预览与调度复测](node-pack-frame-cadence.md)记录 25 MP 灰度原图工作区、预览争用、触发前刷盘和四路 100 ms 对照。
- [触发保护与预览调度复测](node-pack-trigger-cadence.md)记录单拍合并刷盘、异常退出保护、预览线程 CPU 限制与四路同步派发的前后对照。
- [四路原图与预览开关交叉复测](node-pack-crossover-cadence.md)记录 SDK 迁移后的正反订阅实验、线程与磁盘计数、内存复制和父进程租约回收对照。
- [独立调用端与 Windows 内核跟踪](node-pack-kernel-cadence.md)记录四路独立进程调用、内核调度等待、磁盘刷新和灰度回退路径的复测。
- [四路相机现场节拍复测](node-pack-field-cadence.md)记录每路 100 ms、相邻路相隔 25 ms 的测量、同起点压力对照和保护文件策略。
- [四路原图交付与超期恢复](node-pack-frame-delivery.md)记录 mmap 范围锁、内核跟踪和超期后下一个可发拍次的验收结果。
- [独立安装与运行时加载设计](independent-node-packs.md)核对现有源码和迁移范围。[扩展契约草案](node-pack-extension-contracts.md)给出协议与处理流程示例。实施状态以受管节点包后端及工作台 SDK 文档为准。
- [Runtime hook 与回调](runtime-hooks-callbacks.md)：Trigger、hook、结果上报和外部调用边界。
- [OpenCV 圆节点](opencv-circle-nodes.md)：Hough Circles、Circle Measure 与四圆角点组合。
- [圆心定位、ROI 前景比较与裁剪读码](roi-comparison-and-crop-decode.md)：图案配准、可编辑ROI阵列、边界比较与条码坐标关联；[正面实图验证](../operations/linescan-front-array-validation-20261029.md)。
- [按区域测量、判定与证据绘图](inspection-measurement-items.md)：独立测量、显式阈值、按 ID 汇总和逐项证据预览。
- [文件记录、汇总与字段显示](file-record-display.md)：通用规则计数、JSONL、增量汇总及图片角标。
- [节点分类](../architecture/workflows/node-taxonomy.md)：Core/Custom 分类、命名和职责。
- [海康 MVS 独立节点包](../../custom_nodes/hikrobot_mvs_nodes/README.md)已迁移至作者 SDK，源码配置默认禁用，提供 15 个节点，支持软件与外部硬件触发、会话内多次采集、曝光同步频闪、自动曝光与增益、白平衡、Gamma、黑电平、实时预览和全幅框选 ROI。参见[多光源编排](../development/hikrobot-mvs-camera.md)和[参数与 ROI](../development/hikrobot-mvs-parameters.md)。已完成模拟验证，真实设备待验收。`camera.nodes` 继续提供 USB/UVC 节点。

## 示例

- `examples/example.simple-node-pack.manifest.json`
- `examples/barcode.nodes.manifest.dependency-example.json`
- `custom_nodes/_scaffold/`
- `custom_nodes/hello_world_nodes/`
- `custom_nodes/barcode_nodes/`

## 当前执行模型

- 安装或启用 Node Pack 表示使用者信任其代码。
- Core Node、内置 Node Pack 和第三方 Node Pack 使用同一套进程内直接调用路径。
- 正常节点执行不创建 per-node 隔离进程，也不经过跨进程 Mailbox。
- manifest 声明版本、依赖、capability、config schema、timeout 与启用状态，不维护 permission scope。
- Workflow Runtime worker、Deployment 常驻进程和后台 Worker 属于服务生命周期边界，不是节点权限沙箱。

外部 HTTP、数据库、PLC、相机和模型调用由对应节点实现连接、超时、取消和错误映射。未经信任的代码需要操作系统级进程或 container 隔离，不通过隐藏的 per-node 兼容路径接入。

## 维护规则

- 节点输入输出与参数由 NodeDefinition 和 Catalog 定义，前端不维护第二套 Python 节点规则。
- `node_type_id`、payload type 和公开字段变化必须同步示例、测试与 Workflow 迁移。
- 场景化协议、硬件桥接和行业规则优先进入 Node Pack，不膨胀核心平台。
- 当前实现不保留已删除节点、旧 schema 或隐藏转发别名。
