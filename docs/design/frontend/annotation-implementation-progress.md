# 标注实现与验收进度

更新：2026-12-08（路线 1–5、SAM3.1 + LocateAnything-3B NF4 实机闭环及 Phase 12 收口）。依据当前 22 个基础场景、15 个自动标注场景、1 个版本场景，共 76 张亮暗设计图。本文件仅记录已编码并验证的实际范围，未完成项仍据实标注。

## 当前可运行范围

- 新增标注导航、独立路由、项目读取权限、标注操作权限及中英文文案。
- 数据集版本来源和图片 ZIP 来源通过现有 Task、Outbox、执行凭证与 dataset-workspace 消费者准备独立图片快照。
- 检测和单标签分类：草稿保存、乐观并发、审核提交、本人复核、不可变版本、恢复前快照和异步数据集发布。
- 检测画布复用 ImageViewer 视口，支持绘制、移动、缩放框、选择、改类、删除、撤销重做及自动保存。
- 版本发布支持审核子集和兼容完整来源；独立复制输出，后续草稿不回写发布结果。
- 新增增量迁移 `f3a8c2e7b901`，兼容初始化已通过当前 ORM 创建表的路径。

创建能力已全面开放全部 7 类标注类型：`detection`、`classification`、`obb`、`segmentation`、`semantic-segmentation`、`pose`、`anomaly`；外部交接支持 `detection`、`segmentation`、`pose`（COCO JSON）、`obb`（YOLO-OBB ZIP）与 `semantic-segmentation`（索引 PNG 掩膜 ZIP）；图片批次支持 ZIP 上传与视频后台抽帧生成（`POST /api/v1/annotations/video-batches`）；训练部署自动标注已支持 `detection`、`classification`、`segmentation`、`obb`、`pose`，通用 Workflow App 自动标注（含 SAM3.1 文本/交互分割、LocateAnything-3B CUDA NF4/CPU 与 `core.model.detection → core.input.detections-to-prompts → SAM3` 串联模板）与运行期设备/精度可视化均已接通；增量迁移链 `f3a8c2e7b901` -> `aa43f9271b0e` -> `104e9bc37ad2` -> `c489de714a2e` -> `d72f9a4b8103` 已完成 SQLite 升级与 SQLite/MySQL/PostgreSQL 方言编译验证（未连接外部 MySQL/PostgreSQL 实例）。

## 逐场景矩阵

| 场景 | 实现入口 | 当前状态 / 剩余工作 |
| --- | --- | --- |
| 01 工作台 | `/annotations` | 已使用共享 `ResourceTable` / `StatusBadge` / `EmptyState` 统一列表样式与语义色阶；搜索、状态和类型筛选、展开统计、继续标注、待复核入口及 `1024×768` 窄屏列宽适配已接通 |
| 02 新建作业 | `/annotations/new` | 三步向导、版本来源与规则已接通；版本分页、跨页选样、跨类型复用图片、数据集版本预填及返回入口已接通 |
| 03 样本网格 | `/annotations/:jobId` | 精简页头、紧凑 `.ann-stats-strip`、平铺筛选工具栏与 `.ann-selection-strip`；4 列自适应网格、`ResourceTable` 列表与记录、跨页选择、`?status=` 深链传递及批量复核已接通 |
| 04 检测编辑 | `/annotations/:jobId/samples/:sampleId` | 原图坐标绘制/移动/角点缩放/改类/删除、撤销重做、自动保存、十字线（`X`）、边界安全复制（`Ctrl+D`）、对象锁定与多选批量编辑、`Ctrl+Enter` 提交及筛选态连续切图已接通 |
| 05 分类编辑 | 同编辑器 | 单标签选择、清除、保存及数字键快捷切类已接通 |
| 06 复核 | `/annotations/:jobId/review` | 只读队列、退回原因、通过、`Ctrl+Enter` 快捷通过与自动进入下一待复核样本已接通 |
| 07 审核子集发布 | 版本页发布确认 | 已接通 `AnnotationPublishPage.vue` 多步确认、质量预检摘要联动与独立目录输出，并在实机通过真实训练/部署闭环验证 |
| 08 类别与规则 | 作业 rules 页签 | `AnnotationRulesPanel.vue` 已接通类别管理、颜色/排序、姿态骨架、精确关联影响预览与管理权限校验 |
| 09 多区域实例 | `InstanceSegmentationTools.vue` | 已接通多边形绘制/编辑/空洞、`X` 十字线与像素坐标、对象锁定编辑保护、`Ctrl+D` 包围盒整体平移安全复制及隐藏过滤 |
| 10 语义掩膜 | `SemanticMaskTools.vue` | 已接通 `uint16le-gzip-v1` 语义掩膜画笔/橡皮擦与实例转语义异步派生（`ConvertToSemanticDialog.vue`） |
| 11 OBB | 共享画布与对象属性 | 原图坐标绘制、角度输入、旋转手柄、移动、缩放、安全复制、锁定、审阅与发布往返已实现 |
| 12 关键点 | `PosePointList.vue` / `AnnotationCanvas.vue` | 关键点有序/自由点位标注、骨架显示、草稿、复核与发布往返已接通 |
| 13 异常 / 瑕疵 | `AnomalyTools.vue` | 正常/异常判定、区域多边形绘制与顶点编辑、`X` 十字线、锁定保护与边界安全复制已接通 |
| 14 交互辅助 | `AnnotationAssistPanel.vue` | 已接通点/框交互提示预测（必须由用户先手动启动通用 Workflow App）、运行期会话设备/精度状态显示与「前往应用」（`/workflows/apps`）跳转，并完成 SAM3.1 实机点选/框选闭环 |
| 15 部署自动标注 | `AutoAnnotationPanel.vue` | 已接通分类/检测/实例分割/OBB/关键点部署与 Workflow 两种来源；实机已完成真实训练部署 `trial -> compare -> batch -> bulk accept -> undo` 闭环 |
| 16 部分失败 | `AutoAnnotationRunPage.vue` | 已接通按样本执行记录、状态统计与重试未完成/失败样本 |
| 17 保存失败 / 断线 | 编辑器保存状态 | 失败不显示已保存、IndexedDB 本地副本、旧缓存迁移及离开保护已接通；存储故障和账号切换全场景验收待补 |
| 18 并发冲突 | 编辑器冲突处理 | 服务端 CAS、保留本地副本和重新读取已接通；基础内容、逐对象差异选择、显式合并和最新修订保存已补；完整规则迁移冲突交互待补 |
| 19 空态 | `/annotations` | 空态与错误状态分开，创建权限已接通 |
| 20 短屏 | 共享页面与编辑器布局 | 已完成 `1024×768` 目录/作业/版本列宽与网格断点收敛、`AnnotationVersionComparePage` 固定视口高度与 `useImageViewerViewport` rAF 节流防抖 |
| 21 图片 ZIP | 创建来源 | 受限上传、后台解压、方向归一化已接通；准备失败重试、取消和本次尝试文件清理已补；过期上传及硬退出孤立文件回收待补 |
| 22 完整来源发布 | 版本页发布确认 | 独立完整来源快照及发布逻辑已接通；完整来源专项测试及范围预览已补 |
| A01 两类来源 | `AutoAnnotationPanel.vue` | 已接通主动部署来源与通用 Workflow App 来源统一选择器及状态校对 |
| A02 文本分割 | `annotation_sam3_text_segment` | 模板、参数映射与契约已接通，并已在 RTX 3060 Laptop（`cpu/fp32` 与 `cuda:0/fp16`）完成 SAM3.1 真权重实机浏览器闭环 |
| A03 文本定位 | `locateanything_nodes` | 模板、`[0,1000]` 归一化坐标还原、`bitsandbytes` 4-bit NF4 四档自动选型与一键类别填充均已接通，并在 6 GB 显存实机完成真权重浏览器闭环 |
| A04 组合流程 | `annotation_locateanything_sam3_pipeline` / `annotation_deployment_sam3_pipeline` | LocateAnything → SAM3（双加载 `2.0 GiB` 让步并发）与 已部署检测 → SAM3（`core.input.detections-to-prompts`）组合模板与契约均已验证；前者已完成 6 GB 实机闭环 |
| A05 类别映射 | `AutoAnnotationPanel.vue` | 已接通来源标签到作业类别映射、未映射忽略与阈值配置 |
| A06 试跑对比 | `AutoAnnotationTrialCompareDialog.vue` | 已接通双试跑参数同屏对比，并修复 A/B 两侧标题对齐与舞台固定高度 |
| A07 运行进度 | `AutoAnnotationRunPage.vue` | 已接通进度条、计数与队列列宽防裁剪排版 |
| A08 候选审阅 | `AutoAnnotationReviewPage.vue` | 已接通逐样本候选叠加预览、采纳、拒绝、跳过与批量采纳 |
| A09 零结果 | `AutoAnnotationReviewPage.vue` | 已接通零候选显式保留，不自动写入 negative 标记 |
| A10 部署繁忙 | `auto_annotation` runner | 已接通并发冲突有界重试与 attempt 统计 |
| A11 来源切版 | 运行前置校验 | 已接通部署/Workflow 运行时 `revision` / `worker_epoch` 强校验 |
| A12 模板与历史 | `AutoAnnotationPanel.vue` / `records` | 已接通参数模板复用、应用记录与撤销记录展示 |
| A13 应用候选 | `AutoAnnotationReviewPage.vue` / `AutoAnnotationRunPage.vue` | 已接通批量写入草稿与按应用记录可审计撤销 |
| A14 应用未启动 | `AutoAnnotationPanel.vue` / `AnnotationAssistPanel.vue` | 运行时未就绪时明确拒绝并提示，不由标注模块隐式拉起 |
| A15 取消与继续 | `AutoAnnotationRunPage.vue` | 已接通取消运行与仅重跑未完成/失败样本 |
| V01 版本管理 | `AnnotationVersionsPanel.vue` / `AnnotationVersionComparePage.vue` | 已统一 `ResourceTable` + `StatusBadge` 与窄屏列宽，接通对比视口稳态渲染与实机 `v1`/`v2` 差异叠加 |

## 已执行验证

- 真实 SQLite、ObjectStore、Outbox、worker 测试覆盖来源准备、修订冲突、本人复核、编辑使审核失效、不可变版本、恢复前快照和固定版本发布。
- 浏览器在独立 `15631` 验收服务中完成工作台 → 样本 → 绘制框 → 自动保存 → 提交复核 → 只读复核通过；检查期间控制台没有错误。测试使用合成 COCO 样本，不作为设计照片一致性证明。
- 前端生产构建通过。自动保存失败与冲突、只读复核另有组件回归；迁移、路径身份、非法几何和项目读取权限另有单元测试。
- 新增后台验证合计 19 个不同用例通过（标注与数据集工作区 13 个、任务/Outbox 原子性 6 个）；补充批量复核后重新执行其中标注工作区与版本 3 个用例通过。编辑器组件 3 个用例通过，新增 Python 文件 Ruff 检查通过。
- 浏览器补验版本增删改统计、图像叠加、固定版本发布范围、修改划分使旧确认失效、帮助提示 Esc 关闭及批量复核；控制台没有错误。隔离服务均已正常关闭。
- 未在本机实际运行 MySQL / PostgreSQL，也未完成 76 张亮暗逐图截图和全部交互验收。

临时目录清理：自动审批拒绝了停止标记删除及本任务 `.tmp/annotation-*`、独立验收目录清理命令，返回原因为策略阻止。相关文件仍是临时产物，不作为交付资产；没有改用其他手段绕过拒绝。

## 后续顺序与未关闭风险

1. 完善边缘生命周期与多库实机验证：硬退出孤立图片批次文件自动回收、多账号切换 IndexedDB 恢复隔离复验、规则语义迁移与编辑并发冲突全场景核对，以及外接 MySQL / PostgreSQL 实机回归。
2. 补齐 P2 演进能力：基于已复核参考样本的试跑量化评估（Precision / Recall / IoU）、主动学习难例排序，以及基于 SAM3 视频传播节点的视频时间轴辅助标注闭环。
3. 核对扩展 Node Pack（`sam3_segment_nodes`、`locateanything_nodes`）及其可选依赖文件（`requirements.txt`）在不同发行 profile 中的离线随包说明与安装文档。
- 已完成路线 1–5 主体闭环，剩余为上述 P1 边缘生命周期与 P2 演进项。

P0/P1 主体闭环已可运行，上述未完成演进项、外接数据库实机验证及全量 76 张亮暗逐图视觉对比仍按实标注为待完成，不冒称为全量终验交付。

## 2026-12-04 本批变更

本批推进第 0 批契约统一、第 3 批编辑可靠性、第 4 批批量复核，以及通用 Workflow 前置条件。第 1 批图片批次与资源生命周期仍有缺口，不将任一完整批次登记为全部通过。

- 跳过保留对象，单独使用 skipped 状态；恢复处理清除旧审核，版本恢复保留跳过处置。
- 规则按实际类别引用失效；颜色和排列不影响审核。语义修改、版本恢复执行管理权限检查。
- 批量 submit/approve/return 使用每图修订和幂等回执；跨页选择最多 100 张，不把自动候选应用的部分成功规则混入人工批量复核。
- IndexedDB 恢复副本包含基础内容与修订，兼容旧 localStorage；显式对象合并，失败仍保留本地副本。修复首次读取失败显示已保存的问题。
- Workflow JSON 和 multipart 同步、异步入口增加可选版本/代次前置条件头，在生命周期锁内校验。现有公开输入字段不变，不增加 App 启停操作。
- 公开 API 和两个主规格统一 `/api/v1/annotations`，用户继续/重试失败项使用关联新运行；删除旧的模型前置实施顺序。

## 场景实施位置与验证入口

`J` 表示 `/api/v1/annotations/jobs/{job_id}`。前端组件均位于 `frontend/web-ui/src/modules/annotations`；带“拟”的条目尚未创建，不能作为可调用接口。
“部分”表示已有路径但没有完成该场景全部状态；“旧证据”只代表 2026-12-03 的部分验收，不能代替本批复验。

| 场景 | 组件 / 拟组件 | API / 拟 API | 验证入口 | 接口 | 状态可触发 | 亮暗核对 | 交互 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 01 | pages/AnnotationCatalogPage.vue | GET /annotations/jobs | 工作台筛选、空态和分页 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 02 | pages/AnnotationCreatePage.vue | POST /annotations/jobs | 来源准备、范围和权限 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 03 | pages/AnnotationJobPage.vue | GET J/samples；POST J/review | 样本筛选、跨页选择和批量 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 04 | pages/AnnotationEditorPage.vue；components/AnnotationCanvas.vue | GET J/samples/{id}；PUT J/samples/{id}/draft | 编辑器组件测试；原图坐标浏览器操作 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 05 | pages/AnnotationEditorPage.vue | PUT J/samples/{id}/draft | 单标签更换、清除和恢复 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 06 | pages/AnnotationEditorPage.vue；pages/AnnotationJobPage.vue | POST J/review；POST J/samples/{id}/review | test_annotation_editing_reliability.py；只读复核 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 07 | pages/AnnotationJobPage.vue | POST J/versions/{id}/publish | test_annotation_workspace.py；范围预览 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 08 | components/AnnotationRulesPanel.vue | POST J/rules?preview=true | test_annotation_editing_reliability.py、rules 抽屉、排序与姿态骨架展示 | 已接通 | 已接通 | Phase 8 核对 | 已接通 |
| 09 | components/InstanceSegmentationTools.vue | PUT J/samples/{id}/draft；COCO 掩膜资产 | test_annotation_instance_masks.py、InstanceSegmentationTools.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| 10 | components/SemanticMaskTools.vue | GET/PUT J/samples/{id}/semantic-mask | test_annotation_semantic_masks.py、SemanticMaskTools.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| 11 | AnnotationCanvas、oriented-box、AnnotationEditorPage | 草稿、复核、版本和发布 | test_annotation_workspace.py、oriented-box.test.ts、Edge 角度编辑 | 已接通 | 部分 | 1366×768 双主题，待完整核对 | 部分 |
| 12 | components/PosePointList.vue、AnnotationCanvas | 草稿、复核、版本和发布 | test_annotation_pose_roundtrip.py | 已接通 | 已接通 | 已接通 | 已接通 |
| 13 | components/AnomalyTools.vue | 草稿、复核、版本和发布 | test_annotation_anomaly_roundtrip.py | 已接通 | 已接通 | 已接通 | 已接通 |
| 14 | components/AnnotationAssistPanel.vue | GET J/assist-sources；POST J/samples/{id}/assist/predict | test_annotation_assist.py、AnnotationAssistPanel.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| 15 | components/AutoAnnotationPanel.vue | GET/POST J/auto-label-runs | test_auto_annotation_deployments.py、AutoAnnotationPanel.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| 16 | pages/AutoAnnotationRunPage.vue | GET J/auto-label-runs/{id}、retry | test_auto_annotation_deployments.py | 已接通 | 已接通 | 已接通 | 已接通 |
| 17 | pages/AnnotationEditorPage.vue；services/draft-recovery.ts | PUT J/samples/{id}/draft | 编辑器失败测试；IndexedDB、断线和恢复 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 18 | components/AnnotationConflictDialog.vue；services/draft-merge.ts | GET J/samples/{id}；PUT J/samples/{id}/draft | draft-merge.test.ts；双客户端 409 与合并 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 19 | pages/AnnotationCatalogPage.vue | GET /annotations/jobs | 空态和请求失败分离 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 20 | annotations.css、AnnotationCatalogPage.vue 等 | 对应真实页面 API | 1024×768 无横向滚动、待标注表头完整性 | 已接通 | 已接通 | Phase 8 核对 | 已接通 |
| 21 | pages/AnnotationCreatePage.vue | POST /annotations/image-batches；POST J/prepare | ZIP 校验、取消和失败重试 | 部分 | 部分 | 待本批完整核对 | 部分 |
| 22 | pages/AnnotationJobPage.vue | POST J/versions/{id}/publish | test_annotation_versions.py；完整来源和摘要 | 部分 | 部分 | 待本批完整核对 | 部分 |
| A01 | components/AutoAnnotationPanel.vue | GET J/auto-label-sources & workflow-sources | AutoAnnotationPanel.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| A02 | auto_annotation_workflows.py；`annotation_sam3_text_segment` | POST J/auto-label-runs | test_auto_annotation_workflows.py、test_annotation_phase9_custom_nodes.py | 已接通 | 已接通 | 模板与协议已验 | 已接通 |
| A03 | auto_annotation_workflows.py；`locateanything_nodes` | POST J/auto-label-runs | test_auto_annotation_workflows.py、test_annotation_phase9_custom_nodes.py | 已接通 | 已接通 | `[0,1000]` 还原与空分数已验 | 已接通 |
| A04 | auto_annotation_workflows.py；`annotation_locateanything_sam3_pipeline` | POST J/auto-label-runs | test_auto_annotation_workflows.py、test_annotation_phase9_custom_nodes.py | 已接通 | 已接通 | 模板与桥接已验 | 已接通 |
| A05 | components/AutoAnnotationPanel.vue | POST J/auto-label-runs | AutoAnnotationPanel.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| A06 | components/AutoAnnotationTrialCompareDialog.vue | GET J/auto-label-runs/{id}/compare/{other} | AutoAnnotationPanel.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| A07 | pages/AutoAnnotationRunPage.vue | GET J/auto-label-runs/{id} | test_auto_annotation_deployments.py | 已接通 | 已接通 | 已接通 | 已接通 |
| A08 | pages/AutoAnnotationReviewPage.vue | POST J/auto-label-runs/{id}/samples/{s}/decision | AutoAnnotationReviewPage.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| A09 | pages/AutoAnnotationReviewPage.vue | 零候选不自动置无目标 | AutoAnnotationReviewPage.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| A10 | workers & auto_annotation runner | bounded retry / attempt 计数 | test_auto_annotation_deployments.py | 已接通 | 已接通 | 已接通 | 已接通 |
| A11 | auto_annotations + workflow preconditions | runtime_revision / worker_epoch 严格校验 | test_auto_annotation_workflows.py | 已接通 | 已接通 | 已接通 | 已接通 |
| A12 | AutoAnnotationPanel + AnnotationJobPage 记录页 | /templates + /applications + /undo | test_auto_annotation_phase5.py | 已接通 | 已接通 | 已接通 | 已接通 |
| A13 | pages/AutoAnnotationReviewPage.vue | bulk-decision / applications/{id}/undo | AutoAnnotationReviewPage.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| A14 | AutoAnnotationPanel.vue、AnnotationAssistPanel.vue | 运行时未启动明确拒绝，不自动唤醒 | AutoAnnotationPanel.test.ts、AssistPanel.test.ts | 已接通 | 已接通 | 已接通 | 已接通 |
| A15 | pages/AutoAnnotationRunPage.vue | cancel + retry（failed/unfinished） | test_auto_annotation_deployments.py | 已接通 | 已接通 | 已接通 | 已接通 |
| V01 | pages/AnnotationJobPage.vue；pages/AnnotationVersionComparePage.vue | J/versions、restore、compare、publications | test_annotation_workspace.py；test_annotation_versions.py | 部分 | 部分 | 待本批完整核对 | 部分 |

## 2026-12-04 本批验证结果

- 后端最终组合回归 **38 项通过**：标注契约、独立来源与发布、规则影响、跳过恢复、批量提交/退回、权限、Workflow 前置条件、旧调用权限和 multipart、不可变 ObjectStore 发布。
- 前端类型检查与生产构建通过；标注组件和合并单元测试 **10 项通过**。构建仍有已有大型渲染 chunk 提示，不作为功能测试失败。
- 实际 Playwright + 本机 Edge 在隔离 `http://127.0.0.1:15641` 验证：两个已有对象跳过后刷新仍保留，恢复后队列更新为草稿；第二客户端修改使旧保存返回 409；IndexedDB 保留基础修订与内容，刷新后核对、显式选择并保存成功。
- 未处理恢复副本显示“待核对草稿”；关闭核对弹窗仅保留副本，绘制和保存入口暂停，重新核对后恢复编辑。修复浏览器验收发现的队列状态未同步问题。
- 验证 1366×768 亮/暗编辑器和冲突对话框，并核对 1920×1080 布局；无横向页面溢出、无框架错误覆盖层、无相关页面异常。预期 409 已作为冲突场景处理。使用合成小图，不作为真实照片和 76 张图稿逐张一致性证明。
- Browser 插件技能未提供，使用仓库 Playwright 与已安装 Edge；未安装额外浏览器依赖。截图保留在仓库外的当前验收位置。
- 组合回归曾暴露 Windows 不可变目录发布的 WinError 5；复用已有有界 rename 重试后，故障注入、并发相同内容发布、同步及异步 multipart 回归通过。未把单次重跑通过当作修复证据。
- 本批没有执行 MySQL/PostgreSQL 实机验证、全部 38 场景交互或任何 SAM3/LocateAnything 真实模型验收。默认创建能力继续仅开放检测和单标签分类。

验证命令：`python -m pytest` 运行上述相关测试文件（独立 `.tmp/annotation-verified-20261204`）；`npm run build`；`npm run test -- src/modules/annotations`；新增和修改的相关 Python 文件通过 Ruff。旧证据与本批证据分别记录，不累计重复用例。

本批进程与临时文件：15641 隔离服务正常退出，监听端口关闭；未发现本批测试 Python/Node 进程。清理前已校验所有目标位于仓库 `.tmp` 且只列举本轮目录，自动审批仍拒绝执行，原因 `blocked by policy`。本轮 `.tmp/annotation-*-20261204`、`.tmp/performance/annotation-implementation-20261204` 和两份构建日志尚未清理；未绕过限制。仓库外截图作为当前验收证据保留。

## 2026-12-04 工作台、受管批次与旋转框

- 场景 01、02、19 已在独立服务 15642 验证展开样本统计、准备状态筛选、无匹配结果、从跨类型来源选样，再以真实 POST 创建作业。浏览器收到 202，实际请求只包含选定样本且关闭复制原标注。跨两页保留勾选另有 Vue 组件回归。
- 新上传的图片包在迁移 aa43f9271b0e 的目录中记录摘要、归属和验证状态，向导支持复用。真实 worker 回归覆盖旧清单失败后重试、新批次上传、项目隔离、校验、ZIP 内容被替换后拒绝准备。硬退出暂存回收与作业删除仍需验收。
- 场景 11 已验证旋转框从作业准备、草稿、提交、通过、冻结、数据集发布到重新复制为待复核草稿，角度和局部矩形保真。补齐 PNG 先 verify、再用独立句柄解码的处理，验证了发布图片重新作为来源。
- SQLite 队列集成及契约/版本测试本组 11 项通过。前端含旋转角点和命中测试共 13 项通过。隔离服务 15643 的 Edge 在 1366×768 绘制旋转框，37.5° 数值修改返回 200，控制台无页面异常。已输出亮暗编辑器截图。本组使用合成图片，完整 38 场景和三种数据库的验收仍在进行。
15642、15643 两个隔离服务均已正常退出。浏览器另验证了数据集版本菜单预填来源与返回原版本，以及上传后重新选择已有图片批次。针对本轮已结束的测试输出执行限定目录的清理，自动审批以 blocked by policy 拒绝 Remove-Item，相关 .tmp 目录尚保留。

## 2026-12-04 Phase 7–9 实现与验收补充

- **Phase 7（外部 COCO 交接、生命周期加固与跨模块联动）**：挂载 5 组 `/jobs/{id}/handoffs...` 接口及 `AnnotationHandoffDrawer.vue`（限制 `detection`/`segmentation`/`pose` 与 500 样本/32 MiB 上限）；补充活跃 `handoff` 删作业保护与 `auto_annotation_applications` 清理、规则语义变更使待审自动标注候选持久失效为 `stale`、`cleanup-annotation-storage --confirm-cleanup` 维护命令、`/projects/{id}` `resource_counts.annotations` 计数（保留原有 `summary` 权限边界）及 `/tasks` 工作区跳转入口；前端新增与回归 22 组（116 项）及生产构建通过。
- **Phase 8（窄屏修正、规则抽屉与数据库方言门禁）**：修复 `1024×768` 下 `/annotations` 表头 `待标注 (i)` 省略号裁剪问题，补充 `AnnotationRulesPanel.vue` 类别排序、姿态骨架展示与旧候选失效提示；新增 `tests/test_annotation_dialect_compat.py`（Alembic 单 head 全量建表与 SQLite/MySQL/PostgreSQL 方言 DDL、窗口函数及行锁 SQL 编译通过）；同步更新 [标注 API 文档](../../api/annotations.md) 并完成 `1024×768` 亮色 / `1440×900` 暗色实机浏览器复核。
- **Phase 9（SAM3 复核、LocateAnything 独立节点包与 20 轮稳定性）**：完成独立 `custom_nodes/locateanything_nodes` 节点包（含 `load-checkpoint`、`text-locate`、`text-to-prompts`、`regions-to-prompts`），运行时零 `projectsrc` 依赖，严格将 `[0, 1000]` 归一化框还原为像素坐标并保留 `score=null`；在 `docs/examples/workflows/` 下落地 3 组可复用模板与应用定义（`annotation_sam3_text_segment`、`annotation_locateanything_text_locate`、`annotation_locateanything_sam3_pipeline`）并全部通过 `NodeCatalogRegistry` 校验与 `tests/test_all_node_contracts.py`；通过 20 轮 `WorkflowModelSessionManager` 会话与 20 轮真实子进程 `WorkflowAppRuntime` 手工 `start -> invoke -> stop` 稳定性及内存上界测试（停止态调用明确拒绝）。
- **未就地实测项如实说明**：本机 `data/files/models/pretrained/sam3/segmentation` 模型权重文件与 `manifest.json` 中声明的 `checkpoint_sha256` 不一致，因此原有 SAM3 真实权重冒烟 4 项报错（其余 23 项契约/负载测试通过）；LocateAnything 3B 实际权重需单独预置到本地 `data/files/models/pretrained/locateanything` 目录；MySQL 与 PostgreSQL 为 SQLAlchemy 方言编译验证，未连入外部实机数据库服务。

## 2026-12-07 阶段 A 全量实机验收与阶段 B（效率增强 / 质量预检 / 实例转语义）

- **阶段 A 实机浏览器与性能闭环（非 SAM3 真权重范围）**：在实机服务验证全 7 类标注任务（含 `4096×3072` + 221 目标高密画布缩放响应 `480–650 ms`、`classification`、`segmentation`、`semantic-segmentation`、`pose`、`anomaly`）、`AnnotationHandoffDrawer` 外部 COCO 导出与 `AnnotationVersionComparePage`（v1/v2 差异叠加），零 5xx/控制台报错、零禁用词，验证数据已清理；并同步优化 `AnnotationHandoffDrawer.vue` 历史操作列换行与 `AnnotationCatalogPage.vue` `类型`列宽度避免窄屏裁剪。
- **阶段 A SAM3 真实权重完整性排查**：核验本机 `data/files/models/pretrained/sam3/segmentation/default/checkpoints/sam3.1_multiplex.pt`（实测 SHA-256 为 `bc7c157e...`，`zipfile.testzip()` 报 `sam3.1_multiplex/data/1016` CRC-32 损坏），`manifest.json` 预期值正确未作改动；真机 SAM3 Workflow App 标注闭环及 4 条真权重冒烟测试待重新下载权重替换后复测。
- **阶段 B1（画布效率增强）**：`AnnotationCanvas.vue`、`EditorToolRail.vue`、`EditorRightPanel.vue` 与 `AnnotationEditorPage.vue` 新增十字辅助线（快捷键 `X` + 光标像素坐标显示）、`Ctrl+D` 原图边界安全偏移复制、每对象会话级锁定与属性禁用保护、矩形框/旋转框多选批量改类与批量删除（自动跳过锁定对象），以及 `?object=` 深链预选；`AnnotationEditorPage.test.ts` 12 项全通过。
- **阶段 B2（作业级质量预检报告）**：新增 `backend/service/domain/annotation_quality.py` 与 `POST /api/v1/annotations/jobs/{job_id}/quality-check`，支持类别分布统计、阻断项检查（失效类别、越界几何、缺区/缺掩膜）与告警检查（同类高 IoU 重叠框含 OBB、极小目标、零样本类别等）；前端新增 `AnnotationQualityDrawer.vue` 并挂载于 `AnnotationJobPage.vue` 与 `AnnotationPublishPage.vue` Step 1，支持点击「前往定位」直达目标对象。
- **阶段 B3（实例分割转语义分割）**：新增 `POST /api/v1/annotations/jobs/{job_id}/convert-to-semantic` 及异步后台任务 `convert_to_semantic`（`backend/workers/datasets/annotation_conversion.py`），按类别优先级确定性栅格化为 `uint16le-gzip-v1` 掩膜并独立拷贝原图、保持衍生样本为草稿/未标注状态；前端新增 `ConvertToSemanticDialog.vue` 支持优先级排序与版本/范围选择，全量端到端与实机浏览器复核（`1024×768` 亮色 / `1440×900` 暗色）均已通过，后端回归 37/37 与前端 14 文件 37/37 及 `vite build` / `ruff check` 均通过。


## 2026-12-07 路线 1 实机飞轮闭环、布局样式统一与路线 2（P1.5 高频体验打磨）

- **路线 1（实机 MLOps 飞轮闭环并保留演示资产 `demo-det-*`）**：在当前运行服务（`127.0.0.1:5600` / `5601`）完成 `demo-det-job`（`ann-46dea0ccdd7b56e48c7f8b38d14222ed`，批次 `262cb53ffd2d4aa7b59ff6b43430e867`）实机全链路：`v1`（`av-e1cc6f998259482cbb173f6a8bc417f8`）→ `demo-det-ds`（`dataset-version-bb5ec0cae6b144558b925e5c68037607`）→ COCO 导出（`dataset-export-ece229ae56e2`）→ CPU 真实 YOLOv8n 2-epoch 训练（`task-d99f6b5cd608` / `demo-det-yolov8n`，输出 `model-version-c9e22d600ba9`）→ 异步部署启动（`deployment-instance-9d3b366986604f2caccfe2798d16b997` / `demo-det-deploy`）→ 试跑 A/B（`auto-74a8d70286cf5401b34a9c425bff0fc2` / `auto-7221fa86d4145a8480cc3858400d881f`）→ 批量生成（`auto-1dedab7fa45151aab07c44c101c2000e`）→ 浏览器批量采纳与逐记录撤销（3 条未标注样本 `sample-7..9` 完整保留供后续演示），并追加批准 `demo_sample_07.png` 生成 `v2` 快照（`av-ee77fcf6d4424fb7865cab032978c4b7`）。
- **标注界面布局与语义对齐**：`AnnotationCatalogPage.vue`、`AnnotationJobPage.vue`、`AnnotationVersionsPanel.vue` 与 `EditorSampleQueue.vue` 统一接入共享 `<ResourceTable>`、`<StatusBadge>` 与语义色阶 token（`annotations.css`）；作业详情页收敛为单行页头（`刷新` + 主操作 + `ResourceMenu`）、`.ann-stats-strip`、平铺筛选条与 `.ann-selection-strip`，修复 4:3 样本卡片垂直折叠、`1024×768` 目录/版本表裁剪、`auto-label` 状态换行与 A/B 对比对话框双侧垂直对齐。
- **路线 2（P1.5 高频体验与画布统一）**：`AnnotationEditorPage.vue` 接入 `?status=` 筛选队列连续切图（`ArrowLeft`/`ArrowRight` 与顶部/底部按钮按筛选序号推进并跨页定位）、`Ctrl/Cmd+Enter` 快捷键提交/通过复核、多边形/孔洞整体包围盒平移安全复制；`InstanceSegmentationTools.vue` 与 `AnomalyTools.vue` 对齐十字线（`X` 键 + 光标像素坐标）、`aria-pressed` 同步、锁定编辑防护、安全复制与隐藏过滤；`useImageViewerViewport.ts` 与 `AnnotationVersionComparePage.vue` 增加 rAF + `0.5px` `ResizeObserver` 节流与固定对比视口高度。
- **验证与构建结果**：Vitest（`src/modules/annotations` 与 `useImageViewerViewport.test.ts`）最新 **16 文件 / 43 用例全部通过**（`0` 失败、`0` 跳过）；`vue-tsc --noEmit && vite build` 生产构建通过（退出码 `0`）；浏览器子代理在 `http://127.0.0.1:5601` 实机核对 `1024×768` 亮色与 `1440×900` 暗色双主题（工作台列宽与右侧操作按钮零裁剪、网格 3/4 列 4:3 正常显示、筛选编辑器 `1 / 3` ↔ `2 / 3` 与 `X` 键 `aria-pressed` 切换、`v1`/`v2` 对比视图及 A/B 对比对话框对齐），全程 `0` HUD 控制台报错与 `0` HTTP `>= 400`。

## 2026-12-07 路线 3（视频抽帧入标注 + 扩展 OBB / 语义分割外部交接）

- **3A（视频抽帧生成受管图片批次）**：新增 `backend/contracts/annotation_video.py`、`backend/service/application/annotation_video_batches.py`、`backend/workers/datasets/annotation_video_extract.py` 及 `/api/v1/annotations/video-batches` 异步接口，支持 `.mp4`/`.avi`/`.mov`/`.mkv`/`.webm` 按帧间隔或目标 FPS 抽取、起止时间窗截取、最大抽帧数（默认 `300`，硬上限 `2000`）、可选近似帧去重（默认开启）与 JPG/PNG 编码直接生成标准 `AnnotationImageBatchRecord` 并自动清理暂存视频；[AnnotationCreatePage.vue](AnnotationCreatePage.vue) 新增「从视频抽帧」步骤一入口与实时进度条。
- **3B（扩展外部交接格式）**：在 [annotation_handoff.py](../../../backend/contracts/annotation_handoff.py)、[annotation_handoff.py](../../../backend/workers/datasets/annotation_handoff.py)、[annotation_handoff.py](../../../backend/service/application/annotation_handoff.py)、`AnnotationJobPage.vue` 与 `AnnotationHandoffDrawer.vue` 中新增 `obb`（YOLO-OBB ZIP：`images/` + `labels/*.txt` 归一化 8 角点 + `classes.txt`）与 `semantic-segmentation`（索引 PNG 掩膜 ZIP：`images/` + 8/16 位索引 PNG `masks/*.png` + `palette.json` + `annotation-handoff.json`）的异步导出、安全受限 ZIP 解包校验、对象或像素级差异预览及 CAS 草稿写入。
- **验证结果**：后端 `pytest` 专项回归（`tests/test_annotation_video_batches.py`、`tests/test_annotation_handoff_extended.py`、`tests/test_annotation_phase7.py`、`tests/test_annotation_workspace.py`、`tests/test_annotation_semantic_masks.py`）**13 项全通过**，相关新增与修改 Python 文件 `ruff check` 全通过；前端 `src/modules/annotations` **15 文件 / 43 用例全通过**、`vue-tsc --noEmit && vite build` 通过；实机浏览器（`http://127.0.0.1:5601`）完成 `sample_line.mp4` 抽帧 7 帧（跳重 1 帧）并创建 7 样本检测作业、`obb_return.zip`（2 样本写入草稿）及 `semantic_return.zip`（38 px / 0.79% 写入草稿）端到端闭环，全程 `0` HUD 控制台报错与 `0` HTTP `>= 400`，临时验收作业均已清理。

## 2026-12-08 路线 4（阶段 4A + 4B：SAM3.1 真权重闭环与实机基线）

- **4A（SAM3.1 真权重核验、交互式辅助模板与真权重回归）**：核验 `data/files/models/pretrained/sam3/segmentation/default/checkpoints/sam3.1_multiplex.pt`（`3.26 GiB`，SHA-256 `0567debeec80ba4ac6369540c6c248025283cb3ff2b92827509e57e2b3541cb6` 与 `manifest.json` 完全一致）；新增 [annotation_sam3_interactive_assist.template.json](../../../docs/examples/workflows/annotation_sam3_interactive_assist.template.json) 与 [annotation_sam3_interactive_assist.application.json](../../../docs/examples/workflows/annotation_sam3_interactive_assist.application.json) 并纳入 [test_annotation_phase9_custom_nodes.py](../../../tests/test_annotation_phase9_custom_nodes.py) 校验；修复 [test_yoloe_sam3_workflow_app_runtime_smoke.py](../../../tests/integration/test_yoloe_sam3_workflow_app_runtime_smoke.py) 中 `image-ref.v1` 缺少 `transport_kind: "storage"` 与不可变对象写入问题；全量运行契约/节点测试 `28` 项、SAM3 真权重节点/运行时测试 `25` 项及 `sam3_semantic_workflow_app_runtime_controlled_enable_smoke` `1` 项全部通过。
- **4B（实机暴露缺陷修复与两路浏览器端到端闭环）**：修复自动标注与交互辅助向 Workflow 传递 `text.v1` / `value.v1` / `text-prompts.v1` 时缺少标准信封包装的问题（新增 `encode_workflow_text_input_binding`，同步更新 [auto_annotation_workflows.py](../../../backend/service/application/auto_annotation_workflows.py)、[auto_annotation_worker.py](../../../backend/workers/datasets/auto_annotation_worker.py) 与 [annotation_assist.py](../../../backend/service/application/annotation_assist.py)），并修复 `QueueBackedWorkflowAutoAnnotationClient` 以 `code=` 构造异常子类导致超时/冲突报错崩溃的问题（默认客户端超时调整为 `300s`，补充 [test_auto_annotation_workflows.py](../../../tests/test_auto_annotation_workflows.py) 回归，`5/5` 通过）。
- **实机性能与显存基线（NVIDIA GeForce RTX 3060 Laptop GPU, 6144 MiB）**：
  - **流程 1（SAM3 文本分割 `SAM3 Verify Text Seg App`）**：`cuda:0/fp16` 冷启动+预热 `42.2s`（加载 `14.46s` + 预热 `5.36s`），显存增量 `+2111 MiB`（`2870 → 4981 MiB`）；在 6 GB 显存笔记本开启桌面与浏览器时剩余显存仅 `737–1014 MiB`，2 提示词语义前向会触发 Windows WDDM 共享内存换页阻塞；切换 `cpu/fp32` 后冷启动+预热 `157.8s`（加载 `24.93s` + 预热 `132.86s`），单图（`640×480`、`prompts="metal part, circle"`）耗时 `82436 ms`（`~82.4s`），检出 `2` 个目标（`metal part` `98.7%`、`circle` `99.8%`），浏览器完成审阅、采纳（`r13`）与撤销（`r14` 回退至 `0` 草稿），停机后 A14 拒绝返回 `409` 且不自动拉起。
  - **流程 2（SAM3 交互点选/框选辅助 `SAM3 Verify Interactive Assist App`）**：`cuda:0/fp16` 冷启动+预热 `25.59s`，显存增量 `+1238 MiB`（`2692 → 3930 MiB`，余 `2065 MiB`）；浏览器在编辑器内完成框选预测（`615 ms`，`0.9761`）、正向点选（`303 ms`，`0.9828`）与负向点选细化（`350 ms`，`0.9854`）、采纳写入草稿并刷新持久化验证；停机释放显存 `1609 MiB`（`4189 → 2580 MiB`），停机后 `assist/predict` 返回 `409`（`assist_source_not_ready`）且不自动拉起。两路实机验收全程 `0` 控制台错误、`0` HTTP `>= 400`，临时 `sam3-verify-*` 资产已清理，`demo-det-*` 演示资产完整保留。
- **阶段 4C/4D 阻塞说明**：当前 `data/files/models/pretrained/locateanything/detection/default/checkpoints/` 目录为空（`sam3/segmentation/default/checkpoints/` 内仅含 `sam3.1_multiplex.pt`），待 LocateAnything 3B 实际权重到位后立即推进 4C（节点运行时适配与真权重测试）与 4D（LocateAnything 文本定位及 LocateAnything+SAM3 串联实机闭环）。

## 2026-12-08 路线 4（阶段 4C + 4D：LocateAnything 3B 适配与串联实机闭环）

- **4C（LocateAnything-3B 本地权重接入、`transformers 5.x` 兼容适配与真权重测试）**：
  - 在 `data/files/models/pretrained/locateanything/detection/default/manifest.json` 登记 `locateanything/default`（原生 `bf16`、约 `7.66 GB` 分片 `safetensors`，推荐 CUDA 显存 `>= 10 GiB`），并更新 [manifest.json](../../../custom_nodes/locateanything_nodes/manifest.json) 节点超时上限至 `300s`。
  - 适配 [workflow_session.py](../../../custom_nodes/locateanything_nodes/backend/runtime/workflow_session.py)：当空闲显存 `< 8.5 GiB` 时 `device="auto"` 自动回退到 `cpu / bf16`（常驻约 `7.7 GB` 系统内存）；按作用域临时占位未安装的可选训练/视频依赖（`peft`、`lmdb`、`decord`）；强制以 PyTorch `sdpa` 替代 `magi_attention`/`flash_attn`；兼容 `transformers 5.24.1`（`_check_and_adjust_attn_implementation(..., **kwargs)`、`rope_theta` 回退、`_tied_weights_keys`、`all_tied_weights_keys`、legacy `DynamicCache` 适配，以及 `from_pretrained` 后重建非持久化 `Qwen2RotaryEmbedding` RoPE 缓存 `inv_freq`/`cos_cached`/`sin_cached`）；推理统一使用 `LocateAnythingProcessor.py_apply_chat_template` / `process_vision_info` 与官方采样参数（`temperature=0.7`、`do_sample=True`、`top_p=0.9`、`repetition_penalty=1.1`），避免 greedy MTP 重复框死循环并正常以 `<|im_end|>` 收敛。
  - 完善 [parser.py](../../../custom_nodes/locateanything_nodes/backend/parser.py)：顺序扫描 `<ref>`、`<box>none</box>` 与连续多个 `<box><x1><y1><x2><y2></box>`（避免单类空框屏蔽同类或他类有效框），增加唯一子串类别匹配（如 `<ref>orange</ref>` 映射 `"orange circle"`）与同类高度重叠框去重（`IoU >= 0.90`），严格保持 `score=null`。
  - 验证 [test_all_node_contracts.py](../../../tests/test_all_node_contracts.py)、[test_annotation_phase9_custom_nodes.py](../../../tests/test_annotation_phase9_custom_nodes.py) 与新增真权重测试 [test_locateanything_real_weight.py](../../../tests/test_locateanything_real_weight.py) 合计 **9 项全部通过**（`IoU >= 0.70`，`score is None`）。
- **4D（两路实机浏览器端到端闭环与基线，RTX 3060 Laptop 6144 MiB + 40 GB RAM）**：
  - **流程 3（LocateAnything 文本定位 `LocateAnything Verify Text Locate App`）**：`auto` 自动选型为 `cpu / bf16`，冷启动+预热 `47.54s`；浏览器在 `la-verify-det-job`（`detection`）对 `part_01.png`（`640×480`、`prompts="rectangle, orange circle"`）试跑耗时 `216858 ms`，检出 `2` 个像素框（`rectangle`: `[89.6, 120.0, 202.88, 221.76]`、`orange circle`: `[394.88, 173.76, 151.04, 151.68]`），`score=null` 页面显示「未提供分数」且无异常；完成采纳（`r0 → r1`）与撤销（`r1 → r2` 回退至 `0` 草稿）；停机后 A14 拒绝返回 `409` 且保持 `stopped`。
  - **流程 4（LocateAnything + SAM3 串联分割 `LocateAnything + SAM3 Verify Pipeline App`）**：同一运行时并行加载双会话（`load_locateanything` 在 `cpu / bf16` + `load_sam3` 交互分支在 `cuda:0 / fp16`，SAM3 加载 `39.4s` + 预热 `9.0s`），总冷启动+预热 `77.01s`，显存增量 `+1269 MiB`（`3090 → 4359 MiB`，余 `1636 MiB`）；浏览器选中 `regions` 输出绑定对 `part_01.png` 试跑耗时 `227297 ms`，由 LocateAnything 定位框驱动 SAM3 产出 `2` 条高精度多边形掩膜（`rectangle` 11 顶点 / `0.9917`、`orange circle` 34 顶点 / `0.9921`）；完成采纳（`r0 → r1`）与撤销（`r1 → r2` 回退至 `0` 草稿）；停机释放显存 `1327 MiB`（`4417 → 3090 MiB`），A14 拒绝返回 `409` 且保持 `stopped`。两路实机验收全程 `0` 控制台报错、`0` HTTP `>= 400`，临时 `la-verify-*` 资产已清理，`demo-det-*` 演示资产保留完好；独立 6 GB 显存笔记本推荐 LocateAnything-3B 走 `cpu / bf16` 并与 SAM3 `cuda:0 / fp16` 交互分支混部串联，或于 `>= 10 GiB` 显存显卡以 CUDA `bf16` 运行。

## 2026-12-08 LocateAnything-3B `bitsandbytes` 4-bit（NF4）小显存适配（Q1 → Q2 → Q3）

- **Q1（节点扩展包依赖安装与真权重分层基准）**：
  - 在 `amvision` 环境中安装节点扩展可选依赖 `accelerate==1.16.0` 与 `bitsandbytes==0.50.2`，保持核心环境 `torch==2.12.1+cu126`、`torchvision==0.27.1+cu126`、`transformers==5.24.1` 不变。
  - 实测 LocateAnything-3B safetensors 权重规模（总计 `3830.67M` 参数 / `7.135 GiB`，去重后 `3517.98M` / `6.553 GiB`；其中 `llm_layers_linear 2774.53M`、`vision_linear 411.07M`、`mlp1 13.64M`），并在 RTX 3060 Laptop 6 GB 上完成 NF4 真权重探测：
    - Tier B（`nf4-full`，仅跳过 `["mlp1", "lm_head"]`，连同 MoonViT 线性层一起 4-bit 量化）：加载 `35.22s`，生成推理 `5.555s`（`28` tokens、`7` forward steps、prefill `3.9093s`），`torch_alloc_after_load=2788.1 MiB`，`torch_peak=3682.7 MiB`，`rect_iou=0.982`、`circle_iou=0.9561`。
    - Tier A（`nf4-llm-only`，跳过 `["vision_model", "mlp1", "lm_head"]`，保留视觉满精度）：加载 `16.33s`，推理 `2.268s`（`28` tokens、`7` steps、prefill `1.4842s`），`torch_alloc_after_load=3378.6 MiB`，`torch_peak=4273.2 MiB`，`rect_iou=0.9749`、`circle_iou=0.9561`。
- **Q2（四档显存自动选型、双加载让步与节点运行时改造）**：
  - 依赖边界收敛至 [custom_nodes/locateanything_nodes/requirements.txt](../../../custom_nodes/locateanything_nodes/requirements.txt)（`accelerate>=1.1.0`、`bitsandbytes>=0.46.1`），核心 [requirements.txt](../../../requirements.txt) 保持不变。
  - 更新 [workflow catalog](../../../custom_nodes/locateanything_nodes/workflow/catalog.json)：`precision` 增加 `"nf4"`，新增 `quantize_vision` 参数（`["auto", "never", "always"]`，默认 `"auto"`）。
  - [WorkflowModelSessionManager](../../../backend/service/application/workflows/model_sessions/manager.py) 新增 `get_preparing_loader_count()` 统计同周期并行准备的 loader 数；[LocateAnything 运行时](../../../custom_nodes/locateanything_nodes/backend/runtime/workflow_session.py) 按每个兄弟 loader 预留 `2.0 GiB` 计算 `effective_free`，执行四档自动选型：`>= 8.5 GiB` 选 CUDA `bf16/fp16`；`4.5–8.5 GiB` 选 `nf4-llm-only`；`2.8–4.5 GiB` 选 `nf4-full`；`< 2.8 GiB` 或缺少 `bitsandbytes`/`accelerate` 时回退 `cpu / bf16`。同时处理 `transformers 5.24.1` 与 NF4 兼容细节（补齐 `_tp_plan` / `_ep_plan`、改用 `device_map` 避免 `.to()`、显式传入 compute dtype 与重建 RoPE 缓存）。
  - 单元与真权重集成测试通过：`tests/test_workflow_model_session_manager.py`、`tests/test_all_node_contracts.py`、`tests/test_annotation_phase9_custom_nodes.py`（含 `test_locateanything_vram_tiering_and_nf4_selection`）与 `tests/test_locateanything_real_weight.py`（CPU `bf16` + CUDA `nf4` 真权重实测 `infer_ms=1240.721`、`regions=2`）共 `25 passed in 209.00s`。
- **Q3（RTX 3060 Laptop 6 GB 实机与浏览器闭环验收）**：
  - **流程 3（独立文本定位 `LocateAnything Verify Text Locate App`）**：自动选型解析为 `cuda:0 / nf4` 并通过 `text-locate` 预热，冷启动+预热耗时 **`25.7s`**（对比 CPU `bf16` 基线 `47.54s`），显存增量 `+4385 MiB`（`1183 → 5568 MiB`，余 `427 MiB`）；浏览器单图（`part_01.png`、`640×480`、`prompts="rectangle, orange circle"`）试跑耗时 **`13797 ms`**（对比 CPU `bf16` 的 `216858 ms` 提速约 `15.7x`），检出 `2` 个精准像素框且 `score=null` 正常显示「未提供分数」，完成采纳（`r0 → r1`）与撤销（`r1 → r2`），全程 `0` 控制台报错、`0` HTTP `>= 400`；停机释放显存 `4368 MiB`（`5659 → 1291 MiB`），A14 拦截返回 `409`。
  - **流程 4（双加载串联 `LocateAnything + SAM3 Verify Pipeline App`）**：并行启动 `load_locateanything`（`cuda:0 / nf4`，`warmup="passed"`）与 `load_sam3` 交互分支（`cuda:0 / fp16`，加载 `29.47s` + 预热 `6.84s`），`ready_session_count=2`，总冷启动+预热 **`54.79s`**（对比 CPU 混部基线 `77.01s`），显存增量 `+4156 MiB`（`1292 → 5448 MiB`，余 `547 MiB`）且无 OOM；停机释放显存 `4169 MiB`（`5458 → 1289 MiB`），A14 返回 `409`；临时 `la-verify-*` 验证资产已清理。

## 2026-12-08 路线 5（5A 自动标注可观测与提效 + 5B 检测→SAM3 桥接 + 5C 资产扫描与收口）

- **5A（`/auto-label` 与编辑侧栏运行时可观测、一键填充提示与映射、应用页路由修正）**：
  - [WorkflowModelSessionManager](../../../backend/service/application/workflows/model_sessions/manager.py) 在 lease 存在 `quantization_mode` 元数据时将其透出至 `build_health_summary`；新增 `summarize_runtime_model_sessions` 并在 [auto_annotation_workflows.py](../../../backend/service/application/auto_annotation_workflows.py) 与 [annotation_assist.py](../../../backend/service/application/annotation_assist.py) 中向下游返回脱敏 `model_sessions`（含 `device`、`precision`、`quantization_mode`、`state`、`capabilities`）。
  - [auto-annotation.service.ts](../../../frontend/web-ui/src/modules/annotations/services/auto-annotation.service.ts)、[AutoAnnotationPanel.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationPanel.vue) 与 [AnnotationAssistPanel.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationAssistPanel.vue) 展示模型会话设备/精度徽章（如 `locateanything · cuda:0 / nf4-full`、`sam3 · cuda:0 / fp16`）及 CPU 回退耗时提示；新增「从作业类别填充提示与映射」一键操作，并修正 `AnnotationAssistPanel` 的 `goApplications()` 跳转目标为 `/workflows/apps`（原 `/applications` 404）。
- **5B（已部署检测模型 → SAM3 核心桥接节点与标准流程模板）**：
  - 新增核心节点 [detections_to_prompts.py](../../../backend/nodes/core_nodes/input/prompt/detections_to_prompts.py)（`core.input.detections-to-prompts`），支持 `min_score`、`max_prompts`、`include_class_names` 与 `prompt_id_prefix` 过滤转换，并兼容空检测结果输出（保留 `source_image`）。
  - 在 `docs/examples/workflows/` 下新增 [annotation_deployment_sam3_pipeline.template.json](../../examples/workflows/annotation_deployment_sam3_pipeline.template.json) 与 [application](../../examples/workflows/annotation_deployment_sam3_pipeline.application.json)，并在 [examples README](../../examples/workflows/README.md) 中登记自动标注示例条目。
- **5C（LocateAnything 预训练分片校验与进度收口）**：
  - 扩展 [extension_pretrained_manifests.py](../../../backend/maintenance/extension_pretrained_manifests.py) 的 `_sync_locateanything_manifests()`：扫描 `locateanything/detection/<variant>/checkpoints/`，校验 `config.json`、`model.safetensors.index.json` 全部引用分片存在性与字节统计并重生成 `manifest.json`（缺失分片时跳过写入并记录告警）。
- **验证与构建结果**：
  - 后端 `pytest`（`test_workflow_model_session_manager.py`、`test_all_node_contracts.py`、`test_auto_annotation_workflows.py`、`test_annotation_assist.py`、`test_annotation_phase9_custom_nodes.py`、`test_extension_pretrained_manifests.py`）**`33 passed in 127.49s`（`0` 失败、`0` 跳过）**；新增模块与测试文件（`detections_to_prompts.py`、`test_annotation_phase9_custom_nodes.py`、`test_extension_pretrained_manifests.py`）`ruff check` 零新增告警（其他既有文件仅存原历史未改动行的 import 顺序/风格提示）。
  - 前端 `npx vitest run src/modules/annotations` **`15 文件 / 44 用例全部通过`**（耗时 `16.99s`）；`vue-tsc --noEmit && vite build` 生产构建通过（`6.53s`）。
  - 实机浏览器（`http://127.0.0.1:5601`，`demo-det-job`）验证 `/auto-label`「从作业类别填充提示与映射」将 `request_json` 填为 `"part, defect"` 且映射表生成 `part → part` / `defect → defect`；验证编辑器右侧 `AI 辅助` 点击「前往应用」正常跳转至 `/workflows/apps`（加载 18 条 Workflow 应用列表），全程 `0` 控制台错误、`0` HTTP `>= 400`。

## 2026-12-08 路线 6（6A 原生控件清理与平台样式统一 + 6B 自动标注工作台重构）

- **6A（原生控件清理与平台公共原语统一）**：
  - 新增平台风格自定义控件 [AnnotationRangeSlider.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationRangeSlider.vue)（品牌渐变轨道与自定义滑块，替代原生蓝条 `<input type="range">`）与 [AnnotationColorPicker.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationColorPicker.vue)（色块触发器 + 10 预设色板 + `Teleport` 至 `body` 的 `fixed` 弹层定位与自定义吸色器回退，避免嵌套在 `ResourceTable` 滚动容器内被裁剪）。
  - 统一 [AnomalyTools.vue](../../../frontend/web-ui/src/modules/annotations/components/AnomalyTools.vue)、[InstanceSegmentationTools.vue](../../../frontend/web-ui/src/modules/annotations/components/InstanceSegmentationTools.vue)、[SemanticMaskTools.vue](../../../frontend/web-ui/src/modules/annotations/components/SemanticMaskTools.vue)、[AnnotationRulesPanel.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationRulesPanel.vue)、[AnnotationCreatePage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationCreatePage.vue)、[AnnotationHandoffDrawer.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationHandoffDrawer.vue)、[AnnotationJobPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationJobPage.vue)、[AnnotationVersionsPanel.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationVersionsPanel.vue)、[AnnotationPublishPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationPublishPage.vue)、[AnnotationAssistPanel.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationAssistPanel.vue) 及 [annotations.css](../../../frontend/web-ui/src/modules/annotations/annotations.css) 的原生表格、报错框、空态、状态胶囊、数字输入框 spin 按钮与 `.field` 表单高度（`40px`），统一接入 `ResourceTable`、`StatusBadge`、`InlineError`、`InlineMessage`（`#actions` 插槽）、`EmptyState` 与 `WizardFooter`。
- **6B（自动标注工作台模块化重构及运行/审阅/对比页面样式对齐）**：
  - 将原千行级 `AutoAnnotationPanel.vue` 拆分为 [AutoAnnotationTargetBar.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationTargetBar.vue)（`TabList variant="soft"` 来源切换、目标实例选择与状态徽章、配置模板栏）、[AutoAnnotationMappingSection.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationMappingSection.vue)（提示词输入、一键填充与映射 `<ResourceTable>`）、[AutoAnnotationHistoryTable.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationHistoryTable.vue)（`<ResourceTable>` + `<StatusBadge with-dot>` + `<TaskProgress compact>` + `<EmptyState>`）及重组后的 [AutoAnnotationPanel.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationPanel.vue)（目标栏 + 左右双栏工作区 `.ann-auto-workbench` + `<WizardFooter>`）。
  - 对齐 [AutoAnnotationRunPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AutoAnnotationRunPage.vue)（补齐 `annotations.css` 导入、`<ResourceTable>`、`<StatusBadge>`、`<InlineMessage>`、`序号 72px / 状态 112px` 列宽）、[AutoAnnotationReviewPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AutoAnnotationReviewPage.vue)、[AutoAnnotationTrialCompareDialog.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationTrialCompareDialog.vue) 与 [AnnotationCatalogPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationCatalogPage.vue) 抽屉/弹窗表单（`.field`、`max-width: 1200px` 紧凑列宽 `.col-progress: 68px`）。
- **验证与实机双主题巡检结果（末次编辑后）**：
  - 新增单元测试 [AnnotationControls.test.ts](../../../frontend/web-ui/src/modules/annotations/components/AnnotationControls.test.ts)，运行 `npx vitest run src/modules/annotations`：**`16 文件 / 47 用例全部通过`**（耗时 `12.88s`，`0` 失败、`0` 跳过）。
  - 运行 `npm run build`（`vue-tsc --noEmit && vite build`）：**零 TypeScript/构建报错退出码 `0`**（`✓ built in 6.24s`）。
  - 实机浏览器（`http://127.0.0.1:5601`）在 `1024×768` 浅色主题与 `1440×900` 深色主题下完成 5 条核心路由只读巡检（`/annotations`、`/annotations/new` Step 1–2、`/annotations/.../auto-label`、`/annotations/.../auto-label/runs/...`、`/annotations/.../rules` 含编辑抽屉）：全程 `0` 横向溢出、`0` 控制台报错、`0` HTTP `>= 400`；实机暴露并即时修复 Step 2 内嵌表中颜色弹层裁剪及运行明细页筛选胶囊样式与 `• 已完成` 徽章截断问题并复验通过（目录页 `<= 1200px` 紧凑屏按响应式设计隐藏进度条轨道仅展示百分比文本）。

## 2026-12-08 阶段 6C（参考集量化评估与主动学习难例排序）

- **参考集量化评估（Precision / Recall / F1 / 均值 IoU + 按类统计）**：
  - 在 [annotation_quality.py](../../../backend/service/domain/annotation_quality.py) 导出 `compute_bbox_iou` 复用现有水平框与旋转矩形（`OBB`）裁剪算法，新增领域模块 [auto_annotation_metrics.py](../../../backend/service/domain/auto_annotation_metrics.py)（`evaluate_run_against_reference`），仅使用作业内 `status == "approved"` 且未跳过的参考样本计算 `Precision`、`Recall`、`F1`、`均值 IoU` 及 `per_class` 明细（无已复核样本时如实返回 `available: false` 与 `reason: "no_approved_reference_samples"`），统一覆盖 `detection`、`obb`、分割多边形外接框与 `classification`（Top-1）。
  - 在 [auto_annotations.py](../../../backend/service/application/auto_annotations.py) 与 [routes/auto_annotations.py](../../../backend/service/api/rest/v1/routes/auto_annotations.py) 新增 `GET /auto-label-runs/{run_id}/metrics`（`iou_threshold` 可调），并在 `GET /auto-label-runs/{run_id}/compare/{other_run_id}` 同步返回基于共有样本的 `left_metrics` / `right_metrics`；同时将契约 [auto_annotations.py](../../../backend/contracts/auto_annotations.py) 的 `AnyAutoAnnotationStart` 改为 Pydantic `Discriminator(_resolve_source_kind)` + `Tag` 以兼容省略 `source_kind` 的旧部署请求。
- **主动学习难例排序（最低置信度 / 最多候选）**：
  - 扩展 `GET /auto-label-runs/{run_id}/samples` 支持 `sort=ordinal|lowest_confidence|most_candidates` 并在样本序列化中附带 `min_score`（缺省 `ordinal` 保持 SQL 分页快路径不变）。
  - 前端在 [auto-annotation.service.ts](../../../frontend/web-ui/src/modules/annotations/services/auto-annotation.service.ts)、新增组件 [AutoAnnotationMetricsCard.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationMetricsCard.vue)、[AutoAnnotationRunPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AutoAnnotationRunPage.vue)、[AutoAnnotationReviewPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AutoAnnotationReviewPage.vue) 与 [AutoAnnotationTrialCompareDialog.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationTrialCompareDialog.vue) 接入参考集指标卡、A/B 对比指标栏与样本/审阅队列排序切换及 `最低 XX%` 难例提示，并在 [annotations.css](../../../frontend/web-ui/src/modules/annotations/annotations.css) 修复网格卡片 `.ann-sample-card__meta` 窄列折行问题。
- **验证与双主题实机巡检结果（末次代码编辑后）**：
  - 后端新增 [test_auto_annotation_metrics_and_sort.py](../../../tests/test_auto_annotation_metrics_and_sort.py)，联合 `test_auto_annotation_deployments.py`、`test_auto_annotation_phase5.py`、`test_auto_annotation_workflows.py` 运行 `pytest`：**`12 passed in 15.50s`**（`0` 失败、`0` 跳过）；新增文件 `ruff check` **全部通过**。
  - 前端新增 [AutoAnnotationMetricsCard.test.ts](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationMetricsCard.test.ts) 并扩充 [AutoAnnotationReviewPage.test.ts](../../../frontend/web-ui/src/modules/annotations/pages/AutoAnnotationReviewPage.test.ts)，运行 `npx vitest run src/modules/annotations`：**`17 文件 / 50 用例全部通过`**（耗时 `15.74s`）；`npm run build`（`vue-tsc --noEmit && vite build`）**零报错退出码 `0`**（`✓ built in 7.41s`）。
  - 实机浏览器（`http://127.0.0.1:5601`，`1024×768` 浅色 + `1440×900` 深色）只读巡检运行详情页 `/metrics` 指标卡与 IoU 阈值切换、`samples?sort=lowest_confidence` 列表/网格视图、候选审阅页队列排序切换及 A/B 对比弹窗，全部通过且全程 `0` HTTP `>= 400`、`0` 控制台报错、`0` 横向溢出。

## 2026-12-08 阶段 6D（视频关键帧 + SAM3 跨帧掩膜传播）与编辑器/样本/自动标注布局体验优化

- **阶段 6D（关键帧 + SAM3 跨帧掩膜传播）**：
  - Workflow 示例资产新增 [annotation_sam3_video_propagate.template.json](../../examples/workflows/annotation_sam3_video_propagate.template.json) 与 [annotation_sam3_video_propagate.application.json](../../examples/workflows/annotation_sam3_video_propagate.application.json) 并登记于 [examples/workflows/README.md](../../examples/workflows/README.md)，串联 `custom.sam3.load-checkpoint` → `custom.sam3.video-interactive-segment`（输入 `frame-window.v1` + `prompt-regions.v1`，输出 `tracks.v1`）。
  - 后端契约 [auto_annotations.py](../../../backend/contracts/auto_annotations.py) 新增 `VideoPropagateRequest`，应用服务 [annotation_video_propagation.py](../../../backend/service/application/annotation_video_propagation.py)（`AnnotationVideoPropagationService`）与路由 [routes/auto_annotations.py](../../../backend/service/api/rest/v1/routes/auto_annotations.py) 新增 `GET /propagation-sources` 与 `POST /samples/{sample_id}/propagate`：严格遵守 A14（未启动应用返回 `409` 不自动拉起）、校准关键帧多边形/框选提示与同分辨率连续帧窗口（`forward`/`backward`），将返回的 `tracks.v1` 掩膜物化为 `mask_rle` 并持久化到独立 `trial` `AutoAnnotationRunRecord` 与目标帧 `AutoAnnotationSampleRecord`（不改动关键帧或目标帧人工草稿）。
  - 前端 [auto-annotation.service.ts](../../../frontend/web-ui/src/modules/annotations/services/auto-annotation.service.ts) 接入 `listPropagationSources` / `propagateKeyframe`，在 [AnnotationAssistPanel.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationAssistPanel.vue) 新增「视频跨帧传播（SAM3）」区块（支持当前未落盘草稿通过 `draftObjectCount` 立即触发、传播方向与 `4/8/12/16` 帧窗口选择及「逐帧审阅」跳转），并在 [AnnotationEditorPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationEditorPage.vue) 完成状态与先保存草稿再传播的联动。
- **编辑器交互修复与页面布局统一样式优化**：
  - **消除样本切换整页闪烁与编辑后缩放重置**：修复 [AnnotationCanvas.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationCanvas.vue)、[AnomalyTools.vue](../../../frontend/web-ui/src/modules/annotations/components/AnomalyTools.vue)、[SemanticMaskTools.vue](../../../frontend/web-ui/src/modules/annotations/components/SemanticMaskTools.vue) 与 [AnnotationImage.vue](../../../frontend/web-ui/src/modules/annotations/components/AnnotationImage.vue) 中 `watch(() => [a, b], ...)` 每次依赖更新生成新数组引用引发的重复加载/重置 `fitImage()` 问题（改为多源数组监听并在新图 `img.decode()` 完成后再替换画面），并在 [AnnotationEditorPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationEditorPage.vue) 增加 `sameJobSwitch` 快路径与移除工具组件的破坏性 `:key`，保持编辑与同作业切图时的缩放平移与工具栏状态。
  - **队列默认展开、底栏去重与三段式弹性重排**：将 [AnnotationEditorPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationEditorPage.vue) 与 [AutoAnnotationReviewPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AutoAnnotationReviewPage.vue) 左侧样本队列改为默认展开并保持可见至 `> 820px`；移除底栏重复的「跳过」按钮（统一由右侧底栏保留单一「跳过样本」）；将 `.ann-editor-bottombar` 改为 `flex-wrap: wrap` 三段式弹性布局（左：`上一张 / 序号 / 下一张`；中：缩放比例、`适应窗口`、`1:1`；右：原图分辨率 + `无目标` 勾选）确保中等窗口与窄屏均不遮挡重叠；[EditorToolRail.vue](../../../frontend/web-ui/src/modules/annotations/components/EditorToolRail.vue) 对齐顶部紧凑展示。
  - **样本管理页与自动标注页排版收拢**：[annotations.css](../../../frontend/web-ui/src/modules/annotations/annotations.css) 与 [AnnotationJobPage.vue](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationJobPage.vue) 统一通栏 `TabList` 下划线、左对齐 `.ann-stats-strip` KPI 条、两层筛选工具栏（内联「选择本页」、未选中时隐藏选择条、列表视图表头全选及次按钮风格「编辑」）与清除全局变量中的无效 `:deep()` 伪类；[AutoAnnotationTargetBar.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationTargetBar.vue) 与 [AutoAnnotationHistoryTable.vue](../../../frontend/web-ui/src/modules/annotations/components/AutoAnnotationHistoryTable.vue) 扁平化为单层头部边界、展开模板选择器（`220px`）并去除空历史表多余内框线。
- **验证与双主题实机巡检结果（末次代码编辑后）**：
  - 后端新增 [test_annotation_video_propagation.py](../../../tests/test_annotation_video_propagation.py)，联合自动标注回归测试集（`test_auto_annotation_metrics_and_sort.py`、`test_auto_annotation_deployments.py`、`test_auto_annotation_phase5.py`、`test_auto_annotation_workflows.py`、`test_annotation_assist.py`）运行 `pytest`：**`15 passed in 26.48s`**（`0` 失败、`0` 跳过）；阶段 6D 相关 4 份 Python 文件 `ruff check` **全部通过（`All checks passed!`）**。
  - 前端更新 [AnnotationEditorPage.test.ts](../../../frontend/web-ui/src/modules/annotations/pages/AnnotationEditorPage.test.ts) 与 [AnnotationAssistPanel.test.ts](../../../frontend/web-ui/src/modules/annotations/components/AnnotationAssistPanel.test.ts)，运行 `npx vitest run src/modules/annotations`：**`17 文件 / 52 用例全部通过`**（耗时 `15.20s`）；`npm run build`（`vue-tsc --noEmit && vite build`）**零报错零样式警告退出码 `0`**（`✓ built in 7.64s`）。
  - 实机浏览器（`http://127.0.0.1:5601`，`1024×768` 浅色 + `1440×900` 深色）只读巡检样本页、自动标注页、`demo-det-job`「视频跨帧传播（SAM3）」面板（`GET /propagation-sources` 返回 `200`）及编辑器队列/切图（确认不重复请求 `getJob`、无整页白屏闪烁、无 `HTTP >= 400` 与控制台报错）；针对实机初检暴露的中等窗宽下 `.ann-editor-bottombar` 横向碰撞问题即时改为 `flex-wrap` 并精简底栏标签后复检，`1440×900` 单行（横向间距 `113.9px`）、`610px` 面板与 `1024×768` 均零重叠零遮挡通过，且 `下一张`/`上一张` 切换顺畅。
