# Detection Training 接口文档

## 文档目的

本文档用于说明当前已经公开的 detection training 创建、列表、详情、训练控制和训练输出读取接口，以及 DatasetExport 在训练创建链路中的输入边界语义。本文中的请求示例统一使用 `model_type=yolox`。

当前这一版已经公开训练后全链路，并把训练输出文件目录、训练摘要、验证结果、评估结果、转换结果和部署推理接口作为正式查询面。

当前仓库已经把 detection 训练、验证、评估、转换、部署与推理统一到 `/api/v1/models/detection/*`。本页继续保留 YOLOX 作为示例模型族，用来说明统一 detection 控制面的字段和调用顺序；其他 detection 模型也走同一路由，通过 `model_type` 区分。

## 适用范围

- detection training 任务创建接口（示例使用 `model_type=yolox`）
- detection training 列表、详情与训练控制接口（示例使用 `model_type=yolox`）
- 训练指标、验证指标和统一输出文件读取接口
- dataset_export_id 与 manifest_object_key 的解析规则
- 训练后验证、评估、转换、部署与推理链路
- 当前 scope 要求
- 当前能力边界

## 接口入口

- FastAPI Swagger UI：/docs
- FastAPI OpenAPI JSON：/openapi.json
- 版本前缀：/api/v1
- 资源分组：/models

## 鉴权规则

### 最小请求头

- Authorization: Bearer <token>
- 使用当前环境实际 Bearer token

### scope 要求

- datasets:read
- tasks:read
- tasks:write
- 如需先查询可用 warm start 来源，还需要 models:read 访问平台基础模型接口

## 接口清单

### GET /api/v1/models/training-worker/status

查询训练 Worker 的当前心跳，需要 `tasks:read` 权限，适用于全部训练任务类型。响应为 `{"status":"ready"}`、`{"status":"starting"}` 或 `{"status":"unavailable"}`。`ready` 表示训练 Worker 可以领取任务，实际开始时间取决于队列和可用资源。

### POST /api/v1/models/detection/training-tasks

创建一个以 DatasetExport 为唯一输入边界的 detection 训练任务，并按 `model_type` 提交到对应模型训练队列。

当前公开入口统一是 `/api/v1/models/detection/training-tasks`，但内部 worker kind、队列和 runner 仍按模型隔离。YOLOX 示例会返回 `yolox-training` / `yolox-trainings` 这类模型专属名字；YOLOv8、YOLO11、YOLO26、RF-DETR 会返回各自的训练队列名字。YOLO26 的第三项框回归指标按 reference 命名为 `l1_loss`，不能标成 YOLOv8 / YOLO11 使用的 `dfl_loss`。

训练链顺序图与常见失败分支见 [docs/architecture/execution-sequences.md](../architecture/execution-sequences.md)。

#### Content-Type

- application/json

#### 请求体字段

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| project_id | string | 是 | 所属 Project id。 |
| dataset_export_id | string \| null | 否 | 训练输入使用的 DatasetExport id。 |
| dataset_export_manifest_key | string \| null | 否 | 训练输入使用的导出 manifest object key。 |
| recipe_id | string | 是 | 训练 recipe id。 |
| model_scale | string | 是 | 训练目标的模型 scale。 |
| output_model_name | string | 是 | 训练完成后要登记的模型名。 |
| warm_start_model_version_id | string \| null | 否 | warm start 使用的 ModelVersion id；当前会真实沿 ModelVersion -> ModelFile -> checkpoint 链路加载来源权重。该 ModelVersion 可以来自历史训练产出，也可以来自平台级预训练模型目录。 |
| execution | object | 否 | 公共执行策略；未填写时使用默认策略。 |
| execution.validation.interval_epochs | integer | 否 | 验证间隔，默认 5；最后一轮始终评估。 |
| execution.max_epochs | integer | 否 | 最大训练轮数，默认 100。 |
| execution.batch | object | 否 | 默认 AutoBatch；固定模式使用 `{"mode":"fixed","size":8}`。 |
| execution.amp | object | 否 | 默认自动混合精度，模式为 auto/enabled/disabled；dtype 为 auto/fp16/bf16。 |
| execution.input_size | object \| null | 否 | 训练输入尺寸，例如 `{"width":640,"height":384}`；未指定时默认宽高均为 640。 |
| parameters | object | 是 | 按 `model_type` 选择的严格参数对象；未填写内部字段时使用该模型默认值。 |
| display_name | string | 否 | 可选的任务展示名称。 |

#### parameters 示例

YOLOX 参数分为 runtime、data、optimization、evaluation 和 augmentation：

```json
{
  "parameters": {
    "runtime": {
      "device": "cuda:0",
      "seed": 42,
      "num_workers": 0
    },
    "data": {
      "max_labels_per_image": 120
    },
    "optimization": {
      "warmup_epochs": 5,
      "no_aug_epochs": 15,
      "min_lr_ratio": 0.05,
      "ema": true
    },
    "evaluation": {
      "confidence_threshold": 0.01,
      "nms_threshold": 0.65
    },
    "augmentation": {
      "enabled": false
    }
  }
}
```

YOLOv8、YOLO11、YOLO26 和 RF-DETR 使用不同 schema。完整默认值、数值范围、输入步长和后处理能力由 `GET /api/v1/models/training-parameter-schemas` 的 `default_parameters`、`parameter_schema`、`numeric_fields` 和 `capabilities` 提供；其中 `numeric_fields[].step` 与 JSON Schema `multipleOf` 一致。YOLO26 detection 是 end-to-end 模型，`supports_nms_threshold=false`，因此训练参数不接受 NMS threshold。Swagger 和 [训练参数协议](../reference/models/training-parameters.md) 提供同一规则的说明。未知分组、未知字段、其他模型族的字段、超出步长精度的数值和旧扁平参数会在入队前返回 422。

当前架构固定为一任务一设备。`parameters.runtime.device` 选择 CPU 或单张 GPU，多任务 GPU 调度由 worker 设备租约负责；创建请求不再接收 `gpu_count`。

API 不假定 Worker 的硬件，不注入 `gpu_count=1`。新任务不指定请求 GPU 数量
（快照中为空或省略）；实际设备以 `metadata.training_device_assignment` 和执行
摘要为准。YOLO 系列摘要包含 `device/gpu_count`，RF-DETR 的实际设备在
`training_summary.training_config.device`。旧任务保留创建时的请求，不改写历史。

YOLOX 显式轮数必须满足 `warmup_epochs + no_aug_epochs < execution.max_epochs`。
例如总轮数 20、Warmup 5、no-aug 15 会在入队前返回 422；可显式调整为 20/2/3。
错误的具体安全原因在 `error.details.errors[]` 中，轮数和范围规则见
[训练参数协议](../reference/models/training-parameters.md#可公开的校验原因)。
CUDA AutoBatch 使用带 targets 的训练 loss 探针，不改变正常训练和验证的输入输出协议。

#### warm_start_model_version_id 说明

- warm start 表示本次训练不会从随机初始化开始，而是先加载一个已有 ModelVersion 对应的 checkpoint，再基于当前 DatasetExport 继续训练。
- warm_start_model_version_id 表示这次训练要使用哪一个已有 ModelVersion 作为初始权重来源。
- 当前项目里使用 warm start 的主要目的有三类：
  - 以平台基础预训练模型作为训练底座，再针对当前数据集做微调。
  - 以历史训练产出的 ModelVersion 作为起点，继续追加训练、补数据重训或阶段性迭代。
  - 为训练结果保留清晰的版本血缘，明确当前产出是从哪个旧版本继续演化出来的。
- 当前服务会按 ModelVersion -> ModelFile -> checkpoint 的链路解析这个参数，并把对应 checkpoint 真实加载到训练模型中。
- 当前可用来源分两类：
  - 当前 Project 自己已有的历史训练产出。
  - 平台基础模型目录中登记的 pretrained-reference ModelVersion。
- 当使用平台基础模型做 warm start 时，推荐先调用 GET /api/v1/models/platform-base 或 GET /api/v1/models/platform-base/{model_id}，再把 available_versions[].model_version_id 填入这个字段。

#### execution.validation.interval_epochs 说明

- `execution.validation.interval_epochs` 表示“每隔多少个 epoch 才做一次真实验证评估”，默认值为 5。
- 真实验证评估会在验证集上计算 validation loss，并额外执行一次 COCO mAP 评估，当前会回写 map50 与 map50_95。
- 即使当前 epoch 不满足整除条件，最后一轮也会强制执行一次评估，确保训练结束时一定产出最新验证结果。

#### 当前默认训练配置

- `execution.input_size` 未显式指定时，真实训练默认使用 `{"width": 640, "height": 640}`。
- 公开 API、任务快照、ModelVersion 和部署响应均使用 `width / height` 对象；模型 core 内部才转换为 `(height, width)`。
- `execution.amp` 未显式指定时，按设备自动解析；关闭 AMP 使用 FP32。
- parameters 内未显式指定的字段按对应模型 schema 固化默认值；`augmentation.enabled=false` 会关闭该模型的全部随机增强。
- YOLOX 的 `parameters.runtime.seed` 控制 Torch 和 Python/NumPy 增强随机源；
  DataLoader 子进程使用 PyTorch 分配的独立种子。相同环境、数据和配置的串行训练
  可用于重复性对照，不承诺跨设备/版本或暂停恢复后逐位复现，也不强制切换慢速
  确定性 CUDA 算法。该修复不改变参数格式、默认增强概率和推理预处理。
- 显式 `cpu` 使用 CPU；`auto` 仅在 Worker 没有可见 CUDA 设备时选择 CPU。
  显式 `cuda/cuda:n` 不可用时明确失败；GPU 被占用时遵守已有租约规则，
  不隐式改用 CPU。CPU 主要用于最小硬件支持和开发环境验证，训练速度会明显变慢。

#### 输入边界规则

- dataset_export_id 和 dataset_export_manifest_key 至少需要提供一个。
- 如果两者都提供，服务会校验它们是否解析到同一个 DatasetExport。
- 训练创建只接受 completed 状态且具备 manifest_object_key 的 DatasetExport。

#### 成功响应

- 状态码：202 Accepted

```json
{
  "task_id": "task-5b6b31a7f8de",
  "status": "queued",
  "queue_name": "yolox-trainings",
  "queue_task_id": "queue-task-07ac50f4c978",
  "dataset_export_id": "dataset-export-553f95f566af",
  "dataset_export_manifest_key": "projects/project-1/datasets/dataset-1/exports/dataset-export-553f95f566af/manifest.json",
  "dataset_version_id": "dataset-version-1",
  "format_id": "coco-detection-v1"
}
```

### GET /api/v1/models/detection/training-tasks

按 Project 和 DatasetExport 边界列出当前可见的 detection 训练任务。

#### 查询参数

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| project_id | string \| null | 条件必填 | 当请求头没有 project_ids 时必须显式提供。 |
| state | string \| null | 否 | 训练任务状态。 |
| created_by | string \| null | 否 | 提交主体 id。 |
| dataset_export_id | string \| null | 否 | 按 DatasetExport id 过滤。 |
| dataset_export_manifest_key | string \| null | 否 | 按 manifest object key 过滤。 |
| limit | integer | 否 | 最大返回数量，默认 100。 |

#### 列表场景

- DatasetExport 详情页拿到 dataset_export_id 后，可以直接调用这个接口查询关联训练任务。
- 前端任务面板可以按 state 或 created_by 继续做局部过滤。
- 已完成任务，或已经在 `save` / `pause` 的 epoch 边界成功落盘 latest checkpoint 的任务，会在顶层直接返回 model_version_id，前端可以据此跳转模型详情、人工验证或转换链路。
- 如果任务已经完成且同时存在 latest checkpoint 版本，顶层 `model_version_id` 表示自动登记的 best checkpoint 版本，`latest_checkpoint_model_version_id` 表示 latest checkpoint 的固定版本；validation-sessions 应优先使用后者。
- 列表响应当前还会直接公开 gpu_count、precision、output_object_prefix、checkpoint_object_key、latest_checkpoint_object_key、metrics_object_key、validation_metrics_object_key、summary_object_key，便于训练卡片直接显示配置和输出文件入口。
- output_object_prefix 在 running 阶段就会进入顶层响应，不再只存在于 metadata。

### GET /api/v1/models/detection/training-tasks/{task_id}

返回一条 detection 训练任务详情。

#### 查询参数

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| include_events | boolean | 否 | 是否返回任务事件列表，默认 false。 |

- 默认返回轻量详情，不带 events；只有在确实需要完整历史事件流时再显式传 `include_events=true`。

#### 当前详情重点字段

- task_spec：训练请求规格快照
- dataset_export_id：平台资源边界
- dataset_export_manifest_key：执行文件边界
- model_version_id：训练输出登记后的顶层 ModelVersion id
- latest_checkpoint_model_version_id：latest checkpoint 自动或手动登记得到的固定 ModelVersion id
- output_object_prefix：当前训练输出目录前缀
- checkpoint_object_key：当前训练最佳 checkpoint 文件
- latest_checkpoint_object_key：当前训练结束时的最新 checkpoint
- metrics_object_key：当前训练指标文件
- validation_metrics_object_key：当前训练验证指标文件
- summary_object_key：当前训练摘要文件
- training_summary：当前训练摘要
- events：任务事件流

#### 当前运行期进度回写

- 任务进入 running 后，顶层 output_object_prefix 会立即可见，前端可以直接定位当前训练目录。
- running 阶段会提前公开 output_object_prefix、checkpoint_object_key、latest_checkpoint_object_key、metrics_object_key、validation_metrics_object_key 和 summary_object_key。
- 训练过程会继续按 epoch 增量写 train-metrics.json；当当前轮执行了真实验证评估时，也会同步刷新 validation-metrics.json。
- 当前运行期的实时指标仍会同步回写到 task.progress；如果需要把 checkpoint 落盘用于人工验证，应调用手动保存或暂停接口。
- 当 save 或 pause 在 epoch 边界真正生效时，服务会和 latest checkpoint 一起写出 labels.txt，这样自动生成的 latest checkpoint 版本可以直接进入 validation-sessions。
- 如果需要在训练尚未完成时直接拿 latest checkpoint 进入后续验证链路，可以按 `pause 或 save -> 等待 latest_checkpoint_model_version_id 可用 -> create validation session` 的顺序调用；用于 validation-sessions 的 id 优先取 `latest_checkpoint_model_version_id`。
- 每个 epoch 完成后都会追加一条 progress 事件，并同步更新 task.progress。
- 当前 progress 负载会带 stage、percent、epoch、max_epochs、evaluation_interval、validation_ran、evaluated_epochs、current_metric_name、current_metric_value、best_metric_name、best_metric_value、train_metrics、validation_metrics。
- 当 validation_ran=true 时，validation_metrics 当前会同时携带 total_loss、iou_loss、conf_loss、cls_loss、map50、map50_95；当本轮未执行评估时，validation_metrics 会为空对象。

### POST /api/v1/models/detection/training-tasks/{task_id}/save

为 running 状态的训练任务追加一次手动保存请求。

#### 当前用途

- 训练继续执行，但会在下一个 epoch 边界把 latest checkpoint 写到磁盘。
- 同一个保存边界还会补齐 labels.txt，并自动更新 latest checkpoint 的固定 ModelVersion。
- 当前接口只负责登记 save 请求；真正的落盘发生在 worker 处理到下一轮完成时。

#### 当前返回语义

- 当前接口返回训练任务详情，而不是单独的动作回执对象。
- 调用成功后，任务通常仍处于 `running`，因为真正的保存动作要等到下一个 epoch 边界。
- 前端不应把 200 直接解释为“latest checkpoint 已经写盘完成”，而应继续观察：
  - detail 响应中的 `metadata.training_control.save_requested=true`
  - 后续 `yolox training checkpoint saved` 事件
  - `latest-checkpoint` 输出文件进入 `ready`

### POST /api/v1/models/detection/training-tasks/{task_id}/pause

为 running 状态的训练任务请求暂停。

#### 当前用途

- 服务会在下一个 epoch 边界先保存 latest checkpoint，再把任务状态切到 `paused`。
- RF-DETR detection 使用 Lightning 的真实 epoch hook 处理该控制命令；保存的是包含 optimizer、scheduler、epoch 和 global step 的 `last.ckpt`，不是仅包含模型权重的临时文件。
- 同一个暂停边界也会补齐 labels.txt，并自动更新 latest checkpoint 的固定 ModelVersion。
- `paused` 后可以基于 latest checkpoint 做人工验证或外部推理，再决定是否继续训练。

#### 当前返回语义

- 当前接口返回训练任务详情，而不是单独的动作回执对象。
- 调用成功后，任务通常仍处于 `running`，因为 pause 也是在下一个 epoch 边界才真正生效。
- 前端不应把 200 直接解释为“任务已经暂停”，而应继续观察：
  - detail 响应中的 `metadata.training_control.pause_requested=true`
  - 后续 `yolox training checkpoint saved` 事件
  - 后续 `yolox training paused` 事件
  - detail 顶层 `state` 最终切到 `paused`

### POST /api/v1/models/detection/training-tasks/{task_id}/resume

把一个 `paused` 状态的训练任务重新入队。

#### 当前用途

- 当前接口会复用同一个 task_id，并基于暂停时保存的 latest checkpoint 恢复 optimizer、已完成 epoch 和最佳指标状态。
- 成功返回后任务状态会回到 `queued`，等待 worker 继续执行剩余 epoch。

#### 当前返回语义

- 当前接口返回的是重新入队提交结果，不是训练任务详情。
- 调用成功后，前端应立即重新获取训练任务详情或列表，不能只依赖 resume 接口返回体更新页面。
- 当前 resume 的失败存在两层：
  - 接口层失败：例如任务不处于 `paused`、latest checkpoint 缺失、latest checkpoint 文件不存在。这类错误会直接返回 400。
  - worker 执行层失败：例如 latest checkpoint 损坏、resume checkpoint 内容与当前任务配置不一致。这类错误会先返回 200 并进入 `queued`，随后任务会在 worker 执行阶段进入 `failed`，并在 detail 的 `error_message` 中给出失败原因。

### POST /api/v1/models/detection/training-tasks/{task_id}/terminate

请求终止一个 `queued`、`running` 或 `paused` 状态的训练任务。

#### 当前用途

- `queued` 或 `paused` 状态下，接口会直接把任务切到 `cancelled`。
- `running` 状态下，接口先登记 terminate 请求，训练会在下一个 epoch 边界结束。
- running terminate 不会额外保存 checkpoint；当前目标是尽快结束训练并释放 worker 内的训练资源。

#### 当前返回语义

- 当前接口返回训练任务详情，而不是单独动作回执对象。
- 对 running 任务调用成功后，任务通常仍暂时处于 `running`，并通过 `control_status.status=terminate_requested` 与 `control_status.pending_action=terminate` 表示请求已经登记。
- 等待 worker 处理到下一轮边界后，任务会切到 `cancelled`，并追加 `yolox training terminated` 事件。

### DELETE /api/v1/models/detection/training-tasks/{task_id}

删除一个已经停止的训练任务。

#### 当前用途

- 用于清理已经 `succeeded`、`failed`、`cancelled` 或 `paused` 后不再保留的训练任务记录。
- 当前会同时删除任务记录、关联事件和尝试记录。
- 同时删除该任务产生且未被其他资源使用的 ModelVersion、ModelFile 和全部训练尝试目录；存在转换、部署、其他训练或 Workflow 依赖时，整个删除被阻止并列出依赖。清理失败保留恢复清单，详见[资源删除](resource-deletions.md)。

#### 当前约束

- 当前不会删除仍处于队列待执行的训练任务。
- 当前不会删除仍处于 `running` 的训练任务；应先调用 `terminate` 或等待训练自然结束。
- 如果任务输出已经被 best checkpoint 或 latest checkpoint 的固定 ModelVersion 复用，训练目录不会被一起清理。

### POST /api/v1/models/detection/training-tasks/{task_id}/register-model-version

把当前训练任务已经落盘的 latest checkpoint 手动重登记为可复用的 ModelVersion。

#### 当前用途

- 当前接口主要用于调试或验证，不再是 save/pause 后进入 validation-sessions 的必经步骤。
- 正常调用顺序是：先 `save` 或 `pause`，等待 latest checkpoint 写盘并自动生成 `latest_checkpoint_model_version_id`，然后直接创建 validation-sessions。
- 同一个训练任务只维护一个固定 latest checkpoint 版本：首次自动或手动登记创建，后续再次登记会更新已有版本，而不是新增多个版本。
- 当前自动完成态登记仍然使用训练最佳 checkpoint；latest checkpoint 则维护成另一条独立版本线。训练完成后，best checkpoint 仍通过顶层 `model_version_id` 表示，latest checkpoint 通过 `latest_checkpoint_model_version_id` 表示。

#### 当前返回语义

- 当前接口返回训练任务详情，而不是单独的动作回执对象。
- 调用成功后，未完成任务会把详情顶层 `model_version_id` 和 `training_summary.model_version_id` 回填成 latest checkpoint 的固定版本 id。
- 如果任务已经完成，顶层 `model_version_id` 会继续保持自动 best checkpoint 版本；latest checkpoint 的版本 id 通过 `latest_checkpoint_model_version_id` 和 `training_summary.latest_checkpoint_model_version_id` 暴露。
- 当前训练任务顶层 `checkpoint_object_key` 仍然保持“最佳 checkpoint”语义，不会被 latest checkpoint 覆盖；真正被登记到新 ModelVersion 的 checkpoint 来源是 `latest_checkpoint_object_key`。

## 前端交互定义

本节用于约束后续浏览器前端接入当前训练控制接口时的状态判断、轮询策略和按钮行为，避免把 save、pause、resume 误解成同步完成动作。

### 任务状态机

- `queued`：任务已创建或 resume 后已重新入队，尚未被 worker 执行。
- `running`：worker 已经开始训练。
- `paused`：任务已经在 epoch 边界完成一次保存并停止继续训练。
- `succeeded`：训练完成并已登记输出模型版本。
- `failed`：训练执行失败，失败原因写在 detail 的 `error_message`。

#### 当前控制动作对应的真实阶段

- `save`：只登记一次保存请求，真正写盘要等到下一个 epoch 边界。
- `pause`：先登记暂停请求，真正暂停也要等到下一个 epoch 边界，并且会先写 latest checkpoint。
- `resume`：把具有有效 latest checkpoint 的 paused 或 failed 任务重新放回队列；真正恢复执行要等 worker 再次开始处理。恢复从最近一次 checkpoint 的 epoch 继续，不承诺恢复到异常发生的 batch。
- `terminate`：queued 或 paused 时会直接取消；running 时先登记终止请求，等到下一个 epoch 边界结束训练。
- `delete`：只在任务已经停止后可用；同时删除未使用的训练模型产物，有外部依赖时阻止整个操作。

### 前端应读取的关键字段

- detail 顶层字段：
  - `available_actions`
  - `control_status.status`
  - `control_status.pending_action`
  - `control_status.requested_at`
  - `control_status.requested_by`
  - `control_status.last_save_at`
  - `control_status.last_save_epoch`
  - `control_status.last_save_reason`
  - `control_status.last_save_by`
  - `control_status.last_resume_at`
  - `control_status.last_resume_by`
  - `control_status.resume_count`
  - `control_status.resume_checkpoint_object_key`
  - `state`
  - `progress.stage`
  - `progress.percent`
  - `error_message`
  - `output_object_prefix`
  - `latest_checkpoint_object_key`
  - `metrics_object_key`
  - `validation_metrics_object_key`
- `metadata.training_control` 继续保留，当前更适合作为排障和事件对照字段，而不是前端主分支判断来源。

#### `available_actions` 当前取值

- `['terminate']`：任务处于 `queued`，或者 `running` 且已经登记了 `pause_requested`。
- `['save', 'pause', 'terminate']`：任务处于正常 `running`。
- `['pause', 'terminate']`：任务已经登记过一次 save，请求仍未在 epoch 边界生效，此时仍允许升级为 pause 或直接 terminate。
- `['resume', 'terminate', 'delete']`：任务处于 `paused` 且已解析到可用的 resume checkpoint object key。
- `['terminate', 'delete']`：任务处于 `paused`，但当前缺少可恢复的 latest checkpoint。
- `['delete']`：任务已经 `succeeded`、`failed` 或 `cancelled`。
- `[]`：当前不建议展示训练控制按钮。

#### `control_status` 当前取值

- `status=idle`：当前没有待生效的控制请求。
- `status=save_requested`：已经登记 save，请等待下一个 epoch 边界。
- `status=pause_requested`：已经登记 pause，请等待下一个 epoch 边界。
- `status=terminate_requested`：已经登记 terminate，请等待下一个 epoch 边界结束训练。
- `status=resume_pending`：已经登记 resume，请等待 worker 重新开始执行。

### 按钮启用规则

| 场景 | Save | Pause | Resume | Terminate | Delete | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
| `queued` | 禁用 | 禁用 | 禁用 | 启用 | 禁用 | 任务尚未进入训练执行，但允许直接取消。 |
| `running` 且无控制请求 | 启用 | 启用 | 禁用 | 启用 | 禁用 | 正常训练中。 |
| `running` 且 `control_status.status=save_requested` | 禁用 | 启用 | 禁用 | 启用 | 禁用 | 已登记 save，但仍允许升级为 pause 或 terminate。 |
| `running` 且 `control_status.status=pause_requested` | 禁用 | 禁用 | 禁用 | 启用 | 禁用 | 已登记 pause，等待 epoch 边界处理；仍允许直接 terminate。 |
| `running` 且 `control_status.status=terminate_requested` | 禁用 | 禁用 | 禁用 | 禁用 | 禁用 | 已登记 terminate，等待 epoch 边界结束训练。 |
| `paused` 且可 resume | 禁用 | 禁用 | 启用 | 启用 | 启用 | latest checkpoint 已经落盘，可继续训练或直接清理。 |
| `paused` 且不可 resume | 禁用 | 禁用 | 禁用 | 启用 | 启用 | 缺少可恢复 checkpoint，只能 terminate 或 delete。 |
| `succeeded` | 禁用 | 禁用 | 禁用 | 禁用 | 启用 | 训练已完成。 |
| `failed` | 禁用 | 禁用 | 禁用 | 禁用 | 启用 | 当前没有失败后直接 resume 的正式接口语义。 |
| `cancelled` | 禁用 | 禁用 | 禁用 | 禁用 | 启用 | 训练已取消，可继续清理记录。 |

### 页面轮询与事件订阅建议

#### 推荐最小接入方案

- 列表页：轮询 `GET /api/v1/models/detection/training-tasks?project_id=...`
- 详情页：轮询 `GET /api/v1/models/detection/training-tasks/{task_id}?include_events=false`
- 指标面板：
  - 只需要训练和验证 JSON 时，优先读 `train-metrics`、`validation-metrics`
  - 需要统一判断文件 readiness 时，优先读 `GET /output-files`

#### 推荐实时方案

- 详情页或日志面板可以额外建立 `/ws/v1/tasks/events?task_id=...` 对应的 WebSocket 订阅。
- 当前推荐策略：
  - 详情基础状态仍然走 HTTP 轮询
  - 日志流和动作完成提示走 `/ws/v1/tasks/events`
- 当前 WebSocket 支持的查询参数：
  - `task_id`：必填
  - `event_type`：可选
  - `after_cursor`：可选
  - `limit`：可选，默认 100，最大 500

#### 当前轮询注意点

- 详情接口的 `include_events` 默认值是 `false`。
- 如果页面需要完整历史事件流，应显式传 `include_events=true`，或直接改用 `/ws/v1/tasks/events` / 通用任务事件接口。
- 如果页面需要展示事件流，应优先使用 `/ws/v1/tasks/events` 或通用任务事件接口，而不是在高频轮询里反复拉完整 `events` 数组。

### 前端交互建议流程

#### Save

1. 点击 Save。
2. 调用 `POST /save`。
3. 若返回 200，页面保持 `running`，按钮切到“保存已请求”。
4. 等待 `latest-checkpoint` 进入 `ready` 或出现 `yolox training checkpoint saved` 事件。

#### Pause

1. 点击 Pause。
2. 调用 `POST /pause`。
3. 若返回 200，页面保持 `running`，按钮切到“暂停中”。
4. 等待 `yolox training checkpoint saved`。
5. 等待 `state=paused` 或 `yolox training paused` 事件。

#### Resume

1. 在 `paused` 状态点击 Resume。
2. 调用 `POST /resume`。
3. 若返回 200，立即刷新 detail 或列表，页面应切回 `queued`。
4. 等待 `yolox training resumed` 事件后再切到 `running`。
5. 如果任务后续进入 `failed`，应直接显示 detail 中的 `error_message`。

### GET /api/v1/models/detection/training-tasks/{task_id}/validation-metrics

直接通过 HTTP 返回当前训练任务最新的 validation-metrics.json 内容，而不是要求调用方去磁盘上读取文件。

#### 当前用途

- 训练完成后，前端或 Postman 可以直接轮询这个接口读取完整验证文件。
- 当 training task 已经进入评估轮时，这个接口会返回与 validation-metrics.json 一致的 JSON 内容。
- 当任务还没有产生任何验证快照时，这个接口会返回 `file_status=pending` 和空 `payload`；任务已经结束但文件缺失时仍返回 404。

#### 当前返回重点字段

- file_status：当前值为 `ready` 或 `pending`。
- task_state：当前训练任务状态，例如 `queued`、`running`、`succeeded`。
- object_key：验证指标文件 object key；输出目录尚未确定时可能为空。
- payload：验证指标文件正文；`pending` 时为空对象，`ready` 时内容与 validation-metrics.json 保持一致。

### GET /api/v1/models/detection/training-tasks/{task_id}/train-metrics

直接通过 HTTP 返回当前训练任务最新的 train-metrics.json 内容，而不是要求调用方去磁盘上读取文件。

#### 当前用途

- 训练完成后，前端或 Postman 可以直接通过这个接口读取完整训练指标摘要和 epoch_history。
- running 或 paused 阶段只要已经完成过至少一轮训练，这个接口就会返回最近一次增量写出的 train-metrics.json。
- 训练尚未生成 train metrics 文件时，这个接口不会返回 404，而是返回 `file_status=pending` 和空 `payload`，便于前端走统一分支。

#### 当前返回重点字段

- file_status：当前值为 `ready` 或 `pending`。
- task_state：当前训练任务状态，例如 `queued`、`running`、`succeeded`。
- object_key：训练指标文件 object key；输出目录尚未确定时可能为空。
- payload：训练指标快照正文；`pending` 时为空对象，`ready` 时内容与 train-metrics.json 保持一致。

### GET /api/v1/models/detection/training-tasks/{task_id}/output-files

统一列出当前训练任务所有公开的训练输出文件读取入口。

#### 当前用途

- 前端卡片、详情页和调试页面可以只轮询这一个资源组，统一判断每个文件的 `file_status`。
- 当前资源组固定返回 8 项：`train-metrics`、`validation-metrics`、`runtime-metrics`、`test-metrics`、`summary`、`labels`、`best-checkpoint`、`latest-checkpoint`。
- running 或 paused 阶段当前通常会看到 `train-metrics` 已经进入 `ready`；如果当前轮做过真实验证评估，`validation-metrics` 也会进入 `ready`。
- `latest-checkpoint` 仍然只会在手动保存、暂停或训练完成时进入 `ready`。

#### 当前返回重点字段

- file_name：训练输出文件名称。
- file_kind：当前值为 `json`、`text` 或 `checkpoint`。
- file_status：当前值为 `ready` 或 `pending`。
- task_state：当前训练任务状态。
- object_key：对应训练输出文件的 object key。
- size_bytes / updated_at：文件已经写出时返回的元数据。
- epoch：产物中可确认的最后一轮。checkpoint_role 表示产物记录的最佳或最新权重来源。没有对应记录时字段为 null。分类、分割、姿态和旋转框的训练输出接口使用相同字段。
- YOLOX、YOLOv8、YOLO11、YOLO26 和 RF-DETR 检测训练按验证集 mAP50–95 选择最佳权重，并列最高时保存最后一个达到最高分的轮次。RF-DETR 同时比较原始权重和 EMA 权重。新任务的 `best-checkpoint` 以及用该文件生成的独立 `test-metrics` 返回实际权重轮次。没有独立 test 划分时，报告的 `available` 为 false，轮次为空。历史任务的文件与已有报告保持原样。
- YOLO 分类训练的 `validation-metrics` 按样本统计验证交叉熵 `loss`。多个轮次的 Top-1 Accuracy 并列最高时，最佳权重保存最后一个并列轮次。新任务的 `best-checkpoint` 及使用该权重生成的 `test-metrics` 提供实际保存的 `epoch`，历史文件保留原始轮次。
- YOLO 实例分割、姿态估计和旋转框训练在验证轮同时记录任务损失和主指标。实例分割采用 Mask mAP50–95，姿态估计采用 OKS AP50–95，旋转框采用基于旋转框 IoU 的 mAP50–95。主指标并列最高时保存最后一个并列轮次，`best-checkpoint` 及使用该权重生成的 `test-metrics` 返回实际权重轮次。
- RF-DETR 实例分割的 `validation-metrics.epoch_history` 记录实际验证轮次，保留 `val/loss` 和执行指标评估时的 `val/segm_mAP_50_95` 等原生字段。最佳权重按掩膜 AP 选择，并列时保存最后一轮。独立测试使用该文件并记录其轮次。

### GET /api/v1/models/detection/training-tasks/{task_id}/output-files/{file_name}

读取单个训练输出文件的状态与可读内容。

#### 当前用途

- `summary`、`train-metrics`、`validation-metrics`、`runtime-metrics`、`test-metrics` 会把 JSON 内容放在 `payload`。
- `labels` 会把文本内容放在 `text_content`，并额外返回 `lines`。
- `best-checkpoint` 和 `latest-checkpoint` 当前只返回文件状态与元数据，不直接返回二进制内容。

#### file_name 取值

- `train-metrics`
- `validation-metrics`
- `runtime-metrics`
- `test-metrics`
- `summary`
- `labels`
- `best-checkpoint`
- `latest-checkpoint`

### GET /api/v1/models/{task_type}/training-tasks/{task_id}/output-files/{file_name}/download

下载任务已登记的输出文件，`task_type` 支持 `detection`、`classification`、`segmentation`、`pose` 和 `obb`。接口要求 `tasks:read` 和任务所属项目的访问权限；文件必须位于对应任务的受管目录，未生成、路径不匹配或任务不可见时返回 404。下载期间持有项目读取操作权，防止清理并发移走文件。文件处于运行任务下时仍可能被训练进程更新，下载结果不等同于完整性校验或设备兼容性检查。

#### 当前训练输出文件目录约定

- 所有当前训练输出文件都落在 task-runs/training/{task_id}/artifacts 下。
- 当前 YOLOX core 训练在训练完成时会写出：
  - checkpoints/best_ckpt.pth：按最佳指标选出的 checkpoint。
  - checkpoints/latest_ckpt.pth：训练完成时的最新 checkpoint。
  - reports/train-metrics.json：训练过程指标和 epoch_history。
  - reports/validation-metrics.json：真实验证评估摘要、evaluated_epochs 和验证 epoch_history。
  - artifacts/reports/runtime-metrics.json：YOLO detection 的 `training.runtime-metrics.v1` 有界运行时遥测快照；RF-DETR detection 沿用其 output-files/runtime-metrics.json 目录。两者都供页面刷新和任务完成后恢复吞吐、GPU/显存和 Host 阶段耗时曲线。
  - training-summary.json：训练摘要、output_files、运行设备信息和验证摘要。
  - labels.txt：当前训练输出对应的类别文件。
- 如果运行中调用手动保存或暂停，服务会提前写出 checkpoints/latest_ckpt.pth；当时 best checkpoint 是否 ready 取决于当前是否已经产生 best 指标。

#### 当前 training_summary 重点内容

- implementation_mode：当前训练执行模式，当前值为 yolox-detection-core。
- requested_device / device：请求的单设备与 worker 实际租约设备。
- requested_precision / precision：请求的 precision 与实际生效的 precision。
- device / device_ids / distributed_mode：训练运行设备信息。
- evaluation_interval：当前真实验证评估周期。
- output_files：各训练输出文件的 object key。
- validation：验证是否启用、验证 split、样本数、评估周期、已评估 epoch 列表、最佳指标、最终 map50/map50_95 摘要和验证指标文件位置。
- warm_start：warm start 来源 ModelVersion、checkpoint 存储位置和实际加载摘要。

## 预训练模型磁盘目录约定

- 当前 backend-service 启动时会自动扫描 data/files/models/pretrained/yolox/detection 下的 manifest.json。
- 推荐目录层次为 data/files/models/pretrained/yolox/detection/{model_scale}/{entry_name}。
- manifest.json 中的 model_version_id 是 warm_start_model_version_id 的稳定来源。
- 预训练目录是平台级基础资产，不绑定具体 Project，也不应放数据集 labels 文件。
- checkpoint_path 采用相对 manifest.json 的路径写法，服务启动时会自动登记为 ModelFile 引用。
- 当前也可以通过 GET /api/v1/models/platform-base 与 GET /api/v1/models/platform-base/{model_id} 查询这些平台基础模型及其 available_versions。

## dataset_export_id 与 manifest_object_key 的作用划分

- dataset_export_id：平台资源层标识。
  - 用于前端选择某个导出结果。
  - 用于详情查询、列表查询、下载、权限校验和审计。
  - 用于训练创建时表达“用哪一个导出资源作为输入”。

- manifest_object_key：执行层文件边界。
  - 用于训练 worker 直接定位导出 manifest 文件。
  - 用于脚本、批处理、离线训练器等直接消费导出文件的场景。
  - 用于把平台资源层和文件消费层解耦。

- 两者关系：
  - dataset_export_id 是资源 id。
  - manifest_object_key 是该资源在文件存储里的核心入口文件。
  - 一条完成态 DatasetExport 应稳定映射到一个 manifest_object_key。

## 场景建议

- 前端或业务 API 侧：优先传 dataset_export_id。
- worker、训练执行器或文件级脚本：优先消费 manifest_object_key。
- 当外部系统已经只持有 manifest_object_key 时，可以直接用 manifest_object_key 创建训练任务；服务会反查回对应的 DatasetExport。

## 训练后全链路：验证、评估、转换、部署与推理

当前训练链已经从早期闭环升级为完整主链路，已经打通训练后验证、评估、转换、DeploymentInstance 发布和同步 / 异步推理接口。训练详情和输出文件接口已经能稳定公开 `model_version_id`、`best/latest checkpoint`、`labels.txt`、`training-summary.json`、`train-metrics.json` 和 `validation-metrics.json`，后续链路不再依赖临时脚本或裸模型路径拼接。

### 训练输出衔接

- 训练详情已经公开 `model_version_id`，可以把训练输出正式衔接到后续模型发布、部署或验证链路。
- 训练输出资源组已经公开 `best-checkpoint`、`latest-checkpoint`、`summary`、`labels`、`train-metrics` 和 `validation-metrics` 的统一读取状态。
- backend 已经存在推理任务规格、runtime predict contract 和 inference runner contract；当前已经公开最小可用的 validation-sessions REST API，用于训练完成后，或 save/pause 自动登记 latest checkpoint 后的单图人工验证。
- 当前在线推理设计更偏向 `deployment_instance_id + input_file_id/input_uri` 模式，而不是让推理接口直接读取 DatasetVersion。

### 当前接口边界保持拆分

- 单图或少量样本的人工验证继续独立于面向正式 deployment 的在线推理任务。
- 数据集级别的回归验证、benchmark 或评估继续独立为评估任务，并显式绑定 `DatasetVersion`、`DatasetExport` 或专门的评估输入包。
- 正式在线推理继续保持和 `DeploymentInstance` 绑定，不直接暴露裸 checkpoint 路径。

### 当前人工验证接口

这一步的目标不是上线正式部署，而是让训练完成后的模型能被快速抽样验证，优先解决“这版模型看起来对不对”。当前已经公开以下资源组：

- 资源组：`/api/v1/models/detection/validation-sessions`
- 创建接口：`POST /api/v1/models/detection/validation-sessions`
- 详情接口：`GET /api/v1/models/detection/validation-sessions/{session_id}`
- 预测接口：`POST /api/v1/models/detection/validation-sessions/{session_id}/predict`

#### 当前最短联调顺序

- 训练尚未完成时：先 `pause` 或 `save`
- 轮询训练详情，确认 `latest_checkpoint_object_key` 和 `latest_checkpoint_model_version_id` 已可用
- 读取详情里的 `latest_checkpoint_model_version_id`；如果当前任务尚未完成，这个值会与顶层 `model_version_id` 相同
- 调用 `POST /api/v1/models/detection/validation-sessions` 创建人工验证 session

#### 当前创建请求字段

- `project_id`
- `model_version_id`
- `runtime_profile_id`
- `runtime_backend`
- `device_name`
- `score_threshold`
- `save_result_image`
- `extra_options`

#### 当前详情响应重点

- `session_id`
- `status`
- `model_version_id`
- `model_name`
- `model_scale`
- `input_size`
- `labels`
- `checkpoint_storage_uri`
- `last_prediction`

#### 当前预测请求字段

- `input_uri`
- `input_file_id`
- `score_threshold`
- `save_result_image`
- `extra_options`

#### 当前预测响应重点

- `detections`
- `preview_image_uri`
- `raw_result_uri`
- `input_file_id`
- `latency_ms`
- `runtime_session_info`
- `labels`

#### 当前实现边界

- 当前 runtime_backend 只支持 `pytorch`
- 当前只支持本地 `input_uri` 或本地 object key，不支持远程 URL
- `input_file_id` 现在支持 Project 公开文件 id；稳定来源可直接使用 `GET /api/v1/projects/{project_id}/files` 或 `GET /api/v1/projects/{project_id}/files/metadata` 返回的 `file_id`
- `runtime_profile_id` 当前仅作为创建参数和详情回传字段，不参与实际模型加载
- session 状态和预测结果默认写到 `runtime/validation-sessions/{session_id}/...` 下，便于先把人工验证闭环跑通

这组接口更接近现有 runtime predict contract，适合先把人工验证闭环跑通，也避免为了验证刚训练出来的模型，先被 `DeploymentInstance` 的正式发布流程卡住。

### 当前离线批量评估接口

这一步的目标是解决“这版模型相对上一版到底提升还是退化了”，它和在线推理解耦，当前已经公开以下资源组：

- 资源组：`/api/v1/models/detection/evaluation-tasks`
- 创建接口：`POST /api/v1/models/detection/evaluation-tasks`
- 提交预检：`POST /api/v1/models/detection/evaluation-tasks/preview`，返回划分、样本数、类别和执行条件。
- 列表接口：`GET /api/v1/models/detection/evaluation-tasks`
- 详情接口：`GET /api/v1/models/detection/evaluation-tasks/{task_id}`
- 报告接口：`GET /api/v1/models/detection/evaluation-tasks/{task_id}/report`
- 输出文件接口：`GET /api/v1/models/detection/evaluation-tasks/{task_id}/output-files`
- 样本快照：`GET /api/v1/models/detection/evaluation-tasks/{task_id}/samples`。使用 `issue`（`all`、`errors`、`false_negatives` 或 `false_positives`）筛选漏检与误检，`q` 按文件名搜索（不区分大小写），`class_name` 按类别筛选。先筛选，再按 `offset`、`limit` 分页。旧报告如没有匹配诊断，只支持查看全部样本和文件名搜索。
- 部分失败：缺失或无法解码的图像、无效标注逐条记录到 `failed_samples`。部分报告包含 `coverage`（`requested`、`succeeded`、`failed`、`unprocessed`）；报告指标和样本快照只使用成功样本。有成功样本时任务仍完成，页面标为“部分失败”。所有样本均不可评估，或模型运行时故障时，任务失败。
- 样本图片：`GET /api/v1/models/detection/evaluation-tasks/{task_id}/samples/{index}/image`。要求数据集读取权限。失败样本有图片记录时也可以读取原图；源文件缺失或导出被清理时返回 404。重新读取图片不更改历史报告。

新请求可在 `extra_options.split` 中显式指定 `val` 或 `test`。提交时检查划分是否存在和数据集类别顺序是否与模型一致。样本快照包括 GT 和预测框、类别及置信度，按同类别和 IoU 0.50 记录漏检和误检。早期报告可能只包含每张图的计数。

#### 当前创建请求字段

- `project_id`
- `model_version_id`
- `dataset_export_id`
- `dataset_export_manifest_key`
- `score_threshold`
- `nms_threshold`
- `save_result_package`
- `extra_options`

#### 当前列表 / 详情响应重点

- `map50`
- `map50_95`
- `per_class_metrics`
- `report_object_key`
- `detections_object_key`
- `result_package_object_key`

#### 当前 report 响应重点

- `file_status`
- `task_state`
- `object_key`
- `payload.map50`
- `payload.map50_95`
- `payload.per_class_metrics`

#### 当前 output-files 资源组

- `report`
- `detections`
- `result-package`

#### 当前实现边界

- YOLOX detection 当前支持 `coco-detection-v1` 和 `voc-detection-v1` 两种 DatasetExport 输入
- 当前评估执行复用本地 PyTorch checkpoint 和项目内 YOLOX core bbox mAP 评估逻辑；VOC 输入会先在 core 内生成评估用 COCO ground truth
- 当前 `per_class_metrics` 提供 `category_id`、`class_index`、`class_name`、`ground_truth_count`、`detection_count`、`ap50` 和 `ap50_95`
- 当前 `result-package` 为 zip 文件，包含 `report.json` 和 `detections.json`
- 当前 `save_result_package=false` 时仍会生成 report 和 detections，但不会写 zip 结果包
- 当前设备、precision、split_name 等高级运行选项仍通过 `extra_options` 传入，尚未提升为正式顶层字段

这一层应该显式绑定 `DatasetVersion` 或导出的评估输入，而不是复用在线 inference task 去跑整套回归测试。

### 当前 conversion task 接口

当前已经公开 conversion-tasks 资源，转换链路固定为 `ModelVersion -> ConversionTask -> ModelBuild`，当前先以 ONNX 主链打通最小可执行闭环，不把转换逻辑混进 training 或 deployment。

转换链顺序图与常见失败分支见 [docs/architecture/execution-sequences.md](../architecture/execution-sequences.md)。

#### 当前 conversion 资源组

- 资源组：`/api/v1/models/detection/conversion-tasks`
- 创建 ONNX 接口：`POST /api/v1/models/detection/conversion-tasks/onnx`
- 创建 optimized ONNX 接口：`POST /api/v1/models/detection/conversion-tasks/onnx-optimized`
- 创建 OpenVINO IR FP32 接口：`POST /api/v1/models/detection/conversion-tasks/openvino-ir-fp32`
- 创建 OpenVINO IR FP16 接口：`POST /api/v1/models/detection/conversion-tasks/openvino-ir-fp16`
- 创建 OpenVINO IR INT8 接口：`POST /api/v1/models/detection/conversion-tasks/openvino-ir-int8`
- 创建 TensorRT Engine FP32 接口：`POST /api/v1/models/detection/conversion-tasks/tensorrt-engine-fp32`
- 创建 TensorRT Engine FP16 接口：`POST /api/v1/models/detection/conversion-tasks/tensorrt-engine-fp16`
- 创建 TensorRT 动态 INT8 接口：`POST /api/v1/models/detection/conversion-tasks/tensorrt-engine-int8`
- 转换预检：`POST /api/v1/models/detection/conversion-tasks/preview`
- 列表接口：`GET /api/v1/models/detection/conversion-tasks`
- 详情接口：`GET /api/v1/models/detection/conversion-tasks/{task_id}`
- 结果接口：`GET /api/v1/models/detection/conversion-tasks/{task_id}/result`

#### 当前 conversion 创建请求字段

- 每个创建接口都固定一种目标格式，不再通过单个接口混合 `target_formats`
- `project_id`
- `source_model_version_id`
- `runtime_profile_id`
- `extra_options`
- `display_name`

#### 当前 conversion 列表 / 详情响应重点

- `source_model_version_id`
- `target_formats`
- `requested_target_formats`
- `produced_formats`
- `plan_object_key`
- `report_object_key`
- `builds`
- `report_summary`

#### 当前 conversion result 响应重点

- `file_status`
- `task_state`
- `object_key`
- `payload.phase`
- `payload.planned_target_formats`
- `payload.conversion_options`
- `payload.executed_step_kinds`
- `payload.validation_summary`
- `payload.outputs`
- `payload.builds`

#### 当前实现边界

- 当前 ONNX 主链继续使用旧版 `torch.onnx.export`
- 当前已真实可执行步骤是 `export-onnx -> validate-onnx -> optimize-onnx`，以及面向 `openvino-ir` 的追加步骤 `build-openvino-ir` 与面向 `tensorrt-engine` 的追加步骤 `build-tensorrt-engine`
- 当前已真实可执行目标支持 `onnx`、`onnx-optimized`、`openvino-ir` 与 `tensorrt-engine`
- OpenVINO 的 FP32、FP16 和 INT8 策略均在隔离子进程中将优化后的 ONNX 构建为 IR，避免 Windows/conda 环境中的 torch/OpenVINO 同进程冲突。
- 当前 `openvino-ir` 构建元数据会回写 `build_precision` 与 `compress_to_fp16`，结果报告会额外公开 `conversion_options.openvino_ir_precision`
- TensorRT 的 FP32、FP16 和动态 INT8 均使用 optimized ONNX 和 TensorRT Python API 构建。动态 INT8 仅支持 YOLO11 目标检测，执行机需要 NVIDIA CUDA GPU 和提供 `IInt8EntropyCalibrator2` 的 TensorRT 10。
- 当前 ONNX 校验包含两层：`onnx.checker` 合法性校验，以及 PyTorch 与 ONNXRuntime 的最小数值对齐校验
- 当前 ONNX 优化使用 `onnxsim`，并把 optimized 产物登记为独立 `ModelBuild`
- 当前转换 runner 默认使用 CPU 和本地文件存储，适合先把离线 build 链闭环跑通

#### OpenVINO INT8

仅支持 YOLO11 目标检测。转换 Worker 使用同一环境中的 OpenVINO、ONNX Runtime CPU 和 NNCF 3.4。批次固定为 1，输入宽高沿用来源模型。预检使用 `target: "openvino-ir-int8"` 并在请求顶层指定两组数据。提交请求在 `extra_options` 中指定相同的两组数据。

| 字段 | 值 |
| --- | --- |
| `int8_calibration` | 项目内已完成的 COCO 导出 `dataset_export_id` 和 `sample_count`（1–200）。使用 train 图片进行 NNCF MIXED 量化。 |
| `int8_validation` | 项目内已完成的 COCO 导出 `dataset_export_id` 和 `sample_count`（1–100）。使用 val 图片重新加载并验证已保存的 IR。Worker 按 SHA-256 检查两组图片无内容重叠。 |

每张校验图片经相同的 RGB、LetterBox 和除以 255 预处理后，分别执行 ONNX Runtime CPU 和 OpenVINO CPU。框坐标及宽高按输入尺寸归一化，分类分数直接比较。输出名称、形状、类型及有限值检查通过后，逐图检查 P99 误差不超过 0.10、平均误差不超过 0.02。报告同时保留实际单点最大误差。校验通过后才登记 `.xml`、`.bin` 及 INT8 构建元数据。检测精度由评估任务另行检查。

#### TensorRT 动态 INT8

提交接口在 `extra_options` 中接收以下参数。预检接口在请求顶层接收同样的参数，并使用 `target: "tensorrt-engine-int8"`。

| 字段 | 值 |
| --- | --- |
| `input_shape_mode` | `"dynamic"` |
| `input_profile` | `min`、`opt`、`max` 三组 NCHW 数组。每个维度依次非递减。批次范围为 1–4，`opt` 批次为 1，通道数为 3。H/W 为 64–1280 内的 32 的倍数，至少一项可变，范围覆盖来源模型默认尺寸。 |
| `workspace_gib` | 1–8 的整数，默认 4。 |
| `int8_calibration` | 当前项目的 COCO 导出 `dataset_export_id` 和 `sample_count`（1–200）。Worker 取 train 图片并按 opt 尺寸校准。 |
| `int8_validation` | 当前项目的 COCO 导出 `dataset_export_id` 和 `sample_count`（1–100）。Worker 取 val 图片并检查与 train 图片无内容重叠。 |

Worker 在 opt 运行全部校验图片，并以第一张校验图片验证 min 和 max 的形状与执行。对照 ONNX Runtime 时，框坐标和宽高按输入尺寸归一化，类别分数直接比较。最大误差须不超过 0.20，平均误差须不超过 0.02。校验通过才登记 engine。报告的 `validation_summary.tensorrt_int8` 记录实际输入、执行次数和误差，各构建产物另有源模型的 ONNX 数值校验摘要。

### 当前 DeploymentInstance 与正式 inference task 接口

当前已经公开 DeploymentInstance 资源和正式 inference-tasks 资源，推理请求继续绑定 `DeploymentInstance`，不直接读取 `DatasetVersion`，也不直接暴露 checkpoint 路径。

部署推理链顺序图与常见失败分支见 [docs/architecture/execution-sequences.md](../architecture/execution-sequences.md)。

#### 当前 deployment 资源组

- 资源组：`/api/v1/models/detection/deployment-instances`
- 创建接口：`POST /api/v1/models/detection/deployment-instances`
- 列表接口：`GET /api/v1/models/detection/deployment-instances`
- 详情接口：`GET /api/v1/models/detection/deployment-instances/{deployment_instance_id}`
- 事件接口：`GET /api/v1/models/detection/deployment-instances/{deployment_instance_id}/events`
- 实时事件流：`/ws/v1/deployments/events`

#### 当前 deployment 创建请求字段

- `project_id`
- `model_version_id`
- `model_build_id`
- `runtime_profile_id`
- `runtime_backend`
- `runtime_precision`
- `device_name`
- `instance_count`
- `display_name`
- `metadata`

#### 当前 deployment 运行时覆盖字段

- `runtime_configuration.lifecycle.warmup_dummy_inference_count` 指定部署预热推理总次数。留空沿用服务配置，两处均为空时，明确使用 CPU 的部署每个会话执行一次，其他设备合计执行 6 次。详见[启动与预热](../architecture/models/deployment-runtime.md#启动与预热)。
- `runtime_configuration.lifecycle.warmup_dummy_image_size`：覆盖 dummy infer 使用的最小输入图片尺寸，格式为 `[width, height]`
- `runtime_configuration.lifecycle.keep_warm_enabled`：DeploymentInstance 独立的 keep-warm 开关，默认 `false`；显式设为 `true` 并执行 warmup 后才启动后台保活线程
- `runtime_configuration.lifecycle.keep_warm_interval_seconds`：覆盖 keep-warm 连续 dummy infer 的最小间隔秒数
- TensorRT pinned output 配置位于 `runtime_configuration.backend_options`

#### 当前 keep-warm 观测字段

- `pinned_output_total_bytes`：当前所有已加载 session 的 pinned output host buffer 总字节数
- `keep_warm.enabled`：当前 deployment 是否启用 keep-warm
- `keep_warm.activated`：keep-warm 是否已经被显式 warmup 激活
- `keep_warm.paused`：keep-warm 当前是否因为控制面动作或真实请求而暂停
- `keep_warm.idle`：当前是否没有 keep-warm dummy infer 正在执行
- `keep_warm.interval_seconds`：当前生效的 keep-warm 间隔秒数
- `keep_warm.yield_timeout_seconds`：真实请求等待 keep-warm 让出的最长秒数
- `keep_warm.success_count`：keep-warm 成功完成的 dummy infer 当前安全整数窗口值
- `keep_warm.success_count_rollover_count`：`success_count` 已发生的 rollover 次数；当 `success_count` 达到 JavaScript 安全整数上限后，下一次成功会把 `success_count` 置为 1，并把这个字段加 1
- `keep_warm.error_count`：keep-warm 失败次数当前安全整数窗口值
- `keep_warm.error_count_rollover_count`：`error_count` 已发生的 rollover 次数；当 `error_count` 达到 JavaScript 安全整数上限后，下一次失败会把 `error_count` 置为 1，并把这个字段加 1
- `keep_warm.last_error`：最近一次 keep-warm 失败错误
- `restart_count`：deployment 子进程自动拉起次数当前安全整数窗口值
- `restart_count_rollover_count`：`restart_count` 已发生的 rollover 次数；当 `restart_count` 达到 JavaScript 安全整数上限后，下一次自动拉起会把 `restart_count` 置为 1，并把这个字段加 1

#### 当前 deployment 发布模板

- PyTorch ModelVersion 发布模板：`model_version_id + runtime_backend=pytorch + device_name=cpu|cuda`
- ONNX ModelBuild 发布模板：`model_build_id={{onnxModelBuildId}}|{{onnxOptimizedModelBuildId}} + runtime_backend=onnxruntime + device_name=cpu`
- OpenVINO ModelBuild 发布模板：`model_build_id={{openvinoIrModelBuildId}} + runtime_backend=openvino + device_name=cpu|auto|gpu|npu + runtime_precision=fp32|fp16`
- TensorRT ModelBuild 发布模板：`model_build_id={{tensorrtEngineModelBuildId}} + runtime_backend=tensorrt + device_name=cuda|cuda:0 + runtime_precision=fp32|fp16`

#### 当前 deployment 运行方式矩阵

- `ModelVersion` 默认走 `pytorch`
- `ModelBuild` 当前已经支持绑定 `onnx`、`onnx-optimized`、`openvino-ir`、`tensorrt-engine`，并自动解析到 `onnxruntime`、`openvino` 或 `tensorrt`
- 当前已真实接通：`pytorch fp32/fp16 cpu/cuda`、`onnxruntime fp32 cpu`、`openvino fp32 auto/cpu/gpu/npu + fp16 gpu/npu`、`tensorrt fp32/fp16 cuda`
- 当前 openvino fp16 只对显式 `device_name=gpu|npu` 开放；`device_name=auto|cpu` 仍要求 `runtime_precision=fp32`
- 当前 TensorRT deployment 会从 engine `build_precision` 推导默认 `runtime_precision`，并要求 `runtime_precision` 与 engine `build_precision` 严格一致；`device_name` 会统一归一化到 `cuda:0`

#### 当前 deployment 响应重点

- `deployment_instance_id`
- `model_version_id`
- `model_build_id`
- `runtime_backend`
- `device_name`
- `runtime_precision`
- `runtime_execution_mode`
- `instance_count`
- `input_size`
- `labels`
- `status`

#### 当前 deployment 进程监督单元语义

- 每个 DeploymentInstance 在 sync 和 async 两个通道上各自对应一个独立的 deployment 进程监督单元
- 每个监督单元管理一个独立子进程；子进程内部再按 `instance_count` 管理多个独立推理线程和模型会话
- 每个 instance 对应一个独立推理线程和模型会话；同一 instance 一次只处理一个请求
- 同步 `/infer` 和异步 `inference-tasks` 已经拆成两个独立 deployment 子进程，不再共用实例会话
- 当前已经公开 sync/async 两组 `start`、`status`、`stop`、`warmup`、`health` 和 `reset` 接口，用于显式启动、停止、预热、查看状态和清空实例池
- 当前已经公开 deployment 历史事件接口与 `/ws/v1/deployments/events` 实时资源流；实时分发走 `service_event_bus`，历史回放使用 `deployments/instances/{deployment_instance_id}/events.jsonl` 追加式事件文件，不写入模型权重目录
- `start` 只启动并确认目标子进程，不加载模型、不执行 dummy infer，也不激活 keep-warm
- `warmup` 会自动拉起目标子进程，在模型会话加载后按默认配置或 `runtime_configuration.lifecycle` 覆盖值执行 N 次真实 dummy infer，再激活 keep-warm
- `reset` 只对已经启动的子进程生效；reset 后 keep-warm 会回到未激活状态，直到下一次显式 warmup

#### 当前 inference 资源组

- 资源组：`/api/v1/models/detection/inference-tasks`
- 创建接口：`POST /api/v1/models/detection/inference-tasks`
- 列表接口：`GET /api/v1/models/detection/inference-tasks`
- 详情接口：`GET /api/v1/models/detection/inference-tasks/{task_id}`
- 结果接口：`GET /api/v1/models/detection/inference-tasks/{task_id}/result`
- 同步直返接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer`
- 同步启动接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start`
- 事件读取接口：`GET /api/v1/models/detection/deployment-instances/{deployment_instance_id}/events`
- 实时事件流：`/ws/v1/deployments/events?deployment_instance_id=...`
- 同步状态接口：`GET /api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/status`
- 同步停止接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/stop`
- 同步预热接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/warmup`
- 同步健康接口：`GET /api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/health`
- 同步健康响应会额外返回 `pinned_output_total_bytes`、`restart_count_rollover_count` 和 `keep_warm.*`，用于确认当前已加载 session 的 pinned output 总量、长期累计计数是否发生 rollover，以及 keep-warm 是否启用、是否已激活、是否在后台静默失败
- 同步重置接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/reset`
- 同步重置响应与同步健康接口使用同一组详细 health 字段；可直接观察 `restart_count_rollover_count`、`pinned_output_total_bytes` 和 `keep_warm.*`，并确认 reset 后 `keep_warm.activated=false`
- 异步启动接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start`
- 异步状态接口：`GET /api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/status`
- 异步停止接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/stop`
- 异步预热接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/warmup`
- 异步健康接口：`GET /api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/health`
- 异步健康响应会额外返回 `pinned_output_total_bytes`、`restart_count_rollover_count` 和 `keep_warm.*`，语义与同步健康接口一致
- 异步重置接口：`POST /api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/reset`
- 异步重置响应与异步健康接口使用同一组详细 health 字段；可直接观察 `restart_count_rollover_count`、`pinned_output_total_bytes` 和 `keep_warm.*`，并确认 reset 后 `keep_warm.activated=false`

#### 当前 inference 创建请求字段

- `project_id`
- `deployment_instance_id`
- `input_file_id`
- `input_uri`
- `image_base64`
- `input_image`（仅 `multipart/form-data` 文件字段）
- `input_transport_mode`（同步 `/infer` 与异步 `inference-tasks` 都支持；支持 `storage`、`memory`）
- `score_threshold`
- `save_result_image`
- `return_preview_image_base64`
- `extra_options`

`save_result_image` 不传时默认 `true`，用于独立推理服务调试时直接生成带框预览图；如果只需要结构化检测结果，或由 workflow 后续节点单独渲染预览，应显式传 `false`。

#### 当前 inference 输入规则

- 当前正式推理支持 `application/json` 和 `multipart/form-data`
- `input_file_id`、`input_uri`、`image_base64`、`input_image` 四者必须且只能提供一个
- `image_base64` 同时支持纯 base64 内容和 `data:image/...;base64,...` 形式
- `application/json` 场景下，`image_base64` 必须是单行 JSON 字符串；如果把带原始换行的 base64 直接贴进 JSON，请求会在 JSON 解析阶段返回 `请求体不是合法的 JSON`
- `input_file_id` 现在支持 Project 公开文件 id；稳定来源可直接使用 `GET /api/v1/projects/{project_id}/files` 或 `GET /api/v1/projects/{project_id}/files/metadata` 返回的 `file_id`
- multipart 场景下，`extra_options` 以 JSON 字符串传入
- 服务会在推理前校验 `image_base64` 与 `input_image` 是否为可读取图片；损坏图片会直接返回 `invalid_request`，不会继续下发到 deployment 推理进程
- 同步 `/infer` 与异步 `inference-tasks` 共用同一套 `input_transport_mode` 语义：
  - `storage`：保持当前默认行为，Base64 或上传文件会先写入临时输入文件，再按 `input_uri` 进入 deployment 推理进程
  - `memory`：只允许 `image_base64` 或 `input_image`。同步链把已解码图片写入 backend 主 LocalBuffer，mmap mailbox 只传 BufferRef/FrameRef 元数据和结构化结果，不产生推理输入临时文件。异步链需要跨重启的持久队列语义：队列中只保存临时 ObjectStore 引用，deployment worker 直接读取，请求完成后删除临时引用。图片 bytes 不进入持久队列、mmap mailbox 或模型进程 Queue
- 当 `input_transport_mode=memory` 时，不支持 `input_file_id`
- 当 `input_transport_mode=memory` 时：
  - 响应里的 `input_uri` 会返回 `memory://...` 形式的虚拟 URI，用于标识这次调用没有输入落盘
  - 同步 `/infer` 的响应 `result_object_key` 为 `null`，因为不会写 `raw-result.json`
  - 如果同时设置 `save_result_image=true`，预览图仍会按现有语义写盘；如果只需要直接返回图像，应使用 `return_preview_image_base64=true`
- 异步 worker 和 daemon 之间如需预览图，deployment worker 直接写入本次请求专属的临时 ObjectStore key；响应队列只携带 object key。调用 worker 读取后立即删除本次传输目录，超时残留由有界 retention cleanup 回收
- 同步 `/infer` 真正执行前，需要先通过 `sync/start` 或 `sync/warmup` 拉起对应 deployment 的 sync 子进程
- 异步 `inference-tasks` 创建前，需要先通过 `async/start` 或 `async/warmup` 拉起对应 deployment 的 async 子进程；未启动时 create 接口会直接返回 `invalid_request`

#### 当前 inference 列表 / 详情响应重点

- `deployment_instance_id`
- `instance_id`
- `model_version_id`
- `model_build_id`
- `input_uri`
- `input_source_kind`
- `input_file_id`
- `score_threshold`
- `save_result_image`
- `result_object_key`
- `preview_image_object_key`
- `detection_count`
- `latency_ms`
- `decode_ms`
- `preprocess_ms`
- `infer_ms`
- `postprocess_ms`
- `serialize_ms`
- `result_summary`

#### 当前 inference result 响应重点

- `file_status`
- `task_state`
- `object_key`
- `payload.request_id`
- `payload.instance_id`
- `payload.input_source_kind`
- `payload.detections`
- `payload.latency_ms`
- `payload.decode_ms`
- `payload.preprocess_ms`
- `payload.infer_ms`
- `payload.postprocess_ms`
- `payload.serialize_ms`
- `payload.runtime_session_info`
- `payload.preview_image_uri`
- `payload.preview_image_base64`

#### 当前实现边界

- 当前 deployment create 允许绑定 `ModelVersion` 或 `ModelBuild`；其中 `pytorch`、`onnxruntime`、`openvino`、`tensorrt` 已接通真实 runtime
- 当前 inference 执行通过 DeploymentInstance 解析运行时快照，并在 deployment 子进程内部复用常驻会话
- 当前同步 `/infer` 与异步 `inference-tasks` 使用同一套结果载荷字段
- 当前同步 `/infer` 与异步 `inference-tasks` 共用同一套输入归一化、`input_transport_mode` 和 `DetectionPredictionRequest` 构造逻辑；异步链通过 `detection-ai-gw-{service_id}-{deployment_id}` 这类 deployment 专属队列调用 inference daemon 持有的 async deployment supervisor
- 当前正式 HTTP inference 公开入口支持本地文件、Base64 和 multipart 上传；image-ref / local buffer 仍主要用于 workflow / published inference 这类进程间图片引用路径，不作为当前 REST inference task 的公开输入字段
- 当前 workflow preview run、WorkflowAppRuntime 和已发布应用里的 detection deployment 节点通过 `PublishedInferenceGateway` 与 mmap mailbox 调用 inference daemon 持有的 sync deployment worker；这条路径不走公开 `inference-tasks` 接口，也不复用 async deployment 通道
- 当前 inference 响应已经拆出 `decode_ms`、`preprocess_ms`、`infer_ms`、`postprocess_ms`、`serialize_ms`；其中 `latency_ms` 表示前四段总耗时，不包含 `serialize_ms`
- 当前 `preview_image_base64` 仅在 `return_preview_image_base64=true` 时生成
- 当前 `preview_image_object_key` 仅在 `save_result_image=true` 时生成
- 正式拓扑由唯一 inference daemon 统一持有 sync / async deployment supervisor；backend-service 和任务 worker 只调用对应控制面或推理通道，不各自创建 deployment 子进程
- 当前 正式推理 已经对外隐藏 checkpoint 路径，并已接通 `onnxruntime` 对 `onnx-optimized` ModelBuild、`openvino` 对 `openvino-ir` ModelBuild、`tensorrt` 对 `tensorrt-engine` ModelBuild 的真实消费

## 当前能力边界

- 当前已经公开训练任务创建、列表和详情。
- 当前训练 worker 会把任务从 queued 推进到 running 和 succeeded，并写出 best/latest checkpoint、训练指标、验证指标、summary 和 labels 文件。
- 当前 running 阶段已经会回写 output_object_prefix 和逐 epoch progress 事件，前端可以直接显示真实训练进度。
- 当前 warm_start_model_version_id 已经接通真实 checkpoint 加载；可使用已有训练产出的 ModelVersion，也可使用预训练目录 manifest 中声明的 model_version_id。
- 当前已经公开最小 validation-sessions create/detail/predict 接口，可直接用训练产出的 ModelVersion 做单图人工验证。
- 当前已经公开按目标格式拆分的 conversion-tasks create/list/detail/result 接口，可直接把训练产出的 source ModelVersion 转成 ONNX、optimized ONNX、OpenVINO IR 或 TensorRT engine，并登记为独立 ModelBuild。
- 当前已经公开最小 evaluation-tasks create/list/detail/report/output-files 接口，可直接用训练产出的 ModelVersion 对 DatasetExport 做数据集级回归验证。
- 当前已经公开最小 deployment-instances create/list/detail 与 inference-tasks create/list/detail/result 接口，可通过 deployment_instance_id 承接正式推理请求，并真实消费 `tensorrt-engine` ModelBuild。
- 当前 YOLOX detection 真实训练执行链支持 `coco-detection-v1` 和 `voc-detection-v1` 输入；验证 split 选择顺序是 val、valid、validation，缺失时回退 test，再缺失时才退回无验证模式。只要存在非训练验证 split，就默认每 5 轮执行一次真实评估，并以验证集 val_map50_95 作为 best metric；没有任何可用验证 split 时退回 train_total_loss。
- 当前训练链路是一任务一张 GPU 或 CPU；设备由 `parameters.runtime.device` 选择，不提供单任务 DataParallel 或 DDP 参数。
- 当前 precision 字段已经纳入公开接口；当前公开值为 fp16、fp32，未指定时默认 fp32。
- 当前 input_size 未显式指定时，真实训练默认使用 [640, 640]。
- 自动设备选择在 Worker 没有可见 CUDA 设备时回退到 CPU；显式 CUDA 不可用或 GPU
  被占用时不静默回退，用于保持设备意图和资源租约规则一致。
# 模型登记身份保护

训练输出登记时，同一项目内名称、任务类型和规格相同的模型必须具有相同模型系列；若系列不一致，登记被拒绝，不会将新版本或文件附加到已有模型。此检查也适用于复用模型登记服务的其他任务类型。当前检查发生在训练产物登记阶段，而非训练提交前；并发情况下以登记时的实际结果为准。
