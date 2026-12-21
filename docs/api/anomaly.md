# 工业异常检测 API

异常检测使用 `task_type="anomaly"`。下表路径相对于 `/api/v1/models`，批量推理和标注另列完整路径。请求需要项目访问权限，具体字段与权限以运行服务的 `/openapi.json` 为准。

## 训练与标定

| 方法和路径 | 用途 |
| --- | --- |
| `GET /training-parameter-schemas` | 按 `task_type` 和 `model_type` 查询参数、默认值与约束 |
| `POST /anomaly/training-tasks` | 提交离线训练、特征建库或零样本标定，返回任务编号 |
| `GET /anomaly/training-tasks/{task_id}` | 查看任务、进度和结果 |
| `GET /anomaly/training-tasks/{task_id}/output-files` | 列出训练输出文件 |
| `GET /anomaly/training-tasks/{task_id}/output-files/{file_name}` | 下载列表中的指定文件 |

提交时填写 `project_id`、`model_type`、`output_model_name`，并按[模型规格](../reference/models/support-matrix.md#模型与任务)选择 `model_scale`。`execution` 配置执行策略，`parameters` 按模型校验。数据来源可选以下一种。

- `dataset_version_id` 直接引用本项目的异常检测数据集版本。
- `dataset_export_id` 引用已完成的兼容导出。
- `dataset_export_manifest_key` 使用已登记导出的清单对象键。服务按该键查找导出记录。

样本可来自标注作业、标准样本包或 MVTec AD 单品类和多 SKU 目录。整图标签必须明确为 `normal` 或 `anomaly`。数据示例见[异常检测格式](../reference/datasets/mvtec-anomaly.md)，划分与回退规则见[训练与标定](../architecture/models/training-evaluation.md#异常检测的划分与标定)。提交后的断线处理见[任务回执](model-task-submissions.md)。

使用数据集标定的训练任务会在 `result.calibration_summary` 和训练指标的 `fit_metrics.calibration_summary` 中记录正常与异常样本数、正常最高分、异常最低分、分数间隔、漏检数和误报数。分数边界使用原始单位。旧任务和未执行数据集标定的任务可缺少该摘要。

当独立 `val` 的两类分数完全分离时，`recall_candidate_threshold` 给出可选的归一化整图阈值。它取正常最高分与默认阈值 0.5 的中点，保留四位小数。舍入后没有安全间隔、两类分数重叠或使用回退数据时不提供候选。工作台只展示候选值，模型和部署阈值保持原值。先用独立样本比较漏检和误报，确认后再为新部署设置整图阈值。像素阈值单独标定。

## 评估与阈值

| 目的 | 方法和路径 | 输入与影响 |
| --- | --- | --- |
| 用模型版本运行评估 | `POST /anomaly/evaluation-tasks/from-model` | JSON 指定 `project_id`、`model_version_id`。可指定数据集版本或导出，`split_name` 默认 `test`，也可选 `val`。`image_threshold_override` 和 `pixel_threshold_override` 仅用于本次评估 |
| 评估已有预测 | `POST /anomaly/evaluation-tasks` | multipart 上传原图、真值、预测和清单。`threshold` 仅用于这次样本判定，见[预测包格式](model-evaluation-reports.md#语义分割与异常检测) |
| 更新模型版本阈值 | `PATCH /catalog/{model_id}/versions/{model_version_id}/anomaly-thresholds` | 查询参数提供 `project_id`。请求体包含 `image_threshold`，可选 `pixel_threshold` 与 `updated_from`。两个阈值范围均为 0 到 1 |

模型版本的 `raw_calibration` 保留原始标定结果，更新操作只修改 `active_thresholds`。部署实例在创建时继承或显式指定阈值，已有实例保留自己的快照。整图阈值用于判定图片是否异常，像素阈值用于生成缺陷掩膜。整图正常时也可能有局部响应达到像素阈值，整图异常时也可能没有满足面积要求的区域。集成端应读取整图判定，避免用区域数量推断结论。

模型评估时，无掩膜的正常图按全背景计入像素指标，无掩膜的异常图只参加整图评估。离线评估包的像素统计需要同时提供真值掩膜和异常响应图。报告中的 `pixel_sample_count` 表示有显式像素标注的样本数。

## 转换与部署

PatchCore 和 MH-PatchCore 使用 CUDA 执行 PyTorch FP32 前向计算时，卷积和矩阵乘法采用 IEEE FP32，避免 TF32 舍入影响近邻选择和异常分数。PatchCore 在 CUDA 训练时将各批原始特征暂存于主机内存，按块投影后在显卡上筛选核心集。输入尺寸增加会同时增加主机内存开销和建库耗时。已有权重、标定参数和接口保持兼容。更换设备或推理后端时，使用同一批独立样本核对分数、判定和异常区域，重点检查接近阈值的样本。需要重新标定时使用验证集，保留测试集独立验收。

`POST /anomaly/conversion-tasks` 接收 `project_id`、`source_model_version_id` 和 `target_format`。支持转换的模型可选择 `onnx`、`onnx-optimized`、`openvino-ir` 或 `tensorrt-engine`。使用 `GET /anomaly/conversion-tasks/{task_id}` 查询结果。TensorRT INT8 校准只使用原数据集训练划分中的正常图片。

`POST /anomaly/deployment-instances` 创建部署实例。填写 `project_id` 和 `model_type`，直接部署时选择 `model_version_id`，使用转换产物时选择 `model_build_id`。省略 `anomaly_thresholds_override` 时继承模型版本当前阈值。使用 `GET /anomaly/deployment-instances/{deployment_instance_id}` 查看实例。

AnomalyVFM 只支持 PyTorch，直接选择模型版本创建 CPU 或 CUDA 部署。跨机迁移使用[部署迁移包](model-deployment-transfers.md)，包内包含所需基础权重。各后端的预处理、滑窗和阈值规则见[运行时配置](../architecture/models/deployment-runtime.md#异常检测纯前向运行时与外部滑窗边界)。

## 推理与结果

| 方法和路径 | 用途 |
| --- | --- |
| `POST /anomaly/deployment-instances/{deployment_instance_id}/infer` | 调用已就绪的同步实例，直接返回单图结果 |
| `POST /anomaly/inference-tasks` | 提交异步推理，返回任务编号 |
| `GET /anomaly/inference-tasks/{task_id}` | 查询异步任务状态 |
| `GET /anomaly/inference-tasks/{task_id}/result` | 读取异步推理结果 |
| `GET /anomaly/inference-artifacts` | 按 `project_id` 和结果中的 `object_key` 下载热图、掩膜或预览图 PNG |

整图结果包含异常分数 `anomaly_score`、判定 `verdict`、整图阈值 `decision_threshold` 和像素阈值 `pixel_threshold`。`gray_zone_margin` 标记接近整图阈值的样本，供复检分流使用。单图推理的高级设置可指定灰区半宽，取值 0 到 0.5，默认 0 关闭。分数与整图阈值的差值绝对值不超过非零半宽时返回 `gray_zone=true`，整图判定和区域保持不变。推理请求和工作流节点均使用部署快照，不能临时改写阈值。

- 批量推理使用 `POST /api/v1/inference-batches`，逐项结果通过 `GET /api/v1/inference-batches/{batch_task_id}/items/{item_id}/result` 查询。工作台分别显示执行状态和业务判定，缺少有效判定的历史记录保留为未判定。
- 自动标注从 `GET /api/v1/annotations/jobs/{job_id}/auto-label-sources` 选择同项目部署。预览、写入和撤回见[标注 API](annotations.md)。
- 工作流的 `core.model.anomaly` 与 `core.model.anomaly-batch` 分别输出结构化结果、热图与掩膜，见[双轨复判示例](../examples/workflows/anomaly-dual-track-inspection.md)。
