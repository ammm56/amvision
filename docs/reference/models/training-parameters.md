# 训练参数协议

## 目标

训练创建接口使用同一套 v1 规则覆盖 detection、classification、segmentation、pose、OBB 与 anomaly 六类任务，参数按任务和模型族隔离。公开请求不接受无类型字典，不允许未知字段，也不保留旧扁平参数入口。

本协议解决以下问题：

- 参数在 OpenAPI、前端、任务快照和 runner 之间含义一致。
- 只公开实际被对应 runner 读取的字段。
- 模型族之间不能互传无效参数，例如 RF-DETR 不接受 Mosaic 字段。
- 数值在任务入队前完成有限值、范围和资源上限校验。
- 数据增强可以整体关闭，并在任务快照中固化最终配置。

## 创建请求结构

五类训练创建接口共享以下顶层字段：

| 字段 | 规则 |
| --- | --- |
| `project_id` | 必填 |
| `model_type` | 必须属于当前任务支持矩阵 |
| `dataset_export_id` / `dataset_export_manifest_key` | 由服务解析为同一个已完成 DatasetExport |
| `recipe_id` | 非空 recipe id |
| `model_scale` | 必须属于所选模型的 scale |
| `output_model_name` | 必填，最大 128 字符 |
| `warm_start_model_version_id` | 可选，由训练 service 校验任务、模型和权重兼容性 |
| `execution.max_epochs` | `1..10000`，默认 `100` |
| `execution.validation.interval_epochs` | `1..10000`，默认 `5` |
| `execution.batch` | `mode=auto/fixed`；固定模式使用 `size`；自动模式默认目标显存比例 `0.6` |
| `execution.amp` | `mode=auto/enabled/disabled`；`dtype=auto/fp16/bf16`，根据设备解析 |
| `execution.input_size` | `{"width": W, "height": H}` |
| `parameters` | 按当前 `task_type / model_type` 解析的严格参数对象 |
| `display_name` | 可选，最大 256 字符 |

单任务不再接收 `gpu_count`。当前训练架构是一任务一设备；设备选择由 `parameters.runtime.device` 表达，多卡并发由 worker 的设备租约调度，不等于单任务 DDP。

## 参数分组

`parameters` 只包含当前模型实际需要的分组：

| 分组 | 用途 |
| --- | --- |
| `runtime` | 单设备选择、随机种子、DataLoader worker 和预取参数 |
| `data` | 模型特有的样本资源上限，目前只用于 YOLOX 单图标签上限 |
| `optimization` | optimizer、学习率、weight decay、学习率调度和梯度裁剪 |
| `loss` | 当前任务实际开放的损失权重 |
| `matching` | YOLO 正样本匹配或 RF-DETR Hungarian matching 参数 |
| `evaluation` | 训练期验证阈值和最大检测数 |
| `augmentation` | 当前任务的增强参数和总开关 |
| `advanced` | 不属于通用优化器或增强的模型行为参数 |
| `model` | 异常检测模型专属参数（如记忆库采样、原型数量、潜空间维度、零样本标定方式等） |
| `center_crop` / `tiling` | 异常检测可选中心裁剪与高分辨率外部滑窗切片配置 |

公开 schema 统一设置 `additionalProperties=false`。字段拼写错误、模型族不匹配或旧扁平字段会返回 422，不会进入队列。

## 支持矩阵

| 任务 | 模型 | 参数 schema |
| --- | --- | --- |
| detection | YOLOX | `YoloXDetectionTrainingParameters` |
| detection | YOLOv8 / YOLO11 | `YoloDetectionTrainingParameters` |
| detection | YOLO26 | `Yolo26DetectionTrainingParameters` |
| detection | RF-DETR | `RfdetrDetectionTrainingParameters` |
| classification | YOLOv8 / YOLO11 / YOLO26 | `YoloClassificationTrainingParameters` |
| segmentation | YOLOv8 / YOLO11 | `YoloSegmentationTrainingParameters` |
| segmentation | YOLO26 | `Yolo26SegmentationTrainingParameters` |
| segmentation | RF-DETR | `RfdetrSegmentationTrainingParameters` |
| pose | YOLOv8 / YOLO11 | `YoloPoseTrainingParameters` |
| pose | YOLO26 | `Yolo26PoseTrainingParameters` |
| OBB | YOLOv8 / YOLO11 | `YoloObbTrainingParameters` |
| OBB | YOLO26 | `Yolo26ObbTrainingParameters` |
| anomaly | PatchCore | `PatchcoreTrainingParameters` |
| anomaly | MH-PatchCore | `MHPatchcoreTrainingParameters` |
| anomaly | EfficientAD | `EfficientAdTrainingParameters` |
| anomaly | SuperSimpleNet | `SupersimplenetTrainingParameters` |
| anomaly | Dinomaly | `DinomalyTrainingParameters` |
| anomaly | INP-Former | `InpFormerTrainingParameters` |
| anomaly | FRE | `FreTrainingParameters` |
| anomaly | FoundAD | `FoundAdTrainingParameters` |
| anomaly | AnomalyVFM | `AnomalyVfmTrainingParameters` |
| anomaly | GLASS | `GlassTrainingParameters` |

完整机器可读目录由 `GET /api/v1/models/training-parameter-schemas` 返回。目录包含 28 个 `task_type / model_type` 组合（18 个传统视觉组合 + 10 个异常检测组合）、JSON Schema、默认参数、`numeric_fields` 数值输入规格和 `capabilities` 能力声明，供前端、SDK 和外部集成读取。前端运行时以该目录为数值范围、步长、默认值和后处理能力的唯一来源；页面内只保留标签、分组、选项和依赖关系等展示规则。`capabilities.postprocess_mode` 区分 `nms`、`end_to_end`、`set_prediction`、`classification` 和 `anomaly_threshold`，`supports_nms_threshold=false` 时前端不得展示或提交 NMS 参数。异常检测任务中除 `efficient-ad` 固定批大小 `1` 外均支持显存占比 AutoBatch 与首轮 CUDA OOM 折半降批；`anomalyvfm` 只读锁定 `execution.max_epochs=1`（零样本单遍标定，不训练权重）。

## 数值输入精度

每个公开数值字段都必须声明确定的输入网格。JSON Schema 使用 `multipleOf` 表达 API 精度，`numeric_fields[].step` 使用相同值表达浏览器输入步长。禁止用 `step=any` 绕过精度校验，也禁止用任意 epsilon 伪造 `gt=0` 的输入下限。

`numeric_fields` 中每个字段包含：

| 字段 | 含义 |
| --- | --- |
| `key` | 前端表单使用的稳定扁平字段名 |
| `schema_path` | 字段在严格分组参数中的完整路径 |
| `value_kind` | `int` 或 `float` |
| `minimum` / `maximum` | 页面和 API 共用的闭区间 |
| `step` | 页面步进值，与 JSON Schema `multipleOf` 一致 |
| `decimals` | 展示该步长所需的小数位数 |
| `default_value` | 当前模型和任务的表单默认值 |

当执行 schema 允许 `null`，但页面仍需要稳定初值时，初值通过字段的 `x-ui-default` JSON Schema 扩展声明；目录构建器统一读取该元数据，不按字段名写特殊分支。当前 `optimizer=auto` 下的 YOLO 学习率使用这一规则，提交时仍按优化器条件决定是否进入执行参数。

当前精度规则按参数语义确定，不按区间宽度简单推算：

| 参数类别 | 步长 |
| --- | ---: |
| epoch、worker、标签数、top-k、检测数 | `1` |
| loss、matching、角度、gradient clip | `0.1` |
| 概率、普通比例、MixUp scale | `0.01` |
| HSV hue gain | `0.001` |
| detection 高精度置信度 | `0.001` |
| perspective、weight decay、最小学习率比例 | `0.0001` |
| YOLO 学习率 | `0.00001` |
| RF-DETR 学习率 | `0.000001` |

严格正缩放区间的最小可输入值为 `0.01`，步长同为 `0.01`。因此 `0.5`、`0.51` 和 `1.5` 都是有效值，`0`、`0.505` 和超出范围的值会在浏览器和任务入队前得到一致拒绝。新增数值字段时，目录构建和测试会拒绝缺少闭区间、步长、默认值或前端字段映射的实现。

## 通用运行参数

YOLO 主线支持：

- `device=auto | cpu | cuda | cuda:<index>`
- `seed=0..4294967295`
- `num_workers=0..64`
- `prefetch_factor=1..32`
- `pin_memory`
- `persistent_workers`

`num_workers=0` 时禁止 `persistent_workers=true`。RF-DETR 当前只公开 `device` 和 `num_workers`；YOLOX 默认 `num_workers=0`，避免 Windows queue worker 再次 spawn 时引入不可序列化上下文。

## 优化器规则

异常检测训练按实际参数更新步数调度学习率。固定批量训练时，总步数为总轮数乘以每轮批次数，调整批量也会改变调度进度。

| 模型 | 优化器 | 默认学习率 | 默认权重衰减 | 调度 |
| --- | --- | ---: | ---: | --- |
| EfficientAD | Adam | 0.0001 | 0.00001 | 完成约 95% 的更新后，学习率降为原来的 10% |
| Dinomaly | StableAdamW，`eps=1e-8` | 0.002 | 0.0001 | 预热后余弦衰减 |
| INP-Former | StableAdamW，`eps=1e-10` | 0.001 | 0.0001 | 预热后余弦衰减 |

Dinomaly 和 INP-Former 的预热步数取 `min(100, 总步数 // 4)`。总步数不足 4 时直接使用配置的学习率开始更新，避免仅有的一步停留在零学习率。INP-Former 的初始化、梯度裁剪与优化使用相同的模块顺序。上述规则只影响新训练，已有模型的推理和标定格式保持不变。

### Dinomaly 和 INP-Former 训练精度

工作台的「训练精度」复用训练请求中的 `execution.amp`。自动批量探测和正式训练使用同一计算精度。权重、验证标定和导出精度不随训练精度切换。

| 工作台选项 | mode | dtype | 执行条件 |
| --- | --- | --- | --- |
| 自动（默认） | auto | auto | 目标 CUDA 设备原生支持 BF16 时使用混合精度，其他情况使用 FP32 |
| FP32 | disabled | auto | 不启用自动混合精度 |
| BF16 混合精度 | enabled | bf16 | 仅限支持原生 BF16 的 CUDA 设备 |

选择 CPU 时工作台只提供自动和 FP32。显式请求 BF16 且指定 CPU 会在提交时被拒绝。自动选卡后发现设备不支持显式请求的 BF16 时，训练器在加载模型前报错。两类模型均拒绝 FP16。训练产物 `training_metrics.json` 的 `fit_metrics.requested_precision` 和 `fit_metrics.training_precision` 分别记录请求值和实际计算模式。固定种子只能控制随机序列，不能保证 GPU 每次反向计算逐位相同。

### 异常检测的权重选择和验证记录

EfficientAD、SuperSimpleNet、Dinomaly、INP-Former、FRE、FoundAD 和 GLASS 可在训练向导的「保存权重」中选择规则。API 字段为 `parameters.model.checkpoint_selection`。PatchCore、MH-PatchCore 和 AnomalyVFM 不提供选轮。

| 值 | 交付权重 | 验证要求 |
| --- | --- | --- |
| `last`（默认） | 末轮 | 沿用原标定流程。Dinomaly 和 INP-Former 有正常、异常两类验证图时另记整图 AUROC |
| `image_auroc` | 原始整图分数的验证 AUROC 最高轮 | 独立的 `val` 同时含正常图和异常图 |
| `pixel_f1` | 验证像素 F1 最高轮 | 同上，且每张验证异常图有非空掩膜 |

异常检测任务的预检和提交共用数据来源检查。直接指定数据集版本时，按版本中的样本检查。选择导出时，核对项目、版本、清单和文件。除零样本模型 AnomalyVFM 外，训练集至少需要一张正常图。按指标选轮还会检查验证集的标签，按像素 F1 选轮会检查掩膜声明。Worker 在训练前解码掩膜并检查有效区域。

按指标选轮时，`execution.validation.interval_epochs` 必须为小于训练轮数的正整数。按间隔验证，并始终包含末轮。同分取最早一轮。验证样本的标识和图像路径不得与训练、测试集重复。测试集回退和纯正常标定不能用于选轮。像素 F1 使用各轮独立标定后的原图掩膜累计计算，正常图上的误报也计入分母。选择整图 AUROC 时不保证固定工作点的误报、漏检最少。

选轮额外占用验证时间和至多一份持续保留的 CPU 权重快照。训练完成后恢复选中轮的参数和缓冲区，并用对应权重标定后交付。工作台展示最佳指标及保存轮次。训练指标文件的 `fit_metrics` 下记录 `validation_history`、`best_validation`、`checkpoint_selection` 和 `checkpoint_epoch`，只在实际执行轮间验证时写入。建议用独立测试集核对交付效果。

异常评估的「掩膜命中」按图片计数。分母为具有非空缺陷区域标注的图片数量，分子为最终输出掩膜与标注重叠至少一个像素的图片数量。缺失或空白标注不计入分母。报告总览和 `per_defect_metrics` 增加 `mask_overlap.hits`、`mask_overlap.total`，无有效标注时为 `null`。整图检出、掩膜命中和像素 F1 分别反映判定、是否覆盖缺陷及覆盖质量。

YOLOv8、YOLO11、YOLO26 支持：

- `optimizer=auto | musgd | sgd | adamw | adam | nadam | radam | rmsprop`
- `learning_rate`
- `weight_decay`
- `min_lr_ratio`
- `grad_clip_norm`

`optimizer=auto` 由 runner 根据类别数、batch 和迭代量解析，不接受伪 `learning_rate`。显式 optimizer 必须同时指定大于 0 的 `learning_rate`。

YOLOX 的基础学习率和 optimizer 按 reference 实现由 batch size 解析，公开协议只提供实际生效的 `warmup_epochs`、`no_aug_epochs`、`min_lr_ratio` 和 `ema`。短训练会把未显式填写的默认 warmup/no-aug 解析成可执行值并写入任务；显式提交的不可能调度会直接拒绝。

YOLOX 的轮数约束为 `warmup_epochs < execution.max_epochs`，且
`warmup_epochs + no_aug_epochs < execution.max_epochs`。页面已填写的默认值也属于显式值，
修改总轮数不会静默改写它们。例如 `20/5/15` 不合法，`20/2/3` 合法。
关闭增强时 `no_aug_epochs` 解析为 `0`，但 warmup 约束仍然生效。
前端在提交前校验；API 对冲突返回 422，不创建任务。

RF-DETR 支持 `learning_rate`、`weight_decay`、`lr_scheduler=step | cosine`、`min_lr_ratio` 和 `grad_accum_steps`。`min_lr_ratio` 只在 cosine 下进入执行配置，step 模式不会保存无效字段。

### YOLOX AutoBatch

CUDA AutoBatch 使用带合成 targets 的真实训练 loss 执行 forward/backward，
不能在训练模式下只调用 `model(images)`。探针按 `max_labels_per_image` 构造有界标签，
使用配置允许的最大多尺度尺寸，并计入 L1 尾段；正式训练仍使用真实标注和原始输入尺寸配置。
探针不执行 optimizer step，暂时冻结 BatchNorm 统计量；完成或异常退出时恢复各模块训练标志、
L1 标志并清理梯度与临时张量。固定 batch、CPU fallback 和 checkpoint resume 不额外执行 CUDA 探针。
AutoBatch 是启动时显存估计，不保证其他进程改变显存占用后仍然不发生 OOM；现有首轮 OOM 降批策略保持不变。

### 可公开的校验原因

错误仍使用统一 `error` 结构及 `request_validation_failed` code。
`error.details.errors[]` 固定包含 `path`、`rule`、`reason`；以下 rule 使用固定安全文案，
不回显 Pydantic 的原始 `msg`、`input` 或 `ctx`。页面按 rule 翻译成中、英、日、韩四种语言。

| rule | 含义 |
| --- | --- |
| `yolox_warmup_epochs_invalid` | Warmup 必须小于总轮数 |
| `yolox_epoch_schedule_invalid` | Warmup 与 no-aug 之和必须小于总轮数 |
| `training_range_order_invalid` | 范围最小值不得大于最大值 |

未列入安全文案目录的校验错误保留通用提示，不直接展示异常字符串。

## 数据增强隔离

### YOLO detection / segmentation / pose / OBB

公开字段包括水平翻转概率，独立的 HSV hue/saturation/value gain，Mosaic 概率、MixUp 概率、随机仿射、透视、最后关闭 Mosaic 的 epoch 数和多尺度训练。Mosaic 的几何缩放由当前模型仿射 `scale` 唯一控制，不再公开未被 runner 使用的 `mosaic_scale`。普通 YOLO 的 MixUp 与 reference 一致：两路样本分别完成 Mosaic/LetterBox 和 RandomPerspective 后，以 `Beta(32, 32)` 权重混合，不公开 reference 中不存在的 `mixup_scale`。MixUp 是否执行只由 `mixup_probability` 控制，`0` 表示关闭，不再保留与概率重复的 `mixup_enabled`。HSV 三个 gain 分别进入色相、饱和度和明度扰动，不再用一个 `hsv_probability` 同时替代强度和触发概率。

`augmentation.enabled=false` 会生成确定性执行配置，Mosaic、MixUp、随机仿射、HSV、翻转和多尺度训练全部关闭。

### RF-DETR detection / segmentation

RF-DETR 的增强预设、`scale_jitter`、`multi_scale` 和增强执行后端分别建模。`scale_jitter=true` 与参考实现一致，在直接 resize 与 resize→crop→resize 之间随机选择；关闭时只保留直接 resize。该开关不替代 `multi_scale`：前者控制随机裁剪分支，后者控制候选训练分辨率。`augmentation.enabled=false` 关闭颜色和几何增强预设，`scale_jitter` 仍按自己的显式值执行，避免一个总开关悄悄覆盖独立参数。

### YOLOX detection

YOLOX 使用独立增强 schema，保留 reference 默认 Mosaic scale、MixUp scale 和 `multiscale_range`。它不复用 YOLO 主线的 affine/multi-scale 字段名称。

默认值为 Mosaic/MixUp/HSV 概率 `1`、水平翻转概率 `0.5`、Mosaic scale `0.1..2.0`、
MixUp scale `0.5..1.5`、旋转 `10°`、平移比例 `0.1`、错切 `2°`、多尺度范围 `5`。
多尺度生成的高宽下限为 `64`，均保持 `32` 的倍数；避免小输入配合单张批次时
生成 `1×1` 特征图而导致 BatchNorm 失败。AutoBatch 探针覆盖同一尺寸上界，
标准 `640×640` 输入仍按 `480..800` 采样；关闭多尺度不修改请求尺寸。
这些是通用检测训练起点，不是工业条码数据的最佳精度保证。小目标可能被强缩放或裁剪削弱，
应通过同一数据划分上的验证结果决定是否减弱增强，不能只凭一次短训练自动修改全局默认值。

### Classification

classification 使用图像级增强协议：

- 水平翻转
- `crop_mode=none | random_resized_crop`
- crop scale 区间
- `auto_augment=none | randaugment | autoaugment | augmix`
- 手工 rotation、translation、affine scale 和颜色增强
- Random Erasing

启用 AutoAugment 策略时，手工仿射和颜色字段会被执行层忽略，因此 API 禁止同时提交非中性手工值。`enabled=false` 只保留确定性 resize/center crop/normalize。

### RF-DETR

RF-DETR 不接收 YOLO 增强字段，使用：

- `preset=default | conservative | aggressive | aerial | industrial`
- `backend=cpu | auto | gpu`
- `enabled`

任意自定义 `aug_config` 不属于公开 v1 协议，避免未审计任意结构绕过参数校验。

## 验证指标与 best checkpoint

YOLOX、YOLOv8、YOLO11 和 YOLO26 detection 统一从真实 `pycocotools.COCOeval.eval["precision"]` 提取 AP。AP50 和 AP50-95 必须使用同一个显式 `maxDets` 切片，不能读取把 `maxDets=100` 写死的 `stats[0] / stats[1]`。无检测结果按 0 处理；有评估结果但 precision 张量缺失或无有效单元时直接报错，不能把 `-1` 当成质量指标。

所有任务的 best checkpoint 只接受业务范围内的有限指标。负数、NaN 和正负 Infinity 不参与比较；新指标必须严格优于历史值才会更新 best，平值保留原 checkpoint。latest/savepoint 仍按训练控制策略独立保存，不改变历史 best 的追溯语义。

## 任务差异

- YOLO detection：开放 detection loss、matching、evaluation 和完整增强。
- YOLO segmentation：在 detection loss 基础上增加独立 `mask_weight`；默认值为 `7.5`，与参考实现使用 `box` gain 缩放 mask loss 的行为一致，调整后只影响 mask 分量。
- YOLO pose：增加 `keypoint_weight` 和关键点验证置信度。
- YOLO OBB：当前 runner 的类别、box、DFL、angle 和 matching 参数仍由模型 core 固定，因此公开接口不提供这些无效字段；只开放真实生效的优化器、验证阈值和增强。
- YOLO26 detection / segmentation / pose / OBB：使用 end-to-end 后处理，不公开 NMS threshold。YOLOv8 / YOLO11 对应任务仍使用 NMS。YOLO26 Detect head 的 `reg_max=1`，第三项框回归 loss 按参考实现公开为 `l1_loss`，表单显示“L1 框回归损失权重”；YOLOv8 / YOLO11 的对应项才是 `dfl_loss`。能力目录通过 `distribution_loss_name` 明确返回该差异。
- RF-DETR segmentation：在 RF-DETR detection loss 基础上增加 mask CE/Dice 权重。

## 数值和资源边界

- 所有 float 禁止 NaN 和正负 Infinity。
- YOLO 学习率范围为 `0.00001..1`，RF-DETR 学习率范围为 `0.000001..1`。
- weight decay 和最小学习率比例限制在 `0..1`。
- 概率和置信度限制在 `0..1`。
- DataLoader worker 最大 64，预取因子最大 32。
- gradient accumulation 最大 1024。
- 匹配 top-k 最大 1000。
- RF-DETR 验证最大检测数限制在 `100..10000`。
- loss/cost 权重限制在 `0..1000`。

这些边界用于阻止长期运行中的整数无界增长、异常显存/内存放大和非有限值污染指标。模型输入尺寸的几何与对齐规则见 [模型训练输入尺寸规则](input-sizes.md)。

训练页的 `train_metrics` 始终表示完整 epoch 的样本加权均值；正在执行的单个 batch 指标只写入 `batch_metrics`，不得覆盖 epoch 历史。未执行验证的 epoch 不清空最近一次 `validation_metrics` 和当前验证指标，页面刷新不会在有效数值与空值之间跳变。各 loss 分量按参考实现的 gain 加权后展示，总 loss 去除只用于反向传播的 batch-size 倍数。YOLO26 end-to-end 的总 loss 同时包含 one-to-many 与 one-to-one 分支，公开分量使用参考实现的 one-to-one 口径，因此总 loss 不要求等于页面分量的简单相加。

## 执行与追溯

API schema 在任务入队前完成校验。应用服务调用 `to_execution_options()`，把分组字段一次性映射为具体 runner 的配置键。runner 配置、解析后的默认值、设备租约结果、增强摘要、训练指标、验证指标、test 指标和 checkpoint 均写入任务或模型产物，用于复查和恢复训练。

公开协议不直接依赖 `projectsrc/` 中的参考代码。新增模型或任务时必须先登记新的参数 schema 和支持矩阵，再实现执行映射、OpenAPI/目录测试、runner 消费测试和前端表单。
