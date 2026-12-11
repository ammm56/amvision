# 自动标注与交互式标注设计（V2）

更新：2026-12-09。本方案描述重构后的两类 AI 标注能力：**编辑器内交互式标注**与**作业内完全自动标注**，以及本项目已部署训练模型和本地 Workflow 应用（SAM3 / LocateAnything）的统一接入方式。

## 1. 两类模型引擎

1. **本项目已部署训练模型（`deployment`）**：
   - 复用同项目、同任务类型的 `DeploymentInstance`（支持 `classification`、`detection`、`segmentation`、`obb`、`pose`），不重复加载模型权重。
   - 批量任务由 Worker 逐张派发。部署仅开同步通道时，图片经主服务的已发布模型推理网关送入该同步实例；异步通道可用时优先使用异步网关。每张完成后按作业的写入策略提交，编辑器即可显示已写入的结果。
   - 适合同场景迭代：已有训练模型直接推理返回类别与坐标，按映射规则写入标注作业。
2. **本地 Workflow 节点应用（`workflow-app`）**：
   - 将 SAM3、LocateAnything 及自定义前后处理节点编排在 Workflow / Node App Runtime 中，由平台通过标准输入输出契约调用，不把第三方模型硬编码到核心推理适配器。
   - 当返回格式、提示策略或后处理规则变化时，只需调整对应 Workflow 图编排并重新发布应用。
   - 系统提供 5 个内置预设（通过 `/api/v1/annotations/workflow-presets` 列出并支持一键导入项目）：
     - `sam3-interactive-assist`：SAM3 点/框交互式分割辅助
     - `sam3-text-segment`：SAM3 文本提示批量自动分割
     - `locateanything-text-locate`：在目标检测作业中按文本定位并写入边界框。
     - `locateanything-sam3-pipeline`：LocateAnything 先定位，SAM3 再分割。自动标注默认选用最终输出 `regions`；目标检测作业也可手动选用中间框 `located_regions`。
     - `sam3-video-propagate`：SAM3 视频关键帧跨帧掩膜传播
   - 运行时仍坚持显式生命周期边界：标注模块不自动启动、停止或重启任何部署或 Workflow App，未启动时提示用户前往部署页或应用页手动启动。

## 2. 编辑器内交互式标注（`手动标注 | 交互式标注`）

在 `/annotations/:jobId/editor/:sampleId` 顶栏切换至 `交互式标注` 后，右侧面板自动切换至 `交互引擎`，提供三项即用能力：

1. **已部署模型单图一键预测**：调用 `POST /samples/{sample_id}/quick-predict` 同步返回预测对象，直接叠加到当前画布草稿（`annotation_source = "interactive"`），可立即拖拽修正、改类或 `Ctrl+Z` 撤销。
2. **SAM3 / LocateAnything 点选与框选辅助**：在画布点击前景点/背景点或拖拽提示框，调用 `POST /samples/{sample_id}/assist-predict` 实时预览轮廓，按 `Enter` 写入画布、按 `Esc` 取消；面板内置未导入预设的一键导入入口。
3. **视频关键帧传播**：保留既有预设和接口。本轮标注前端实施不包含跨帧传播，视频抽帧结果按图片样本使用。

## 3. 完全自动标注（`?tab=auto`）

去除旧版强制「先试跑 → 进候选审阅页逐条确认 → 才允许批量运行」的冗长链路，重构为简洁高效的批量流程：

1. **配置来源与映射**。通过两个独立按钮选择「已部署模型」或「本地工作流应用」，核对实例与类别映射。根据作业类型可导入默认 SAM3 文本分割、LocateAnything 文本定位或定位后分割工作流应用。已就绪的应用可直接选用，需要启动时前往应用页操作。工作流可从作业类别填充本批提示词与映射。
2. **可选的只读预览**。调用 `POST /auto-label/preview` 试跑最多五张图，以实际返回张数展示结果。在编辑器中央大图叠加预测几何，通过底部缩略图切换样本，右栏显示当前结果。预览期间可调整参数重新试跑，样本草稿保持原有修订。[自动标注场景](annotation-auto-ui-plan.md)
3. **直接批量写入与策略控制**：点击「开始批量自动标注」直接提交后台批量任务（`POST /auto-label-runs`），支持两种写入策略：
   - `unannotated_only`（默认）：仅填充未标注样本，保护已有人工/交互标注。
   - `overwrite`：覆盖所有非跳过样本的现有标注。
4. **整批安全撤回**：批量运行历史表记录写入样本数（`applied_samples`）与对象数（`applied_objects`）；若某批效果不理想，可点击「撤回本批」调用 `POST /auto-label-runs/{run_id}/undo`，系统自动还原未被后续人工修改的样本，跳过已人工编辑过的样本并在提示中报告数量。
