# 数据集导入与统一格式

## 目标

数据集导入把外部 ZIP 转换为平台管理的数据集版本。backend-service 接收上传，Worker 异步解析并校验。能否用于训练取决于任务类型、模型和样本划分。

[格式注册表](../../../backend/contracts/datasets/dataset_formats.py)定义导入和导出能力。[训练格式映射](../../../backend/service/application/datasets/formats/export_support.py)进一步限制各模型可读取的导出格式。

## 当前格式

下表列出统一格式 ID。上传时 `format_type` 使用格式族名，导出时 `format_id` 使用带版本的标识。两者的对应关系见[格式契约](model-contract.md)。

| 任务 | 格式 ID |
|---|---|
| detection | `coco-detection-v1`、`voc-detection-v1`、`yolo-detection-v1` |
| segmentation | `coco-instance-seg-v1`、`voc-instance-seg-v1`、`yolo-instance-seg-v1` |
| pose | `coco-keypoints-v1`、`yolo-pose-v1` |
| classification | `imagenet-classification-v1` |
| obb | `dota-obb-v1`、`yolo-obb-v1` |
| anomaly | `amvision-anomaly-v1`、`mvtec-anomaly-v1` |
| connector-reference | `amvision-connector-reference-v1` |
| rgbd | `amvision-rgbd-v1` |
| point-cloud | `amvision-point-cloud-v1` |

格式 id 同时固定任务类型与序列化规则，不使用只有 `coco` 或 `yolo` 的模糊公开标识。

## 处理链

```text
upload zip
  -> persist package + DatasetImport record
  -> enqueue task
  -> safe extract to staging
  -> detect/validate format
  -> parse samples, categories and splits
  -> normalize annotations
  -> write DatasetVersion and content revision
  -> publish manifest/statistics
  -> clean completed staging
```

提交接口只保存上传包和待处理记录；Worker 根据 DatasetImport id 还原请求并处理。成功时 DatasetVersion 与 import 状态在受控事务内提交，失败时保留结构化 issue 和诊断日志。

## 安全解压

- 拒绝绝对路径、盘符、`..`、软链接逃逸和目标目录越界；
- 限制文件数、单文件大小和解压总量；
- staging 目录按 import id 隔离；
- 原始 zip 不作为训练目录直接读取；
- 只有完成写入并校验 manifest 的 DatasetVersion 才能被训练任务引用。

## 规范化

- 类别映射固定写入 DatasetVersion；名称必须非空、唯一、无首尾空白且不包含任何换行分隔符（包括 Unicode 行分隔符），源格式及 `class_map` 映射后的名称统一在发布版本前校验，避免训练输出 `labels.txt` 后才出现类别数量或顺序冲突；
- 内部 bbox 使用 zero-based pixel 且右下边界 exclusive；
- segmentation 统一为可验证的 polygon/RLE 表达；
- pose 保存 keypoint schema、visibility 和顺序；
- OBB 保存四点多边形并规范点序；
- split 固定为明确的 train/val/test 归属；
- 图片尺寸、hash、媒体类型和相对对象路径进入 manifest。

导入不会修改原始标注含义来“猜测修复”错误数据。坐标越界、类别冲突、缺图、重复样本和损坏文件进入结构化问题列表，并按错误级别决定是否拒绝。

## 目录与持久化

外部 zip、staging 和最终 DatasetVersion 使用不同目录。最终版本只保存 ObjectStore 相对 key；开发机或用户上传目录的绝对路径不进入公开 manifest。

创建和派生路径会形成新版本，并记录来源版本和转换摘要。当前实现另有显式内容修订路径，可在版本号不变的情况下切换 content_revision；修订请求需校验预期内容revision，并按依赖规则处理。旧内容可能被清理，不能仅凭dataset_version_id或历史目录路径保证内容不变。需要可复现读取的训练、导出和标注任务必须固定内容revision，并持有有效内容快照或受保护引用，详见[内容实现](../../../backend/service/application/datasets/content.py)。

## 导出与训练

导出器从指定的 DatasetVersion 生成训练或交换文件。常规训练读取兼容的 DatasetExport，异常检测训练还可直接引用数据集版本。模型不会直接读取上传的 ZIP。

格式细节：

- [COCO detection](coco-detection.md)
- [COCO instance segmentation](coco-segmentation.md)
- [COCO keypoints](coco-pose.md)
- [VOC detection](voc-detection.md)
- [VOC instance segmentation](voc-instance-segmentation.md)
- [YOLO detection](yolo-detection.md)
- [YOLO instance segmentation](yolo-segmentation.md)
- [YOLO pose](yolo-pose.md)
- [ImageNet classification](classification.md)
- [DOTA / YOLO OBB](dota-obb.md)
- [异常检测与 MVTec AD](mvtec-anomaly.md)
- [专用样本与配对资产](../../development/dataset-sample-media.md)

## 实现入口

- 格式注册表：`backend/contracts/datasets/dataset_formats.py`
- 导入服务：`backend/service/application/datasets/imports/service.py`
- 格式解析：`backend/service/application/datasets/imports/formats/`
- 导出服务：`backend/service/application/datasets/exports/`
- 数据集领域：`backend/service/domain/datasets/`
- API：`backend/service/api/rest/v1/routes/datasets/`

## 明确边界

- 未标注图片包和视频抽帧可从[标注工作台](../../design/frontend/annotation-pages-design.md)创建作业。已有数据集版本也可选作来源。人工编辑、交互辅助或自动标注完成后，可直接发布或从快照生成数据集版本。数据集 ZIP 导入仍按上表校验格式。
- 不把某个模型仓库的数据目录当平台内部格式。
- 不在请求线程同步解压和解析大型数据集。
- 不允许格式探测结果覆盖调用方明确指定且通过校验的任务类型。
