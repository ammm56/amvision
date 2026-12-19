# 标注 API v1

当前实现与验收状态见[标注实现进度](../design/frontend/annotation-implementation-progress.md)。接口沿用现有 Bearer 认证与错误结构，前缀 `/api/v1/annotations`。

## 核心状态模型

- **样本三态（`status`）**：`unannotated`（未标注）、`annotated`（已标注）、`skipped`（已跳过）。不再包含 `draft`、`pending_review`、`approved`、`returned` 复核流转状态。
- **标注来源（`annotation_source`）**：`none`、`manual`（手动标注）、`interactive`（交互式标注）、`auto`（完全自动标注）。
- **追加图片来源**：样本的 `source` 可包含 `batch_file_name`（原图片批次名）和 `video_file_name`（源视频名）。仅返回有记录的文件名。筛选参数 `annotation_source` 仍按标注方式筛选。由视频创建的作业在 `source.video_file_name` 提供原始视频名。
- **候选与写入**。单图工作流先返回候选，采纳后进入待保存草稿。部署模型单图预测直接进入草稿。批量预览不写入，正式执行按策略写入，可撤回未被后续修改的样本。

## 资源与权限

| 方法与路径 | 操作 | 权限 |
| --- | --- | --- |
| GET `/capabilities` | 当前支持的 7 类标注任务、`workflow_presets`、交互辅助与自动标注能力 | `annotations:read` |
| GET `/workflow-presets?project_id=…` | 列出内置 SAM3 / LocateAnything 标注 Workflow 预设及当前项目导入/运行状态 | `annotations:read` + `workflows:read` |
| POST `/workflow-presets/{preset_id}/import?project_id=…` | 一键导入内置标注 Workflow 预设为项目 Node App | `annotations:read` + `annotations:write` + `workflows:write` |
| GET `/templates` | 按 `project_id` 与可选 `task_type` 分页读取自动标注参数模板 | `annotations:read` |
| POST `/templates` | 创建自动标注参数模板 | `annotations:read` + `annotations:write` |
| DELETE `/templates/{template_id}` | 删除自动标注参数模板 | `annotations:read` + `annotations:manage` |
| POST `/image-batches?project_id=…` | multipart `file` 上传图片 ZIP 压缩包，返回 `image_batch_id` 与摘要 | `annotations:read` + `annotations:write` |
| GET `/image-batches?project_id=…&offset=0&limit=20` | 分页列出受管图片批次（支持重复复用） | `annotations:read` |
| GET `/image-batches/{batch_id}/members` | 分页查看受管图片批次，传入 `project_id` | `annotations:read` |
| GET `/image-batches/{batch_id}/members/{member_id}/image` | 按成员序号读取图片，可传 `thumbnail`、`crop` 和 `rotation` | `annotations:read` |
| POST `/image-batches/{batch_id}/derive` | 从保留成员和编辑操作生成独立批次（202），原批次保留 | `annotations:read` + `annotations:write` |
| POST `/video-batches?project_id=…` | 上传视频并按帧间隔 / 目标 FPS、时间窗口、最大帧数（默认 300，上限 2000）与相似帧去重后台抽帧生成图片批次（202） | `annotations:read` + `annotations:write` |
| GET `/video-batches/{task_id}?project_id=…` | 查询视频抽帧任务进度及完成后的 `image_batch_id` 与统计 | `annotations:read` |
| POST `/video-batches/{task_id}/cancel?project_id=…` | 取消视频抽帧任务并清理暂存文件 | `annotations:read` + `annotations:write` |
| GET `/jobs?project_id=…&q=…&offset=0&limit=20` | 按名称、状态和任务类型分页列出标注作业，返回三态计数与 `annotated_negative_count` | `annotations:read` |
| POST `/jobs` | 创建标注作业并异步准备来源快照（202 返回 `job_id`、`task_id`） | `annotations:read` + `annotations:write`（数据集来源另需 `datasets:read`） |
| GET `/jobs/{job_id}` | 读取作业详情、规则修订、类别定义与三态计数 | `annotations:read` |
| PATCH `/jobs/{job_id}` | 修改标注作业名称（校验 `expected_revision`） | `annotations:read` + `annotations:write` |
| DELETE `/jobs/{job_id}` | 删除空闲标注作业及其草稿（不影响已发布数据集版本） | `annotations:read` + `annotations:manage` |
| POST `/jobs/{job_id}/prepare` | 重试失败或取消的来源准备任务 | `annotations:read` + `annotations:write` |
| POST `/jobs/{job_id}/append-samples` | 将新的图片批次或视频抽帧批次异步追加到现有作业末尾（202） | `annotations:read` + `annotations:write` |
| GET `/jobs/{job_id}/samples` | 按 `status`、`annotation_source`、`q`、`sort`、`offset`、`limit` 分页列出样本 | `annotations:read` |
| GET `/jobs/{job_id}/samples/{sample_id}` | 读取单张样本草稿、三态、标注来源与修订号 | `annotations:read` |
| GET `/jobs/{job_id}/samples/{sample_id}/image` | 读取作业独立快照原图（认证 Blob） | `annotations:read` |
| PUT `/jobs/{job_id}/samples/{sample_id}/draft` | 保存完整草稿与 `annotation_source`（`manual` / `interactive`），校验修订 CAS | `annotations:read` + `annotations:write` |
| PUT `/jobs/{job_id}/samples/{sample_id}/semantic-mask` | 保存语义分割压缩掩膜（`uint16le-gzip-v1`） | `annotations:read` + `annotations:write` |
| POST `/jobs/{job_id}/samples/batch-action` | 批量跳过（`skip`）或批量清空标注（`clear`），支持最多 1000 张 | `annotations:read` + `annotations:write` |
| POST `/jobs/{job_id}/rules?preview=true` | 预览/提交类别与标注规则修改；重算受影响样本状态且不删除已标注对象 | `annotations:read`（语义变更需 `manage`，颜色/快捷键需 `write`） |
| GET `/jobs/{job_id}/publication-samples` | 按 `mode`、`train`、`val`、`split`、`q` 预览发布样本，支持分页 | `annotations:read` |
| GET `/jobs/{job_id}/source-images/{sample_id}` | 读取复标来源图片，`thumbnail=true` 返回缩略图 | `annotations:read` |
| POST `/jobs/{job_id}/publish` | 一步锁定当前全部已标注样本为快照并异步生成数据集版本（202） | `annotations:read` + `annotations:publish` + `datasets:write` |
| GET / POST `/jobs/{job_id}/versions` | 分页查看或保存不可变标注快照 | `read` / `read + write` |
| GET `/jobs/{job_id}/versions/{version_id}` | 读取快照详情及样本分页摘要 | `annotations:read` |
| GET `/jobs/{job_id}/versions/{version_id}/publications` | 查看该快照已发布的数据集版本关联 | `annotations:read` |
| POST `/jobs/{job_id}/versions/{version_id}/restore` | 保留当前安全快照并将历史快照恢复为当前工作内容（202） | `annotations:read` + `annotations:manage` |
| POST `/jobs/{job_id}/versions/{version_id}/publish` | 基于指定历史快照生成数据集版本（202，支持 `?preview=true`） | `annotations:read` + `annotations:publish` + `datasets:write` |
| GET `/jobs/{job_id}/operations/{task_id}` | 查询作业后台任务进度与状态 | `annotations:read` |
| POST `/jobs/{job_id}/operations/{task_id}/cancel` | 取消作业后台任务。发布失败或取消时清理本次输出，保留已有快照与数据集版本 | 对应操作写/发布/管理权限，一步发布及固定快照发布均须有发布权限 |
| POST `/jobs/{job_id}/quality-check` | 只读质量预检（`scope`: `all` / `annotated`），返回类别分布与阻断/告警列表 | `annotations:read` |
| POST `/jobs/{job_id}/convert-to-semantic` | 仅保留后端接口，工作台无此入口。将实例分割作业按类别优先级栅格化为新的语义分割作业（202） | `annotations:read` + `annotations:write` |

## 交互式辅助与完全自动标注

下列路径均相对于 `/api/v1/annotations/jobs/{job_id}`，读取需 `annotations:read`，运行需 `annotations:run` 及对应模型/Workflow 读权限。标注模块不隐式启停任何部署或 Workflow 运行时。

| 方法与路径 | 行为 | 说明 |
| --- | --- | --- |
| GET `/auto-label-sources` | 列出同项目同任务类型的已部署训练模型 | 支持 `classification` / `detection` / `segmentation` / `obb` / `pose` / `anomaly` |
| GET `/auto-label-workflow-sources` | 列出已发布的通用 Workflow App 运行时 | 返回 `image_inputs`、`text_inputs`、`outputs` 及设备/精度会话摘要 |
| POST `/auto-label/preview` | 同步抽样最多 5 张图像试跑推理，返回预测对象与耗时 | 仅用于参数/提示词预览，不修改任何数据库样本状态 |
| POST `/auto-label-runs` | 启动批量完全自动标注（无需前置试跑） | 支持 `write_strategy`: `unannotated_only`（默认）或 `overwrite`；直接写入草稿（`annotation_source="auto"`） |
| GET `/auto-label-runs` | 分页查看批量自动标注历史与写入统计 | 包含 `applied_samples`、`applied_objects`、`reverted` 标记 |
| POST `/auto-label-runs/{run_id}/cancel` | 取消运行中的自动标注任务 | — |
| POST `/auto-label-runs/{run_id}/retry` | 仅重跑失败或未完成样本 | — |
| POST `/auto-label-runs/{run_id}/undo` | 按批次安全撤回自动标注结果 | 仅还原写入后未被人工修改（`revision` 未递增）的样本，跳过已人工编辑样本 |
| POST `/samples/{sample_id}/quick-predict` | 使用已部署训练模型对当前单图同步预测 | 返回预测对象数组，由编辑器直接叠加到当前草稿（`annotation_source="interactive"`） |
| GET `/assist-sources` | 列出兼容点/框交互提示的 Workflow App | 如 `sam3-interactive-assist` |
| POST `/samples/{sample_id}/assist/predict` | 基于前景/背景点或框提示执行同步交互式预测 | 校验 `expected_source_revision`、`expected_worker_epoch` 与草稿/规则修订 |
| GET `/propagation-sources` | 跨帧传播已停用 | 返回空列表 |
| POST `/samples/{sample_id}/propagate` | 跨帧传播已停用，不写入相邻图片 | 对有效请求返回 `409 annotation_video_propagation_disabled` |

### 异常检测候选

`anomaly` 作业使用同项目的[异常检测部署](anomaly.md)。预览可查看整图判定、`anomaly_score` 和 `decision_threshold`。整图判定与缺陷区域分别保存，不能按区域数量推断整图正常或异常。

模型结果必须提供有效的 `verdict` 或 `is_anomalous`，同时提供时二者必须一致。异常分数、整图阈值和像素阈值应为 0 到 1 的有限数值。缺少有效判定或字段冲突时拒绝该结果，避免误写为正常样本。

## 一致性边界

- **草稿乐观并发**：`PUT /draft` 校验 `expected_revision` 与 `expected_rules_revision`，冲突返回 409；失败不推进修订。
- **发布参数**。发布当前作业或固定快照时，`PublishVersion` 使用 `request_id` 和 `expected_revision`。已有数据集传 `dataset_id`，新建传 `dataset_name`，两者只能选一项。模式为 `annotated` 或 `preserve_source`。三段划分使用 `split_ratios`，依次为训练、验证和测试的非负整数百分比，合计 100。仅传 `train_ratio` 时兼容原两段划分。
- **独立存储与维护**：准备、追加、保存快照、恢复与发布复用 `dataset-workspace` 任务消费者；维护命令 `python -m backend.maintenance.main cleanup-annotation-storage --confirm-cleanup` 清理过期暂存与孤立作业目录。
