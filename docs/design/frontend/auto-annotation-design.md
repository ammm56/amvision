# 自动标注与交互式标注设计（V2）

更新：2026-12-09。本方案描述重构后的两类 AI 标注能力：**编辑器内交互式标注**与**作业内完全自动标注**，以及本项目已部署训练模型和本地 Workflow 应用（SAM3 / LocateAnything）的统一接入方式。

## 1. 两类模型引擎

1. **本项目已部署训练模型（`deployment`）**：
   - 复用同项目、同任务类型的 `DeploymentInstance`（支持 `classification`、`detection`、`segmentation`、`obb`、`pose`），不重复加载模型权重。
   - 适合同场景迭代：已有训练模型直接推理返回类别与坐标，按映射规则写入标注作业。
2. **本地 Workflow 节点应用（`workflow-app`）**：
   - 将 SAM3、LocateAnything 及自定义前后处理节点编排在 Workflow / Node App Runtime 中，由平台通过标准输入输出契约调用，不把第三方模型硬编码到核心推理适配器。
   - 当返回格式、提示策略或后处理规则变化时，只需调整对应 Workflow 图编排并重新发布应用。
   - 系统提供 5 个内置预设（通过 `/api/v1/annotations/workflow-presets` 列出并支持一键导入项目）：
     - `sam3-interactive-assist`：SAM3 点/框交互式分割辅助
     - `sam3-text-segment`：SAM3 文本提示批量自动分割
     - `locateanything-text-locate`：LocateAnything 文本定位批量检测
     - `locateanything-sam3-pipeline`：LocateAnything 定位 → SAM3 精细分割组合流程
     - `sam3-video-propagate`：SAM3 视频关键帧跨帧掩膜传播
   - 运行时仍坚持显式生命周期边界：标注模块不自动启动、停止或重启任何部署或 Workflow App，未启动时提示用户前往部署页或应用页手动启动。

## 2. 编辑器内交互式标注（`手动标注 | 交互式标注`）

在 `/annotations/:jobId/editor/:sampleId` 顶栏切换至 `交互式标注` 后，右侧面板自动切换至 `交互引擎`，提供三项即用能力：

1. **已部署模型单图一键预测**：调用 `POST /samples/{sample_id}/quick-predict` 同步返回预测对象，直接叠加到当前画布草稿（`annotation_source = "interactive"`），可立即拖拽修正、改类或 `Ctrl+Z` 撤销。
2. **SAM3 / LocateAnything 点选与框选辅助**：在画布点击前景点/背景点或拖拽提示框，调用 `POST /samples/{sample_id}/assist-predict` 实时预览轮廓，按 `Enter` 写入画布、按 `Esc` 取消；面板内置未导入预设的一键导入入口。
3. **SAM3 视频关键帧跨帧传播**：基于当前关键帧已有对象，选择向后/向前方向及帧窗口（4/8/12/16 帧），调用 `POST /samples/{sample_id}/propagate` 直接将传播结果写入相邻未标注帧，并静默刷新左侧样本队列状态。

## 3. 完全自动标注（`?tab=auto`）

去除旧版强制「先试跑 → 进候选审阅页逐条确认 → 才允许批量运行」的冗长链路，重构为简洁高效的批量流程：

1. **配置来源与映射**：选择 `本项目已部署模型` 或 `本地 Workflow 应用（SAM3 / LocateAnything）`；Workflow 模式顶部展示内置预设条（支持一键导入、已运行预设一键选用或跳转应用页启动），支持参数模板保存/加载与从作业类别一键填充提示词与映射。
2. **可选 5 张非落库预览**：点击「先抽 5 张预览效果（不落库）」调用 `POST /auto-label/preview`，在只读预览抽屉（`AutoAnnotationPreviewModal`）叠加展示最多 5 张原图与预测框/多边形/关键点及单图耗时，用于快速调优置信度阈值与文本提示，不修改任何数据库标注状态。
3. **直接批量写入与策略控制**：点击「开始批量自动标注」直接提交后台批量任务（`POST /auto-label-runs`），支持两种写入策略：
   - `unannotated_only`（默认）：仅填充未标注样本，保护已有人工/交互标注。
   - `overwrite`：覆盖所有非跳过样本的现有标注。
4. **整批安全撤回**：批量运行历史表记录写入样本数（`applied_samples`）与对象数（`applied_objects`）；若某批效果不理想，可点击「撤回本批」调用 `POST /auto-label-runs/{run_id}/undo`，系统自动还原未被后续人工修改的样本，跳过已人工编辑过的样本并在提示中报告数量。
