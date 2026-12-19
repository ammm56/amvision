# 数据集格式

## 统一入口

- [导入规则](imports.md)
- [导出格式](exports.md)
- [模型与数据集格式契约](model-contract.md)

## 分类

- [目录分类格式](classification.md)

## 检测与实例分割

- [COCO Detection](coco-detection.md)
- [COCO Instance Segmentation](coco-segmentation.md)
- [VOC Detection](voc-detection.md)
- [VOC Instance Segmentation](voc-instance-segmentation.md)
- [YOLO Detection](yolo-detection.md)
- [YOLO Segmentation](yolo-segmentation.md)

## 姿态与 OBB

- [COCO Pose](coco-pose.md)
- [YOLO Pose](yolo-pose.md)
- [DOTA OBB](dota-obb.md)

## 异常检测

- [异常检测格式（`amvision-anomaly-v1` / `mvtec-anomaly-v1`）](mvtec-anomaly.md)

## 专用样本

连接器参考、RGB-D、点云和异常检测均支持带 `samples.json` 的专用样本包。字段、资源配对与导入示例见[样本媒体](../../development/dataset-sample-media.md)。各类样本的用途和可训练任务见[格式契约](model-contract.md)。

格式是否可用以服务端格式注册表为准。未登记格式不会因为本文出现而自动成为公开能力。
