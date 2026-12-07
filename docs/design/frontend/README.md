# 前端产品与界面设计

**标注当前图稿（2026-12-03）：** 76张已重绘，当前38场景76张亮暗图完成逐图静态检查。见[设计总览](generated/标注/设计总览.html)与[核对结论及实施细节](annotation-design-review.md)。当前入口只引用当前图、当前提示词和清单；部分旧文件删除受自动审批阻止，清理尚未完成。Workflow应用在应用页手动启停。

本目录保存产品原则、信息架构、设计系统和页面规格，作为实现约束和评审基线。设计审查及出图要求单独记录，不能把设计图当作已经实现的功能或运行验收证据。

**标注页面设计（2026-12-02）：** 新增“项目 → 任务 → 标注 → 数据集”的导航分类设计，覆盖独立编辑器、草稿、复核、本地 AI 辅助及生成新版本。38个场景、76张亮暗图已生成，见[设计总览](generated/标注/设计总览.html)、[生成清单](generated/标注/生成清单.json)、[核对记录与剩余差异](annotation-design-review.md)、[功能规格](annotation-pages-design.md)和[中文提示词](prompts/标注.md)。使用内置图片工具，实际模型名称不可核实。独立路由已开始实现，当前可运行范围和逐场景缺口见[实现进度](annotation-implementation-progress.md)；旧数据集外部交接继续保留。

**自动标注首期范围：** [自动标注设计](auto-annotation-design.md)统一项目已部署模型、SAM3、LocateAnything 和定位后分割组合，包含试跑、批量执行、自动写入草稿、候选审阅及版本追溯。[自动标注提示词](prompts/自动标注.md)对应15个场景、30张已生成图；基础22个场景与版本列表1个场景共46张另计。SAM3 复用 Node Pack/Workflow Runtime，LocateAnything 需新增适配，不把模型能力规划视为已接通。

**标注规划复核（2026-12-02）：** [检查记录](annotation-plan-review.md)列出12组已补齐的设计问题，以及模型兼容、数据迁移、完整正确性、页面与性能4项剩余实施门槛。新增裸图导入、内容快照、发布范围、掩膜持久化、权限和任务恢复规则；完成规划不等于完成产品验收。

**代码实施进展（2026-11-04）：** 首批公共主题、抽屉/对话框及项目分类已接入真实 v1 API；[完整性复核](../../development/project-workspace-ui-completeness-review.md)列出的删除待确认恢复、离页草稿、概览展开/刷新、权限及 SDK 大清单缺口已补齐并验证。当前结果与边界见[收尾验收记录](../../development/project-workspace-completion-validation.md)，后续步骤见[实施计划](frontend-implementation-plan.md)。原清点覆盖10个分类493组、986张有效图；本次未重新目视验收全部图片，也未完成其他分类页面改造。

部署收尾复核：主流程和关键状态已覆盖，可开始推理分类设计；版本类别数、导入资源和协议入口8张图已修订，亮暗配对保留。见[收尾复核与推理衔接](deployment-design-review.md#13-收尾复核与推理分类衔接)。


**最新要求（2026-10-23）：以 `bak1` 中大部分合理设计为基础统一风格、修正局部错误。左侧导航参考现有简洁平级形式，顶部没有独立栏；旧宽屏图右侧是按需展开的抽屉。刚才的五入口合并和固定列表详情方案已否决，见[修订要求](redesign-brief.md)与[修订方案](frontend-redesign-plan.md)。**

2026-10-22 已核对文档、当前前端源码、开发页面与旧设计图，并补齐完整目标导航、数据集标准管理和新视觉能力的 UI 规划。本轮只更新设计文档和归档，不改变前端、节点或执行链路。

2026-10-23 已完成全部 59 张旧图的逐图审查，见[保留与修正清单](bak1-review-2026-10-23.md)。`bak1` 保持不变。项目当前设计与历史阶段记录分开，后续按页面类型命名。数据集管理、部署导入、触发详情的此前新稿已被否决，见[否决记录](resource-pages-review-2026-10-23.md)。设计确认不代表产品已实现。

## 文档

**节点分类（2026-10-31）：** 累计49组98张亮暗图与98份中文规格。本轮同名修订变更处理中、复杂参数2组，新增技术信息展开1组，三项复核问题已闭合。见[最终修订](node-final-refinements-design.md)、[页面规划](node-pages-design.md)、[完整性核对](node-completeness-audit.md)、[中文提示词](prompts/节点.md)、[核对记录](node-design-review.md)和[总览](generated/节点/设计总览.html)。当前静态范围可进入设置分类设计；真实交互与功能另行验证。

**设置分类（2026-11-02）：** 当前28组56张，整个现有设计集已按细节优化重新输出。保留合理导航与页面分工，优化表单、权限选择、表格和运行明细；品牌绿配白色选择标记，28组亮暗几何与10项本轮交互检查通过。见[优化说明](settings-detail-refinement.md)、[QA](prototypes/settings/design-qa.md)、[中文提示词](prompts/设置.md)、[设计总览](generated/设置/设计总览.html)。

设置[完整性复核](settings-completeness-audit.md)已更新整改结果；整个分类剩余分支和未来扩展在[状态范围](settings-state-coverage.md)标注，设计样稿不等于产品实现或生产验收。

**集成分类（2026-10-30）：** 累计46组92张亮暗图及92份中文规格。新增扫描进度恢复、技术信息展开2组，同名修订ZeroMQ/共享内存接入、待确认状态及抽屉背景等7组，本轮18张已逐张核对。见[完整规划](integration-pages-design.md)、[收尾规格](integration-final-refinements-design.md)、[中文提示词](prompts/集成.md)、[核对记录](integration-design-review.md)和[总览](generated/集成/设计总览.html)。[完整性复核](integration-completeness-audit.md)中的静态设计问题已关闭，可以进入节点分类设计；真实交互及未来能力实现另行验证。

**应用分类（2026-10-30）：** 累计65组130张亮暗图、130份中文完整规格。已补齐[完整性复核](application-completeness-audit.md)发现的4项缺口：编辑现有实例配置、实例诊断、执行失败记录详情、准备新调用确认。见[收尾规格](application-final-states-design.md)、[完整规划](application-pages-design.md)、[中文提示词](prompts/应用.md)、[逐图复核](application-design-review.md)和[总览](generated/应用/设计总览.html)。本轮静态范围已完成，真实交互及共享专题另计，下一步进入集成分类。

**当前图编辑设计：** 2026-10-29，累计3组6张亮暗图、6份中文规格：节点库局部、应用模式配置、双图结果内容区。已逐张静态核对，尚未经过用户确认或Vue交互验证。导航、图编辑顶部和节点布局沿用[当前实现基准](graph-editor-current-baseline.md)，没有新的工作台外壳。新增[应用模式使用设计](graph-editor-app-mode-design.md)与[中文提示词](prompts/应用模式.md)；完整状态见[局部规划](graph-editor-local-design-plan.md)、[页面状态](graph-editor-pages-design.md)，有效文件见[总览](generated/图编辑/设计总览.html)及[复核](graph-editor-design-review.md)。

**当前推理设计：** 2026-10-29，仍为67组134张亮暗图及134份中文规格。本轮同名修订短屏对象详情亮暗2图，纠正覆盖面板挤压底图的问题；其余132张沿用此前记录。同步保存回看路径、部分只读字段和开关外观仍待修订。见[页面规划](inference-pages-design.md)、[任务详情定义](inference-result-details-design.md)、[中文提示词](prompts/推理.md)、[总览](generated/推理/设计总览.html)和[共享面板复核](inference-design-review.md#21-共享覆盖面板修订)。图编辑首批已开始，不等于推理交互或完整设计已验收。

**当前部署设计：** 2026-10-26，累计74组亮暗配对、148张静态图与148份中文规格，第四批已补11组22张交互收尾图。保留完整布局和操作，仅压缩冗余说明。待用户审阅。见[页面规划](deployment-pages-design.md)、[异常恢复与后端参数](deployment-closure-states-design.md)、[交互收尾](deployment-interaction-completion-design.md)、[中文提示词](prompts/部署.md)、[设计总览](generated/部署/设计总览.html)和[逐图复核](deployment-design-review.md)。指定的主要流程和恢复分支已补齐；真实交互及功能实现另行验证。

**当前模型设计：** 2026-10-26，模型分类共90组亮暗配对、180张静态图。本轮修订转换与导入列表，补7组操作去向和提交状态；中文规格与图稿已逐张核对，待用户审阅。见[页面规划](model-pages-design.md)、[操作去向与提交状态](model-flow-closure-design.md)、[中文提示词](prompts/模型.md)、[设计总览](generated/模型/设计总览.html)及[当前复核](model-design-review.md#12-操作闭环复核与当前结论)。静态范围可进入Vue 3原型，真实交互与可访问性另行验收。

**当前数据集设计：** 截至 2026-10-25，累计 **56 组亮暗配对、112 张静态稿**，待用户审阅。最新同名修订8图：编辑信息及文件关联样本抽屉整屏遮罩、空态重复入口、版本分组检查说明；同步纠正24份提示词中的遮罩范围错误。见[设计总览](generated/数据集/设计总览.html)、[页面方案](dataset-pages-design.md)、[工作区与状态规格](dataset-workspace-completion-design.md)、[管理规格](dataset-management-states-design.md)、[向导规格](dataset-wizard-states-design.md)、[复核记录第11节](dataset-design-review.md)和[中文提示词](prompts/数据集.md)。主要页面与代表状态已有设计，可以进入[模型分类设计准备](prompts/模型.md)；数据集真实滚动、焦点、权限和错误组合仍需交互原型验证。

**当前项目设计：** 15 组亮暗配对、共 30 张图，统一从[设计总览](generated/项目/设计总览.html)查看；图片直接放在 `generated/项目/` 根层。见[检查记录](project-complete-design-review.md)、[生成清单](generated/项目/生成清单.json)和[完整产品规格](project-complete-design.md)。本次补齐删除确认、依赖阻止的暗色稿，以及 SDK 长资源列表亮暗稿。目录只有 30 张 PNG、一个总览、一个清单，没有子目录；中文规格一图一份，共 30 份。新版待审阅，未修改产品代码。

**完整产品设计原则：** UI 面向未来完整实现，不由当前 API、字段或页面进度限定。当前代码检查只记录实现差距；目标规格决定需要补齐的服务能力。项目分类按[完整产品设计](project-complete-design.md)继续修订、补图和亮暗/短屏核对。

**当前中文提示词入口：[UI 设计提示词](prompts/README.md)。** 已从 Git 历史恢复旧 Image 2 / Google Stitch 提示词的页面内容，按最新规则修订并补齐各场景；[历史来源与对应关系](prompts/历史来源.md)区分原文、当前场景和新增规划。提示词正文使用中文，专有名称保持英文。先核对页面文档和提示词，再逐页生成，不直接沿用旧导航、顶栏或英文请求。

提示词恢复阶段为 13 份文档、45 个场景、61 段提示词，见[恢复与检查记录](prompt-restoration-review-2026-10-23.md)。补充项目概览和状态修订时为 15 份文档、49 个场景、88 段提示词；这些是历史阶段计数。数据集提示词现已按最新要求重写，当前范围以各页文档为准；此前数据集亮暗稿已否决并删除。

项目列表“查看”补充为独立[项目概览](project-overview-design.md)，保留旧 P02 的资源与运行主体，修正先前全部放入抽屉的规划；新建、编辑和补充信息仍用轻量容器。新查看页及其读取契约是目标设计，不代表当前产品已有路由。

项目概览当前[亮暗配对稿](generated/项目/设计总览.html#scene-2)按 P03 记录并等待审阅；旧 `bak1` 不变。

[项目分类完整设计](project-pages-design.md)定义查看后的操作容器与状态：项目信息/编辑项目为右侧抽屉，SDK/删除为居中对话框。当前图统一进入[设计总览](generated/项目/设计总览.html)；未出图的状态不能标记为视觉验收通过。

**项目分类审查：[UI 审查与补全](project-design-audit.md)。** 该记录对应当时 14 张稿和真实页面检查，确定 2 个主页面、3 类抽屉、2 类对话框及 40 项交互检查。后续使用[补充提示词](prompts/项目补充状态.md)，当前图片状态以[统一清单](generated/项目/生成清单.json)为准。

1. [产品原则](product-principles.md)：目标用户、产品边界、工作台原则和状态表达。
2. [信息架构](information-architecture.md)：导航、资源关系和端到端业务路径。
3. [设计系统](design-system.md)：色彩、字体、密度、组件、状态和响应式规则。
4. [页面规格](page-specifications.md)：项目、数据集、模型、Deployment、Workflow、集成和设置页面。
5. [2026-10-22 设计审查](design-review-2026-10-22.md)：旧图证据、文档冲突、已修正项与剩余验证边界。
6. [设计图生成准备](image-generation-plan.md)：统一母版、页面清单、样例数据、出图顺序和检查要求。
7. [完整页面内容规划](navigation-and-page-plan.md)：功能域、每页类别与内容；导航呈现以整体重设计方案为准。
8. [数据集完整管理设计](dataset-management-plan.md)：样本、标注查看、划分、质量检查、版本与来源、删除和外部标注边界。
9. [视觉工作流扩展设计](workflow-vision-ui-plan.md)：异常/瑕疵、连接器二维、3D/点云的用户流程、节点 UI、资源与结果查看器。
10. [设计覆盖与实施步骤](frontend-design-roadmap.md)：完整场景清单、出图顺序、代码步骤、依赖与验证门槛。
11. [后续页面规划](page-design-continuation-2026-10-23.md)：页面范围与能力边界；其中首批页面图已否决，布局方案需重新审查。

## 当前事实与目标设计

当前工作台使用 11 个平级入口，导航保持类似的简洁形式；本轮不擅自合并入口或增加项目选择栏。保留旧图中合理页面主体，右侧详情/配置按抽屉的关闭与展开状态设计。尚未实现的标准功能可以规划，不得标作当前功能。

异常检测、连接器计量和 3D/点云继续复用 Workflow Node App、Runtime、Trigger 与应用模式，通过通用组件、专业节点 UI 和对应扩展包提供能力；不增加独立行业业务系统。数据集标准管理单独补齐样本、标注审阅、划分、质量和版本来源，标注制作仍优先外部工具协作。

## Workflow 文档与版本管理（已实现）

[Workflow 文档导入、导出与统一载入器](workflow-document-import-export.md)：定义 `amvision.workflow-app-document.v1`、当前编辑内容导出、文件载入、目标身份处理和统一 Application/Template 载入路径；不包含 Runtime、Trigger、运行记录或二进制资源。

[Workflow 编辑器发布与历史版本载入](workflow-version-history.md)：复用导入/导出与统一载入器，提供 published/archived 分页列表，并把所选版本直接载入当前编辑画布；不建设历史专用只读画布、草稿备份或自动 Runtime 切版。

## 已实现

[Workflow Runtime 预览显示与应用模式](../../architecture/workflows/runtime-display.md)：只读监视和应用视图复用图片/JSON/表格/图库组件。应用模式自动呈现发布版 App Entry 的全部公开输入，显示区域随原 Workflow 发布，不建设独立页面设计器或界面版本体系。Runtime 观察在执行完成后交接结果，不提供逐节点进度或补造强制终止终态；编辑态的[Preview 执行](../../architecture/workflows/preview-execution.md)则由独立 Worker 逐节点推送。详细通信边界和验收结论在对应专题维护。

[Workflow 多节点复制](../../development/workflow-multi-node-copy.md)：Ctrl 框选、内部连线与完整节点组复制、整体粘贴及选择边界。稳定行为见[编辑器说明](../../architecture/workflows/editor.md)；本目录的[单节点复制文档](workflow-node-copy-paste.md)仅保留早期实现记录。

## 权限与启动页面（已实现）

[用户权限与启动页面设计](user-permissions.md)：管理员配置页面与操作，用户自行设置启动应用，复用原 App Mode；见[详细实施计划](../../development/user-access-implementation.md)。

## 旧设计图归档

`generated/bak1/` 保存本轮归档的全部 59 张旧 PNG，原有 8 个分类目录保持不变。`archive-manifest.json` 记录相对路径、字节数和 SHA-256，移动前后逐文件核对一致。原有 `90-archive/` 中已否决的图仍属于历史资料。

`generated/` 被 Git 忽略，图片和清单只保存在本机；本次操作不等同于远程备份。`bak1` 的合理页面设计作为修订基础，导航、顶部、少数错误字段及示例数据另行核对。后续新图按页面类型另建目录，不覆盖 `bak1`。版本库保存文字规范、中文提示词及审查结论。

`20261022-redesign-v2` 本轮两张生成图已否决，生成源图及仓库副本已删除，未生成暗色版。剩余提示词是误判记录，不能用作母版。

## 设计方向

- 专业、清晰、克制，适合长时间使用的工业视觉工作台。
- 使用稳定网格、明确分组和适当信息密度，不依赖大面积空白或过度卡片化。
- 状态、错误、来源和可恢复动作必须可见；装饰不能压过任务和图像结果。
- 优先支持桌面工作站、工控机、大图、长列表、局域网和离线部署。
- 小于 `1024px` 时优先保证查看、监控和紧急控制，不强求完整图编辑体验。

## 事实来源

- [平台总览](../../architecture/system-overview.md)
- [Web UI 架构](../../architecture/frontend/overview.md)
- [前端工程结构](../../architecture/frontend/structure.md)
- [Workflow 编辑器](../../architecture/workflows/editor.md)
- [模型支持矩阵](../../reference/models/support-matrix.md)
- [数据格式参考](../../reference/datasets/README.md)
- 当前 Vue Router、组件实现和浏览器测试

当当前事实与代码、OpenAPI 或运行时 Catalog 冲突时，先核对实现并修正文档。目标设计允许提出新能力，但必须标明规划状态、依赖和验证要求；不能以旧设计稿反向认定能力已存在。

- [本地 Workflow 标注接入与标注版本管理修订](local-model-deployment-design.md)：新规格、生命周期和图稿修订矩阵。
