# 标注 API v1

当前实现状态见[标注实现进度](../design/frontend/annotation-implementation-progress.md)。接口使用现有 Bearer 认证与错误结构，前缀 `/api/v1/annotations`。增量迁移 `f3a8c2e7b901`、`aa43f9271b0e`、`104e9bc37ad2`、`c489de714a2e` 与 `d72f9a4b8103` 按顺序维护标注表结构。

## 资源与权限

| 方法与路径 | 操作 | 权限 |
| --- | --- | --- |
| GET `/capabilities` | 当前可创建类型（7 类）、`handoff_types`（`detection` / `segmentation` / `pose` / `obb` / `semantic-segmentation`）与自动标注能力 | annotations:read |
| GET `/templates` | 按 `project_id` 与可选 `task_type` 分页读取自动标注模板 | annotations:read |
| POST `/templates` | 创建自动标注参数模板 | annotations:read + annotations:write |
| DELETE `/templates/{template_id}` | 删除自动标注模板 | annotations:read + annotations:manage |
| GET `/jobs?project_id=…&q=…&offset=0&limit=20` | 按名称、可选 `state` 和 `task_type` 筛选后分页，附样本状态统计和 `approved_negative_count` | annotations:read |
| POST `/jobs` | 提交来源准备，202 返回 job_id、task_id | annotations:read + annotations:write；数据集来源另需 datasets:read |
| PATCH `/jobs/{job_id}` | 修改标注作业名称 | annotations:read + annotations:write |
| DELETE `/jobs/{job_id}` | 删除未在执行写任务（准备/保存版本/恢复/发布/导出交接包）且无运行中自动标注的作业（不可回退删除数据集版本） | annotations:read + annotations:manage |
| POST `/image-batches?project_id=…` | multipart `file` 上传 ZIP，返回 image_batch_id、字节数、SHA-256 和 uploaded 状态 | annotations:read + annotations:write |
| GET `/image-batches?project_id=…&offset=0&limit=20` | 分页读取批次名称、上传人、摘要及已验证样本数，支持重复选用 | annotations:read |
| POST `/video-batches?project_id=…` | multipart 上传视频（`.mp4`/`.avi`/`.mov`/`.mkv`/`.webm`）并配置 `mode`、`frame_interval`/`target_fps`、`start_sec`/`end_sec`、`max_frames`（默认 300，上限 2000）、`dedup_enabled`（默认开启）、`dedup_threshold` 与 `image_format`，后台抽帧生成受管图片批次（202 返回 `task_id`） | annotations:read + annotations:write |
| GET `/video-batches/{task_id}?project_id=…` | 查询视频抽帧任务进度及完成后的 `image_batch_id` / 抽帧与去重统计 | annotations:read |
| POST `/video-batches/{task_id}/cancel?project_id=…` | 取消尚未结束的视频抽帧任务并清理暂存视频 | annotations:read + annotations:write |
| GET `/jobs/{job_id}` | 作业、规则修订和状态计数 | annotations:read |
| POST `/jobs/{job_id}/prepare` | 为失败或取消的来源准备创建重试任务 | annotations:read + annotations:write |
| GET `/jobs/{job_id}/samples` | 按 status、offset、limit 分页 | annotations:read |
| GET `/jobs/{job_id}/samples/{sample_id}` | 草稿、处置、修订和复核依据 | annotations:read |
| GET `/jobs/{job_id}/samples/{sample_id}/image` | 独立快照原图 | annotations:read |
| PUT `/jobs/{job_id}/samples/{sample_id}/draft` | 保存完整草稿 | annotations:read + annotations:write |
| POST `/jobs/{job_id}/samples/{sample_id}/review` | submit / approve / return | submit 需要 write，其他需要 review；均需 read |
| POST `/jobs/{job_id}/review?preview=true` | 批量提交或复核资格检查；false 时原子提交 | read；submit 另需 write，approve/return 另需 review |
| POST `/jobs/{job_id}/rules?preview=true` | 预览规则影响；false 时提交 | read；语义变更另需 manage，展示调整需 write 或 manage |
| GET / POST `/jobs/{job_id}/versions` | 搜索并分页列出 / 后台保存不可变版本 | read / read + write |
| GET `/jobs/{job_id}/versions/{version_id}` | 查看固定版本，支持样本摘要分页 | annotations:read |
| GET `/jobs/{job_id}/versions/{version_id}/compare/{other_id}` | 按样本分页对比对象、复核和规则变化 | annotations:read |
| GET `/jobs/{job_id}/versions/{version_id}/publications` | 已成功发布的数据集关联 | annotations:read |
| POST `/jobs/{job_id}/versions/{version_id}/restore` | 保存恢复前版本后恢复草稿 | annotations:read + annotations:manage |
| POST `/jobs/{job_id}/versions/{version_id}/publish` | 生成数据集版本 | annotations:read + annotations:publish + datasets:write |
| GET `/jobs/{job_id}/operations/{task_id}` | 查询本作业操作状态和结果 | annotations:read |
| POST `/jobs/{job_id}/operations/{task_id}/cancel` | 取消后台操作，最终提交与取消互斥 | read + write；发布另需 publish，恢复另需 manage |
| GET `/jobs/{job_id}/records` | 分页操作审计 | annotations:read |
| GET `/jobs/{job_id}/handoffs` | 分页查询外部交接记录（最多支持 500 样本，支持 COCO、`obb` YOLO-OBB ZIP 与 `semantic-segmentation` 索引 PNG 掩膜 ZIP） | annotations:read |
| POST `/jobs/{job_id}/handoffs` | 提交外部交接包导出任务（202） | annotations:read + annotations:write |
| GET `/jobs/{job_id}/handoffs/{handoff_id}/download` | 下载已生成的外部交接包 ZIP | annotations:read |
| POST `/jobs/{job_id}/handoffs/{handoff_id}/return-preview` | 上传回传文件（最大 32 MiB：COCO JSON、YOLO-OBB ZIP 或索引 PNG 掩膜 ZIP）并预览对象增删改或像素变更比例 | annotations:read + annotations:write |
| POST `/jobs/{job_id}/handoffs/{handoff_id}/returns/{preview_id}/apply` | 按指定样本范围将预览变更应用到当前草稿 | annotations:read + annotations:write |
| POST `/jobs/{job_id}/quality-check` | 只读分析作业样本与几何质量，返回类别分布与阻断/告警列表（支持 `scope`、`iou_threshold`、`min_area_px`、`min_edge_px`） | annotations:read |
| POST `/jobs/{job_id}/convert-to-semantic` | 将实例分割作业（当前草稿或固定版本）按类别优先级显式栅格化生成新的语义分割作业（202） | annotations:read + annotations:write |

所有子资源均核对作业项目，不能用另一作业或项目的样本、版本、任务身份读取内容。图片通过带认证的 Blob 请求读取，不将令牌放入 URL。

## 一致性规则

草稿请求包含 `expected_revision`、`expected_rules_revision` 和 `draft`；草稿对象使用原图像素坐标。冲突返回 409，失败不会推进草稿修订。提交复核同样固定两个修订；审核通过之后编辑会清除原审核。

版本操作包含 `request_id`、`expected_revision`、可选 `description`。保存版本时冻结服务端已保存草稿，不读取浏览器未提交内容。恢复创建新修订及恢复前版本，不改历史版本，不继承审核通过。

版本列表支持按说明 `q` 搜索，`offset` 与 `limit` 控制分页（每页最多 100 条）。未传 `limit` 时仍可取得全部版本元信息。每项含 `summary.sample_count`、`summary.object_count`、按冻结状态分组的 `summary.counts`，以及最近成功发布的 `latest_publication`。详情传入 `offset` 或 `limit` 时，`snapshot.samples` 仅含当页的样本身份、文件名、状态、草稿修订、对象数、处置和审核。顶层 `total`、`offset`、`limit` 表示样本分页范围。详情无分页参数时兼容原有完整快照响应。历史发布关联含 `dataset_name` 和 `version_number`，已删除的数据集版本保留审计记录，其 `version_number` 为 `null`。

迁移 `c489de714a2e` 需要连接数据库，逐版本从原快照回填统计，保留快照内容及摘要。迁移中断后重新运行会继续补齐剩余统计。

异常作业的草稿使用 `is_anomalous` 保存图像级正常或异常，使用 `objects` 保存原图像素坐标的缺陷多边形。复制已有二值掩膜时可保留等价的非压缩 RLE。正常图不能保存缺陷区域，提交复核时必须选定图像标签。规则 `anomaly_region_required` 启用时，异常图必须拥有至少一个缺陷区域。发布使用现有 `amvision.sample-media.v1` 的图像标签和二值 PNG 掩膜，平台发布版本保留原始区域以便重新编辑，复制新草稿时需重新复核。

发布另含 `dataset_id`、`mode`（`approved` 或 `preserve_source`）及 `train_ratio`。发布依据固定标注版本；`preserve_source` 要求兼容的数据集来源和类别，保留未替换样本原内容，不把未审核草稿混入结果。

发布路径可附 `preview=true` 查询样本数、对象数、人工确认无目标数、继承来源数、划分和摘要，不创建任务。预览和后台生成使用相同的范围计算，摘要记录在输出数据集元数据。修改目标、范围或划分后需重新预览。

批量复核包含 `request_id`、`expected_rules_revision`、`action`、`reason` 和 `samples`（每项 `sample_id`、`expected_revision`），最多 100 张。任何样本不再符合条件时整批返回 409，不部分覆盖；相同请求重试返回原回执。

作业、首次准备任务及 Outbox 在同一事务登记。准备失败或取消时，详情的 `preparation` 返回实际任务错误与进度；重试只使用原来源配置。恢复和发布在同一作业的登记事务中互斥。文件阶段失败或取消会清理本次尝试专属目录；进程硬退出和数据库状态无法确认时仍需后续孤立资产回收，不能将该清理能力视为完整保留策略。

准备、保存版本、恢复、发布与导出交接包复用现有 `dataset-workspace` 消费者，任务类型为 `annotation-workspace`。任务完成和可见结果在同一事务提交。conda 开发与同目录 Python 发行继续使用现有 worker 启动方式，无新增 Redis、MQ、云服务或模型依赖。维护命令 `python -m backend.maintenance.main cleanup-annotation-storage --confirm-cleanup` 可按过期时间窗口清理未引用图片包上传暂存、孤立作业目录与过期交接预览文件；项目详情摘要（`GET /projects/{project_id}`）在主权具备 `annotations:read` 时返回 `resource_counts.annotations`。

通用 Workflow 标注支持 `source_kind="workflow_app"`；训练部署自动标注支持 `detection`、`classification`、`segmentation`、`obb` 与 `pose`。

## 训练部署自动标注与通用 Workflow 标注

标注作业支持同项目已部署训练模型（`detection`、`classification`、`segmentation`、`obb`、`pose`）及已运行的通用 Workflow App（`source_kind="workflow_app"`）。部署异步推理通道或 Workflow App 运行时必须已由用户手动启动；标注链路不会自动启动、停止或重启任何运行时。调用 Workflow App 时严格附带并校验 `runtime_revision` / `worker_epoch` 以及单图与规则修订；支持可空 `score` 与 `score_threshold`（无分时展示为“未提供分数”）。

下列路径均相对于 `/jobs/{job_id}`。读取都要求 `annotations:read`，运行权限可在账户操作权限中单独授予。

| 方法与路径 | 行为 | 附加权限 |
| --- | --- | --- |
| GET `/auto-label-sources` | 按 `offset` 和 `limit` 列出可匹配的训练部署、异步通道状态、版本摘要和模型类别 | `models:read` |
| GET `/auto-label-workflow-sources` | 列出当前项目可用 Workflow App 运行时、端口映射及运行时修订状态 | `workflows:read` |
| GET/POST `/auto-label-runs` | 分页运行历史与提交新任务（202） | 提交需 `annotations:run`、`models:read` |
| GET `/auto-label-runs/{run_id}` | 读取运行配置、任务及成功、失败、取消和未完成样本数 | |
| GET `/auto-label-runs/{run_id}/samples` | 按 `offset` 和 `limit` 读取结果、尝试数、候选及当前草稿修订 | |
| POST `/auto-label-runs/{run_id}/cancel` | 停止继续派发，保留已提交样本结果 | `annotations:run`、`models:read` |
| POST `/auto-label-runs/{run_id}/retry` | 从原配置新建关联运行，`scope` 为 `failed` 或 `unfinished` | `annotations:run`、`models:read` |
| POST `/auto-label-runs/{run_id}/samples/{sample_id}/decision` | 使用 `request_id`、`expected_revision`、`candidate_ids` 和 `action` 原子处理单图候选 | `annotations:write` |
| POST `/auto-label-runs/{run_id}/bulk-decision` | 跨样本批量应用或拒绝候选，返回逐样本 CAS 回执，并在 `auto_annotation_applications` 记录可撤销历史 | `annotations:write` |
| GET `/auto-label-runs/{run_id}/applications` | 分页查看本轮运行的草稿应用及撤销记录 | |
| POST `/auto-label-runs/{run_id}/applications/{application_id}/undo` | 基于前序修订校验与对象差集撤销一次批量或单图应用 | `annotations:write` |
| GET `/auto-label-runs/{run_id}/compare/{other_run_id}` | 按样本分页对比两次运行候选差异 | |
| GET `/samples/{sample_id}/candidates` | 读取样本关联自动标注候选分组与状态 | |
| GET `/assist-sources` | 列出支持交互式提示分割的已运行 Workflow App（`prompt-regions.v1` -> `regions.v1`） | `workflows:read` |
| POST `/samples/{sample_id}/assist/predict` | 使用当前提示点/框无状态调用运行中 Workflow App 返回预览区域 | `annotations:write`、`workflows:read` |
| POST `/samples/{sample_id}/quick-predict` | 为当前打开样本提交单图快速推理预测（202）并写入候选 | `annotations:write`、`annotations:run` |

运行提交参数包括 `request_id`、`deployment_instance_id`、`source_revision`、`expected_rules_revision`、`mode`、`sample_ids`、`unannotated_only`、`category_mapping`、`score_threshold` 和 `trial_run_id`。模型类别逐项映射到已启用的标注类别，显式忽略用 `null`。阈值默认 0.3。未指定样本时，`trial` 按样本顺序最多选 12 张，`batch` 选择最多 10,000 张符合条件的样本。批量需要同配置的成功试跑；重叠输入复用同一候选及其审阅状态。

运行结果和草稿分开保存。接受候选以当前样本修订、固定图片摘要与规则修订为前提，追加对象并生成草稿修订，之后仍需人工提交复核。零候选计为成功处理样本，可继续人工标注。服务在稳定执行凭证下提交逐图进度，取消或更换执行者后的旧进程无法提交候选。部署满载最多尝试三次。超时、确定性错误和工作进程中断后的未知推理结果保留在样本结果中，可创建关联重试。批次包含成功和失败样本时运行状态为 `partial`。

升级迁移 `104e9bc37ad2` 新建自动标注运行及样本结果表。worker 继续使用现有 `dataset-workspace` 队列，模型推理仍由异步 deployment 执行。无需新增运行时依赖。

## 2026-12-04 草稿与规则补充

`skipped` 保留全部对象并要求非空原因，样本状态同步为 `skipped`。跳过样本不得提交复核；恢复以正常草稿保存，清除旧审核。无目标仍与对象互斥，模型空结果不能自动设置无目标。

类别颜色和排列不推进 `rules_revision`。名称、说明、启用状态变化只清除引用相应类别的样本审核；无目标依据完整类别范围，因此类别语义变化也使无目标样本重新复核，并同步将作业下未处理的待审自动标注候选标记为 `stale`（过期后不可直接接受，需重新试跑）。单标签分类新增可用选项时，已有分类需要重新确认。全局说明变化影响全部样本，骨架变化影响关键点样本。预览返回 `affected_samples` 和 `change`，提交在同一事务重新计算并核对作业修订；未受影响的审核保留原审核依据，规则变更事件记录影响原因。

增量迁移 `d72f9a4b8103` 新增自动标注模板表 `auto_annotation_templates` 与应用撤销历史表 `auto_annotation_applications`。

批量 `action` 支持 `submit / approve / return`。提交逐图执行完整性校验，退回必须有原因，最多 100 图；全部资格满足后才原子写入。与自动候选跨图应用的逐图回执规则分开。

浏览器恢复副本使用 IndexedDB，按用户、项目、作业、样本、图片摘要隔离，保存基础内容与修订。旧 localStorage 副本成功迁移后移除；本地存储不可用明确提示，仍可在线保存。对象合并必须显式确认，重叠修改和删除冲突必须选择；合并后仍按最新样本与规则修订 CAS 保存。

### 图片批次与来源范围

增量迁移 `aa43f9271b0e` 登记新上传的 ZIP。worker 在解压前核对持久化摘要，在作业准备成功的同一事务中把批次置为 `validated` 并记录样本数。上传完成时样本数为 null。新作业复用批次时再次验证字节。已有作业继续读取自己的来源快照，历史无摘要批次可以沿原作业的准备路径读取。图片来源的像素上限由服务和 worker 的 `dataset_storage.max_annotation_image_pixels` 配置决定，默认 89,478,485。

数据集来源通过 `expected_content_revision` 固定内容，`sample_ids` 为所选样本的唯一 ID 列表，空列表表示全部。跨标注类型可复用图片，`copy_annotations` 必须为 false。图片批次使用整批范围。工作台支持 preparing、available、preparation_failed、preparation_cancelled 和 preparation_timed_out 筛选，状态与作业详情采用相同的最近准备结果。

## 语义分割掩膜

语义分割每个样本保存一张与原图同尺寸的掩膜。坐标以原图左上角为起点，像素从左到右、从上到下排列。传输格式 `uint16le-gzip-v1` 为一段 GZIP，解压后每个像素占两个小端字节。`0` 表示背景，`65535` 表示 ignore，类别像素值为 `category_id + 1`，类别编号范围为 `0–65533`。图片最多 16,777,216 像素，单边最多 16,384 像素。

| 方法 | 样本路径后缀 | 行为 | 权限 |
| --- | --- | --- | --- |
| GET | `/semantic-mask` | 返回当前掩膜的 `application/gzip`。可传小写十六进制 `sha256` 读取同作业、同样本的历史掩膜。 | annotations:read |
| PUT | `/semantic-mask` | 请求体为 `application/gzip`。查询参数包含 `expected_revision`、`expected_rules_revision`，可附 `disposition` 和 `reason`，用于保留掩膜时跳过样本。按既有 CAS 规则返回样本。 | annotations:read、annotations:write |

服务端从像素计算 `draft.semantic_mask` 中的 `sha256`、`width`、`height`、`category_ids` 和 `valid_pixels`。摘要覆盖解压后的原始字节。草稿、快照和恢复共用这些受管资产；已有掩膜引用也可通过普通草稿接口保存。提交复核需要至少一个有效像素，合法的整图背景可直接提交。编辑器的画笔为每个像素写入唯一索引，保留锁定类别占用的像素。锁定用于当前编辑会话。并发恢复按整张掩膜确认冲突选择。

发布的数据集将掩膜保存为独立的 16 位单通道 PNG。样本 `metadata.sample_media.semantic_mask` 登记索引和类别映射，数据集样本图像接口通过 `asset=mask` 读取。发布结果可以作为新的语义分割作业来源并复制掩膜。来源发布和复核子集发布保留像素索引、背景和 ignore。该数据集可用于标注作业往返，通用语义分割模型训练、实例转语义和外部掩膜包导入接入后需各自验证。

## 实例分割轮廓

实例分割使用草稿对象中的 `polygons`、`holes` 和可选 `rle`。每个轮廓使用原图坐标 `[x1, y1, x2, y2, …]`。同一实例可以包含多个区域。区域与已有 RLE 前景取并集，孔洞扣除前景并须位于实例内部。像素以中心点判定归属，边界框和面积从实际像素计算。发布保留纯多边形，带孔洞或原有掩膜的结果保存为列优先 COCO RLE。

实例编辑器支持闭合轮廓、编辑顶点、添加区域与孔洞、拆分独立区域和合并同类实例。发布时保存编辑轮廓元数据，本平台的后续作业可继续编辑同一轮廓。来源只有 COCO RLE 时仍保留原像素，并允许添加轮廓、挖孔、拆分或合并。

## 质量预检与实例转语义分割

### 作业质量预检（`POST /jobs/{job_id}/quality-check`）

- 请求体：`iou_threshold`（默认 `0.85`）、`min_area_px`（默认 `16`）、`min_edge_px`（默认 `4`）与 `scope`（`all` | `approved` | `active`）。
- 阻断级检查（`severity = "blocking"`）：引用不存在或已禁用类别、无效或越界几何、缺失异常结论或必填缺陷区域、待审或已通过语义分割样本缺少有效掩膜。
- 告警级检查（`severity = "warning"`）：同类高 IoU 重叠框（支持普通矩形框与 OBB 旋转框）、极小目标、零样本已启用类别、跳过或空图占比偏高及未完成复核样本提醒。

### 实例转语义分割（`POST /jobs/{job_id}/convert-to-semantic`）

- 请求体：`request_id`、`name`、可选 `source_version_id`（不传时转换当前草稿）、`scope`（`all` | `approved`）、`category_priority`（类别编号优先级列表，越靠前优先级越高，重叠像素按高优先级保留）以及 `expected_revision`。
- 异步操作 `convert_to_semantic` 复用现有 `annotation-workspace` 任务通道，为新作业独立拷贝原图并生成 `uint16le-gzip-v1` 索引掩膜（背景为 `0`，类别像素为 `category_id + 1`）；衍生样本初始状态为 `draft` / `unannotated` / `skipped`，不继承或伪造复核通过状态。
