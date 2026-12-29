# 工业异常检测 API

异常检测使用 `task_type="anomaly"`。下表路径相对于 `/api/v1/models`，批量推理和标注另列完整路径。请求需要项目访问权限，具体字段与权限以运行服务的 `/openapi.json` 为准。

## 训练与标定

### 独立重标定

在「模型 → 模型版本」中选择有权重的异常检测版本，或打开已成功的训练任务，点击「重新标定」。选择同一项目中具有验证划分的异常检测数据集版本。只使用 `val`，至少需要一张正常图。只有正常图时使用正常分位数标定，无法估计漏检率。测试集应留给后续独立评估。

`POST /api/v1/models/anomaly/recalibration-tasks` 需要项目访问权限及 `datasets:read`、`models:read`、`tasks:write`。请求示例如下。

```json
{
  "project_id": "project-1",
  "model_version_id": "model-version-source",
  "dataset_version_id": "dataset-version-validation"
}
```

返回 HTTP 202 和训练队列回执。通过 `GET /api/v1/models/anomaly/training-tasks/{task_id}` 查询，沿用训练任务取消与提交回执核对。排队期间数据内容修订发生变化时任务失败，重新选择版本后再提交。

Worker 使用 CPU 逐张运行原权重，沿用原输入规格、裁剪、切片与空间支持配置。只更新标定参数，不拟合网络。成功后在同一模型下登记新版本，保留父版本和原权重字节。新版本的归一化图像和像素阈值均从 0.5 开始，原版本手动设置的阈值不直接套用到新的归一化范围。既有构建与部署不切换。新版本经独立评估后再按需转换和部署。

任务结果中的 `operation` 为 `recalibrate`，`source_model_version_id` 指向原版本，`model_version_id` 指向新版本。指标文件的 `calibration_sample_ids` 记录实际参与标定的样本。详情页上的标定误报、漏检只针对本次标定集。

工作流使用官方系统业务包的「异常检测重标定」节点（`custom.amvar.system.model-recalibration.submit`）。模型版本和数据集版本可在节点中固定，也可通过 `request` 输入。固定的标定集优先于上游训练结果携带的数据集。输入与固定模型版本冲突时拒绝执行。将提交回执交给任务完成入口，再连接「读取任务结果」并启用标定检查，后续节点使用输出的新版本。预览不能提交此任务。

### 训练期间自动标定

PatchCore 建库时，进度事件的 `coreset_selected` 和 `coreset_total` 分别表示已选代表特征数和目标数。建库阶段按批更新进度并响应取消。

工作台新建异常检测任务时，缺少 `val` 默认从训练集留出正常图标定（`train_split`），完整保留 `test`。旧任务和直接调用 API 省略 `parameters.runtime.val_fallback_strategy` 时仍按 `auto` 处理。使用过测试集标定的模型在评估页会提示核对数据独立性。纯正常标定无法测量漏检，训练页用“—”表示，实际漏检需在含异常样本的独立评估中查看。

新建 PatchCore、EfficientAD 任务时，工作台的“图像缩放”对应 `parameters.model.resize_mode`。训练、标定、评估、转换校准和部署按制品的 `input_spec.preprocess_contract_version` 读取 RGB 图像。

| 参数 | 预处理版本 | 采样顺序 |
| --- | --- | --- |
| `linear`（默认） | 1 | 对 8 位图做双线性缩放，转换到 [0, 1] 后归一化 |
| `antialias` | 2 | 先转为 [0, 1] 浮点图，再按 PyTorch 双线性抗锯齿缩放并归一化 |

PatchCore 在缩放后执行 ImageNet 归一化。EfficientAD 输入保持 RGB [0, 1]，由模型内部归一化。切换缩放方式后需重新训练或建库、标定和转换。旧制品继续使用原契约。部署 v2 制品时，宿主环境需支持 v2，且预处理需要 PyTorch，包括使用 ONNX Runtime 推理时。独立调用导出模型时应在图外执行相同的预处理。

EfficientAD 训练使用批量 1。学习率调度器按原始 Lightning 配置在轮末调用。原始实现根据总步数计算 StepLR 间隔，使用多个批次时整个训练期间可能保持初始学习率。正常标定图全部误报时，训练结果会提示检查标注、正常样本覆盖和训练轮次。整图判定与像素定位分别标定，选轮时应同时核对整图漏检、误报和不同缺陷的定位效果。

纯正常标定时，若正常图数为 N 且分位数 q 大于 (N−1)/N，整图标定采用正常最高分上界并排除同分。训练结果 `calibration_summary` 中的 `normal_quantile` 和 `normal_upper_bound` 分别记录 q 和是否使用此规则。采用上界时通过 `normal_max_sample_id`、`normal_max_file` 复核最高分样本，可与 `normal_second_max`（有第二张图时）比较。此时不能据 q 推断实际误报率或漏检率。

新建 PatchCore 训练任务可在工作台选择整图评分，对应 `parameters.model.image_scoring`。不设置时使用 `auto`。已有检查点沿用原评分方式，切换策略需要重新标定和转换。

| 取值 | 训练和推理行为 |
| --- | --- |
| `auto` | 按独立验证集的掩膜面积和分数间隔选择。没有独立验证集时使用多层响应峰值。 |
| `peak` | 固定多层特征的最大近邻距离，保留孤立响应。 |
| `local_detail` | 整图模式把浅层近邻距离和多层特征超出正常参考的距离相加，求 3×3 局部均值，再对最高 0.25% 的位置取平均。切片仍使用浅层距离。边缘按有效邻域计算。 |

新训练的整图 `auto` 和 `local_detail` 从正常训练图学习各位置的参考响应。利用最多 32 张均匀抽取的训练图估计次近邻距离，减少特征库自匹配的影响。多层定位采用扣除参考后的正响应。外侧平坦背景需与图像边界相连，在至少 95% 的训练图中一致才降权，最低保留一半信号。少于 3 张正常图不估计空间统计量。纯正常标定时若有至少 3 张标定图，同时使用正常图峰值的中位数作为像素标定下限，减少零散区域。

当稳定外部背景占比达到 5%，且独立标定集只含至少 3 张正常图时，用短边四分之一大小的滑窗计算最大区域平均响应。按正常标定图的两种峰值之比确定系数，整图判定保留原分数和区域分数中较大者。区域响应全零时不启用此通道。无稳定外部背景的整图局部细节模型将浅层距离减去单图均值并减半，再与多层正响应相加，降低全幅纹理亮度变化的影响。训练详情可查看实际使用的评分方式。标定摘要中的 `area_gain`、`background_fraction`、`relative_detail` 分别记录区域系数、背景占比和浅层去均值状态。

固定视角以外的场景需要额外验证工件平移、旋转和边缘缺陷。若背景也属于检测范围，可选择 `peak` 直接使用原始多层特征。空间参考与权重保存在新检查点中，转换时写入模型图。旧模型保留原行为，需要重新训练、标定和转换才能使用新方式。

三种方式均保留 `num_neighbors` 控制的近邻加权。对照实验使用 1，避免加权改变评分。只有正常图时，若分位数对应的尾部不足一个样本，标定阈值取略高于正常最大值的浮点上界，避免线性插值导致固定误报。小样本标定不能保证现场误报率。

自动评分的 PatchCore 在未切片且有独立验证集时，按缺陷掩膜面积占比中位数的一半，向下选择 2%、1%、0.5% 或 0.25% 的高响应区域。若有缺陷小于图像面积的 0.5%，优先保留峰值，避免大缺陷掩盖小缺陷。自动模式切片和借用测试集标定时使用峰值聚合，不根据测试标签选择特征。

自动模式下，独立验证集至少含 3 张正常图和 3 张异常图时，区域评分模型或峰值分数重叠的模型可以比较浅层细节和单位向量距离。仅当已有方法仍不能分开两类样本时才尝试局部细节。只在两类完全分离且相对间隔增大时采用新距离。峰值模型的备选距离取最高 0.25% 响应均值。训练结果的 `calibration_summary` 记录 `image_metric`、`score_fraction`、`localization` 和 `contrast_fallback`。特征选择写入 checkpoint，转换和部署沿用该选择。原部署不会自动更新。

非切片 PatchCore 使用纯正常样本标定时，按整图判定输出缺陷区域。有独立掩膜标定时还会单独比较绝对响应和图内对比度的定位效果。结果写入制品的 `raw_calibration.localization`。条件定位下正常图保留热图，掩膜和区域列表为空。使用默认像素阈值时，若异常图无超阈像素且标定记录了 `contrast_threshold`，则按图内对比度定位。改变部署像素阈值会关闭这一步。旧制品沿用原定位配置。

评估样本接口在原图坐标下记录两组可选诊断值。

- `response_pixels` 表示整图判定清空掩膜前达到像素阈值的像素数，`response_iou` 表示该区域与非空标注的交并比，`peak_in_truth` 表示原始热图最大值位置是否落在标注内，`response_suppressed` 表示整图判正常后清除了过阈区域。缺少非空标注时 IoU 和峰值命中均为 null，平坦热图的峰值命中也为 null。
- `pixel_counts` 按最终二值掩膜统计命中、误报和漏检像素（`tp`、`fp`、`fn`）。异常图缺失有效前景时返回 null，只参与整图评估。训练标定和独立重标定同样跳过变换后已无前景的异常掩膜，避免将消失的细小缺陷当作背景。正常图无掩膜时按全背景计算。

在线模型评估报告及 `per_defect_metrics` 增加 `pixel_counts`、`pixel_precision` 和 `pixel_recall`。各组先汇总像素，再计算精确率、召回率和 `pixel_f1`。整体统计含正常图上的误报，缺陷子类只累计该子类有有效标注的异常图。分母为零的比值返回 null，无标注前景时不报告像素 F1。旧报告无需重写，重新评估后可查看新增指标。

整图 AUROC、AUPR 和分类别 AUROC 使用未截断的原始分数，避免多个极端值归一化后并列。阈值、混淆矩阵和工作点使用部署归一化分数。公开基准对比需要单独使用完整官方测试集和未用其标签选取的评分策略。现场验收应另报独立测试集漏检、误报和掩膜重叠度。

### 核对 MVTec AD 基准

在仓库根目录激活 `amvision`，使用仅以该类别 `train/good` 建库的整图 PatchCore 训练产物。类别目录下应包含完整的 `test` 和 `ground_truth`，产物目录下应包含 `model_checkpoint.pt` 和 `metadata.json`。

```powershell
python -m scripts.benchmark_patchcore_mvtec --category .\datasets\mvtec\toothbrush --artifact .\artifacts\toothbrush --device cuda:0 --output .\toothbrush.json
```

复核训练制品的实际判定时，在命令中加 `--scoring artifact`。此模式保留模型的近邻数、评分参数与制品标定，另输出归一化分数、判定阈值、逐图 TP、TN、FP、FN 和汇总计数。若部署端单独覆盖过阈值，需另行核对。图像 AUROC 衡量原始分数排序，无法直接推算现场漏检率。

命令默认使用多层欧氏距离、单近邻和峰值。另加 `--scoring local_detail` 可在同一特征库上复核固定局部细节评分。两种方式均忽略部署阈值和验证集选择的评分方式。输出逐图原始分数、整图 AUROC 和原图尺寸下按浮点直方图估算的像素 AUROC。对照[公开数据与评测工具](https://www.mvtec.com/research-teaching/datasets/mvtec-ad)及 [PatchCore 参考实现](https://github.com/amazon-science/patchcore-inspection)时，应注明骨干网络、缩放裁剪、核心集比例和近邻数。没有独立验证集时选择 `parameters.runtime.val_fallback_strategy=train_split` 保留完整测试集。使用[公开分项结果表 4](https://openaccess.thecvf.com/content/ICCV2023/papers/Shin_Anomaly_Detection_using_Score-based_Perturbation_Resilience_ICCV_2023_paper.pdf#page=8)时只比较相同类别。不得根据测试集逐类挑选最优评分方式，也不能将原峰值阈值直接用于局部细节分数。

峰值对照关闭空间参考和区域评分。局部细节对照保留检查点中的空间参考，仅在原评分方式、近邻数和聚合比例均与对照一致时复用区域系数。结果中的 `spatial_support`、`relative_detail` 和 `area_gain` 记录实际使用的设置。

细划痕、小面积污点可先以 512 × 512 或更高分辨率建库。验证、转换和部署沿用训练输入规格。原图较小时放大不会增加细节，原图很大时可对照切片方案。应同时检查小缺陷漏检、正常样本误报、定位重叠度、显存和延迟。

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

新生成的模型评估报告以 `pixel_ranking=raw-float-histogram-v1` 标识像素排名口径。像素 AUROC 和 AUPRO 在原图尺寸上按原始响应统计，浮点分箱保留符号、指数和高 12 位尾数，每个真值连通域在 AUPRO 中等权。AUPIMO 使用原始响应缩放到最长每边 256 像素的网格，固定在误报率 0.00001 至 0.0001 积分，数据不足时留空。像素 F1 仍使用部署规则生成的二值掩膜。旧报告保留原值，需重新评估才能获得新口径。

评估时逐图缩小 AUPIMO 所需的副本。若有异常图的非空掩膜在缩小后变为空，AUPIMO 留空，避免该图被当作正常图。原图上的像素 AUROC、AUPRO 和 F1 不受此限制。

工作台的样本预览可在原图和已有的标注掩膜之间切换。预测轮廓来自评估快照的 `defect_regions`，可关闭叠加。轮廓经过区域筛选和多边形简化，像素 F1 按简化前的二值掩膜统计。热图显示连续响应，即使整图判定正常也可能出现高响应位置。原始分数用于同一模型内复核，跨模型比较应使用独立测试集上的指标。

区域外轮廓从 1 个原图像素的简化容差开始，超过 256 个顶点时逐步放宽容差。区域面积仍按连通域像素数计算。需要保留孔洞或逐像素复核时使用二值掩膜。已有评估快照保持不变，重新评估可生成新轮廓。

新评估的样本列表按类别、划分、缺陷类型和文件名显示，内部编号保存在 `sample_id`。已声明掩膜但文件缺失时报告数据错误。

模型评估时，无掩膜的正常图按全背景计入像素指标，无掩膜的异常图只参加整图评估。离线评估包的像素统计需要同时提供真值掩膜和异常响应图。报告中的 `pixel_sample_count` 表示有显式像素标注的样本数。

## 转换与部署

异常模型在验证选轮、标定、评估和部署时，CUDA 上的 PyTorch FP32 前向统一使用 IEEE FP32 卷积与矩阵乘法，结束后恢复进程原设置。训练优化步骤仍采用所选训练精度。已有权重、标定参数和接口保持兼容。使用旧版 TF32 路径标定的模型，更新后需用同一批独立样本核对分数、判定和异常区域，重点检查接近阈值的样本。需要重新标定时使用验证集，保留测试集独立验收。

PatchCore 在 CUDA 训练时将各批原始特征暂存于主机内存，按块投影后在显卡上筛选核心集。输入尺寸增加会同时增加主机内存开销和建库耗时。

`POST /anomaly/conversion-tasks` 接收 `project_id`、`source_model_version_id`、`target_format` 和 `precision`。支持转换的模型可选择 `onnx`、`onnx-optimized`、`openvino-ir` 或 `tensorrt-engine`。使用 `GET /anomaly/conversion-tasks/{task_id}` 查询结果。

工作台读取系统启动响应中的 `capabilities.anomaly_runtime_precisions[model_type][model_scale][runtime_backend]`。列表表示已开放精度，部署仍需满足本机设备和运行库条件。工作流转换节点、API、部署包导入和实例启动使用同一规则，不自动替换显式请求的精度。

| 模型规格 | PyTorch | ONNX Runtime | OpenVINO | TensorRT |
| --- | --- | --- | --- | --- |
| PatchCore、MH-PatchCore、FRE、SuperSimpleNet、GLASS 的 default | FP32 | FP32 | FP32、FP16 | FP32、FP16 |
| EfficientAD small / medium，Dinomaly、INP-Former 的 small / base / large | FP32 | FP32 | FP32、FP16 | FP32、FP16 |
| FoundAD dinov2-small / dinov2-base / dinov2-large / dinov3-base | FP32 | FP32 | FP32、FP16 | FP32、FP16 |
| AnomalyVFM | FP32 运行契约 | 不支持 | 不支持 | 不支持 |

OpenVINO FP16 是权重压缩，CPU 计算精度由插件决定。TensorRT FP16 对可能溢出的归约、连续矩阵乘法和紧随的归一化保留浮点计算范围。FP16 的分数和边界可能与 FP32 有差异。INT8 在实测中出现误报和定位退化，未开放生产转换和部署。既有 INT8 记录保留供检查，需重新选择通过验收的产物。

MH-PatchCore 的 OpenVINO IR 和 FoundAD dinov3-base 的 TensorRT FP16 旧构建需要重新转换。前者修复归约后的等值缩放，后者保留 Softmax 的 FP32 精度。新训练版本记录检查点 SHA-256，评估、重新标定和转换时如发现不一致会停止任务。已有版本缺少摘要时不追补。详见[逐规格部署复测](../architecture/workflows/workflow-recovery-plan.md#当前进度)。

TensorRT 10 单次 TopK 最多取 3840 个值。热图按固定数量取最大值并求均值、且下游不使用索引时，构建器会对超限操作分段取值，按索引排除已选像素，保留原始数量与同分像素。仅 TensorRT 构建使用此转换，ONNX 和 OpenVINO 产物不变。已生成引擎不会被改写。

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
