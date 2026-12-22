# 标注功能调研与当时的实现范围

本文保留 2026-12-02 的调研结论。内建标注编辑器、交互辅助、批量自动标注和数据集版本发布已实现。当前功能见[标注实现范围](annotation-implementation-progress.md)。

更新：2026-12-02。范围：现有源码与设计资料核对、官方资料调研、内建标注的实现差距。页面方案见[标注页面设计](annotation-pages-design.md)，出图规格见[标注提示词](prompts/标注.md)。

## 1. 项目与实现进度

amvar 的工业视觉应用使用 Vue 3 工作台、FastAPI 服务、独立 worker 和模型运行时。调研时数据集、训练、转换、部署、推理、流程和集成已有代码实现。标注功能可复用既有的项目、文件存储和计算任务系统。

本次以 2026-12-02 工作区源码为依据；工作区存在其他任务的未提交修改。以下“已有”表示已定位到实现，不表示本轮重新完成端到端验收。2026-11-04 的设计落地报告属于历史记录，不能据其分类状态推断当前完成率。

| 范围 | 已有依据 | 对标注的意义 |
| --- | --- | --- |
| 导航与页面 | [导航配置](../../../frontend/web-ui/src/config/navigation.config.ts)；项目、任务、数据集、模型、部署、推理、图编辑、应用、集成、节点、设置共 11 个入口 | 当前没有独立标注入口或标注编辑模块 |
| 数据集工作区 | [路由](../../../frontend/web-ui/src/modules/datasets/routes.ts)、[工作区服务](../../../frontend/web-ui/src/modules/datasets/services/dataset-workspace.service.ts) | 可复用版本、样本选择、分页、样本读取、质量检查、派生和回传作业 |
| 标注展示 | [绘制工具](../../../frontend/web-ui/src/modules/datasets/annotations.ts)、[大图查看](../../../frontend/web-ui/src/modules/datasets/components/DatasetImageViewer.vue)、[对象详情](../../../frontend/web-ui/src/modules/datasets/components/DatasetSampleDetails.vue) | 已有显示标注、缩放、对象详情等基础；不能等同于绘制、修改和保存标注 |
| 数据结构 | [DatasetVersion](../../../backend/service/domain/datasets/dataset_version.py) | 已有 classification、detection、segmentation、pose、obb 标注对象；任务类型还包含 semantic-segmentation、anomaly、rgbd、point-cloud 等，编辑支持必须逐项适配 |
| 外部交接 | [annotation_handoff.py](../../../backend/service/application/datasets/annotation_handoff.py) | COCO detection、instance segmentation、keypoints 交接；样本身份、图像摘要、重复/未知样本、类别冲突和回传检查可复用 |
| 数据质量 | [标注语义检查](../../../backend/service/application/datasets/imports/annotation_semantics.py)、[质量面板](../../../frontend/web-ui/src/modules/datasets/components/DatasetQualityPanel.vue) | 已有类别规范和部分几何/语义检查；自动检查不能证明人工语义正确 |
| 模型辅助基础 | [YOLOE 与 SAM3 资产](../../architecture/workflows/yoloe-sam3-assets.md)、[视觉提示](../../architecture/workflows/visual-prompt.md) | 有模型与节点基础；尚不能据此宣称标注工作区已接通交互分割或批量预标注 |
| 前端设计资产 | [设计系统](design-system.md)、[实施计划](frontend-implementation-plan.md)、数据集图集与中文请求 | 可沿用主题、导航、密度和样本预览，需新增编辑与复核场景 |

核心缺口是独立标注作业、可编辑画布、样本级草稿持久化、并发冲突处理、复核状态、模型候选接受/拒绝以及生成新版本的完整链路。本轮没有新增这些运行能力。自动标注进一步调研与首期规划见[自动标注设计](auto-annotation-design.md)，包含 SAM3、LocateAnything 和本项目已部署模型；LocateAnything 尚需新增适配。

## 2. 现有设计与生成提示词

已目视核对标注样本网格亮色（`generated/数据集/标注样本网格-亮色.png`）和外部标注交接暗色（`generated/数据集/外部标注-交接-暗色.png`），并读取对应[网格提示词](prompts/数据集完整设计请求/标注样本网格-亮色.txt)、[交接提示词](prompts/数据集完整设计请求/外部标注-交接-亮色.txt)。这两张图是代表性参考，不是全量图集审查。

- 样本网格强调原图比例、图像上的类别框、筛选与批量操作；不适合作为高频绘制界面的主体布局。
- 外部交接包含范围、格式、类别、样本匹配清单和创建新版本；保留为可选路径。
- 平级导航、无独立全局顶栏、亮暗布局一致、品牌绿与类别色分离，继续适用。
- 编辑器的对象栏属于可收起的非模态编辑面板，可以与画布同时操作；不套用普通资源详情必须覆盖抽屉的规则。
- 旧提示词中的“11 个入口”“不在核心平台制作标注”是旧范围。新标注规格覆盖这两项；历史生成请求保留原样，不能改写后冒充当时请求。
- 2026-11-26 的设计系统晚于这批图：普通表头和摘要使用主题主表面，普通图标中性，减少说明块，禁止装饰性彩色侧边条。存在冲突时使用最新规则。

已有提示词区分“当前可复用规格”和“实际发送请求”。后续出图也应分别保存；图集位于被 Git 忽略的 `generated/`，文档提交不等于已传递图片资产。

## 3. 联网调研

检索日期：2026-12-02。下列事实来自官方页面；“项目采用方式”是本项目设计判断，不是对原产品的描述。在线文档可能包含不同版本或付费能力，不能据此认定均可在开源离线版使用。

| 官方来源 | 已核对能力 | 项目采用方式 |
| --- | --- | --- |
| [CVAT Shape mode](https://docs.cvat.ai/docs/manual/basics/shape-mode-basics/) | 图像对象的创建、选择与边界调整 | 独立工具栏、对象列表、明确当前工具与类别 |
| [CVAT AI assistance](https://docs.cvat.ai/docs/manual/advanced/ai-tools/) | 点/框提示、ROI、交互生成轮廓及轮廓调整 | 本地 SAM 类模型输出候选；支持继续加点与人工修正 |
| [CVAT 自动质量检查](https://docs.cvat.ai/docs/qa-analytics/auto-qa/) | 依据参考标注进行匹配，配置质量要求和目标指标 | 第一阶段先做人工复核与结构校验；参考集评分作为后续能力 |
| [Roboflow Annotate](https://roboflow.com/annotate) | 框、分割等标注类型，SAM 辅助选区、自定义模型辅助与作业协作 | 借鉴标注到数据集的连贯操作；计算使用本项目本地运行时 |
| [Label Studio 标注指南](https://labelstud.io/guide/labeling/) | 保存/提交、快捷键、界面偏好，交互建议可人工接受或拒绝 | 区分草稿、待复核、已通过；AI 建议不自动成为真值 |
| [Label Studio 预测导入](https://labelstud.io/guide/predictions.html) | 预测可导入后检查与修正，预测与已提交标注有不同表示 | 单独保存模型来源、版本、分数和候选状态 |
| [Label Studio Frontend](https://labelstud.io/guide/frontend.html) | 官方明确独立前端库自 1.11.0 起停止作为受支持的独立分发 | 不以嵌入其独立前端库作为 Vue 3 主实现；外部工具保持独立交接 |

## 4. 调研结论与取舍

建议自建符合现有 Vue 3 风格的标注业务模块，复用平台的数据、模型与任务边界。CVAT、Roboflow、Label Studio 作为交互参考和外部工具协作对象，不直接移植其整套工作台。

第一阶段同时交付自动标注与“标得准、存得住、能复核、可追溯地进入训练”的完整路径。自动分割、批量预测与自动写入草稿是首期能力，配套基本编辑、撤销、显式负样本、保存冲突和审核机制。高级协作、参考集评分、视频插值和 3D 编辑不进入第一阶段。

画布技术暂不因调研直接选定新依赖。先复用现有坐标和渲染逻辑，验证 Canvas 2D 交互、命中测试、掩膜编辑、大图显示与 Vue 生命周期，再决定是否引入独立画布库。所有资源应本地打包，不能要求外网 CDN、云端账号或额外系统 Node。
