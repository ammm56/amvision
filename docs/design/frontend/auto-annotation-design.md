# 自动标注与交互式标注设计（V2）

标注编辑器通过已部署模型和本地工作流提供交互式辅助与批量标注。作业级接口路径相对于 `/api/v1/annotations/jobs/{job_id}`。

## 1. 两类模型引擎

1. **本项目已部署训练模型（`deployment`）**：
   - 复用同项目、同任务类型的 `DeploymentInstance`，支持 `classification`、`detection`、`segmentation`、`obb`、`pose` 和 `anomaly`。
   - 异常检测使用部署固定的整图和像素阈值。预览时分别核对整图判定、异常分数和缺陷区域。无效或互相冲突的判定不会写成正常样本，见[候选校验](../../api/annotations.md#异常检测候选)。
   - 批量任务由 Worker 逐张派发。部署仅开同步通道时，图片经主服务的已发布模型推理网关送入该同步实例；异步通道可用时优先使用异步网关。每张完成后按作业的写入策略提交，编辑器即可显示已写入的结果。
   - 适合同场景迭代：已有训练模型直接推理返回类别与坐标，按映射规则写入标注作业。
2. **本地 Workflow 节点应用（`workflow-app`）**：
   - 将 SAM3、LocateAnything 及自定义前后处理节点编排在 Workflow / Node App Runtime 中，由平台通过标准输入输出契约调用，不把第三方模型硬编码到核心推理适配器。
   - 当返回格式、提示策略或后处理规则变化时，只需调整对应 Workflow 图编排并重新发布应用。
   - 系统提供以下内置预设，可通过 `/api/v1/annotations/workflow-presets` 列出并一键导入项目。
     - `sam3-interactive-assist`：SAM3 点/框交互式分割辅助
     - `sam3-text-segment`：SAM3 文本提示批量自动分割
     - `locateanything-text-locate`：在目标检测作业中按文本定位并写入边界框。新版预设默认在可用 CUDA 上使用全 NF4，同步请求默认超时为 180 秒。已有应用保留其已发布配置。
     - `locateanything-sam3-pipeline`：LocateAnything 先定位，SAM3 再分割。目标检测作业优先选用 `located_regions`，实例分割作业选用最终轮廓 `regions`。
   - 运行时仍坚持显式生命周期边界：标注模块不自动启动、停止或重启任何部署或 Workflow App，未启动时提示用户前往部署页或应用页手动启动。

## 2. 交互式标注

在 `/annotations/:jobId/editor/:sampleId` 顶栏切换至 `交互式标注` 后，右侧面板自动切换至 `交互引擎`，提供三项即用能力：

1. **已部署模型单图一键预测**：调用 `POST /samples/{sample_id}/quick-predict` 同步返回预测对象，直接叠加到当前画布草稿（`annotation_source = "interactive"`），可立即拖拽修正、改类或 `Ctrl+Z` 撤销。
2. **SAM3 点选与框选辅助**：在画布点击前景点、背景点或拖拽提示框，通过 `POST /samples/{sample_id}/assist/predict` 预览轮廓，再采纳到草稿或放弃。面板内置未导入预设的一键导入入口。
3. **单图文本定位与分割**：目标检测使用 LocateAnything 预览检测框，实例分割使用 LocateAnything + SAM3 预览可编辑轮廓。两个入口都可导入对应预设并前往应用页启动。`GET /auto-label-workflow-sources?text_localization=true` 按作业类型和已发布图快照返回兼容的输入输出绑定。填写提示词并选择作业类别后，结果先在当前图预览，采纳后进入草稿。
4. **视频抽帧样本**：抽帧结果按图片样本使用。标注作业已停用跨帧传播和对应预设。旧的来源接口返回空列表，传播请求返回 `409 annotation_video_propagation_disabled`。

## 3. 自动标注（编辑器 `?mode=auto`）

从作业工作台进入编辑器，选择「自动标注」。抽样预览可选。

1. **配置来源与映射**。通过两个独立按钮选择「已部署模型」或「本地工作流应用」，核对实例与类别映射。根据作业类型可导入默认 SAM3 文本分割、LocateAnything 文本定位或定位后分割工作流应用。已就绪的应用可直接选用，需要启动时前往应用页操作。工作流可从作业类别填充本批提示词与映射。
   - 批量工作流使用单图 `image-ref.v1` 输入，支持 `text.v1`、`text-prompts.v1` 和 `value.v1` 文本参数。图像分类使用 `categories.v1`，目标检测使用 `detections.v1` 或带框的 `regions.v1`、`segments.v1`，实例分割使用带轮廓或掩膜的 `regions.v1`、`segments.v1`。SAM3 点框提示由编辑器交互式标注提供。
2. **可选的只读预览**。调用 `POST /auto-label/preview` 试跑最多五张图，以实际返回张数展示结果。在编辑器中央大图叠加预测几何，通过底部缩略图切换样本，右栏显示当前结果。预览期间可调整参数重新试跑，样本草稿保持原有修订。[自动标注场景](annotation-auto-ui-plan.md)
3. **直接批量写入与策略控制**：点击「开始批量自动标注」直接提交后台批量任务（`POST /auto-label-runs`），支持两种写入策略：
   - `unannotated_only`（默认）：仅填充未标注样本，保护已有人工/交互标注。
   - `overwrite`：覆盖所有非跳过样本的现有标注。
4. **整批安全撤回**：批量运行历史表记录写入样本数（`applied_samples`）与对象数（`applied_objects`）。「撤回本批」通过 `POST /auto-label-runs/{run_id}/undo` 恢复未被后续修改的样本草稿、状态和标注来源，并报告已跳过的数量。迁移 `a6c3b9f0e214` 为写入记录增加可空来源列。迁移前没有来源快照的记录沿用原有恢复规则。

「LocateAnything + SAM3 定位分割串联」模板 1.3.0 通过标注页导入为独立应用。两个加载节点默认使用 CUDA 0。LocateAnything 使用 NF4，视觉编码器的线性层也参与量化。SAM3 使用 FP16，每次最多解码 8 个提示，按顺序处理全部候选框。需要在 CPU 上运行 SAM3 时，可将该加载节点的设备和精度分别改为 CPU 和 FP32。标注页显示实例的实际设备和精度。实例默认调用超时为 180 秒，显式设置或项目执行策略优先。

本地 RTX 3060 Laptop 6 GB 使用现有模型会话和真实标注样本分别测得的 PyTorch 显存如下。预留峰值包括 PyTorch 缓存，系统显存还受 CUDA、驱动和其他进程影响。

| 路径 | 加载完成的有效分配 | 测试中的预留峰值 |
| --- | ---: | ---: |
| LocateAnything 全 NF4 | 2,788 MiB | 3,884 MiB |
| LocateAnything 仅语言模型 NF4 | 3,379 MiB | 4,468 MiB |
| SAM3 FP16，单次解码 32 框 | 887 MiB | 3,132 MiB |
| SAM3 FP16，100 框分批解码 | 887 MiB | 2,286 MiB |

同一台 RTX 3060 Laptop 上还通过标注页完成了双模型同卡验收。两个模型加载并预热耗时 110.1 秒，整卡显存采样峰值为 5,793 MiB。包含多目标图片的两张图在 26.3 秒内完成推理和写入，共 4 个实例，整卡推理峰值为 5,789 MiB。采样间隔为 200 ms，整卡数值包含其他进程的显存用量。
