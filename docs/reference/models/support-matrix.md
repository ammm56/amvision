# 模型支持矩阵

本文是当前模型与任务组合的能力入口，只描述正式代码路径。`projectsrc/` 仅用于开发期参考，不属于运行时、发行包或默认测试的必需依赖；可选参考数值测试在资源存在时读取它。

## 模型与任务

| model_type | 正式任务 |
| --- | --- |
| `yolox` | `detection` |
| `yolov8` | `detection / classification / segmentation / pose / obb` |
| `yolo11` | `detection / classification / segmentation / pose / obb` |
| `yolo26` | `detection / classification / segmentation / pose / obb` |
| `rfdetr` | `detection / segmentation` |
| `patchcore` | `anomaly` |
| `mh-patchcore` | `anomaly` |
| `efficient-ad` | `anomaly` |
| `supersimplenet` | `anomaly` |
| `dinomaly` | `anomaly` |
| `inp-former` | `anomaly` |
| `fre` | `anomaly` |
| `foundad` | `anomaly` |
| `anomalyvfm` | `anomaly` |
| `glass` | `anomaly` |

RF-DETR classification、pose 和 OBB 不属于当前公开能力。YOLOE、SAM3 走 Custom Node/Workflow Runtime，不属于 DeploymentInstance 模型注册主链。异常检测正式公开 **10 个离线模型（18 个预训练档位）**：第一批 5 模型（`patchcore/default`、`mh-patchcore/default`、`efficient-ad/{small,medium}`、`supersimplenet/default` 支持无监督与监督双模式、`dinomaly/{small,base,large}`）与第二批 5 模型（`inp-former/{small,base,large}`、`fre/default` 推荐纯 CPU 工控机极速部署、`foundad/{dinov2-small,dinov2-base,dinov2-large,dinov3-base}` 面向 1–8 图少样本冷启动、`anomalyvfm/default` 面向零样本单遍标定与 PyTorch 直接部署、`glass/default` 结合本地 DTD 纹理合成实现精细边界分割）。其中 `anomalyvfm` 仅支持 PyTorch 运行时（支持 CUDA / CPU，推荐 CUDA GPU；不支持 ONNX / OpenVINO / TensorRT 静态导出，跨机部署通过方案 A 自包含迁移包随包打入并校验 `model.safetensors`）。架构与双层阈值边界见 [ADR-0016](../../decisions/ADR-0016-anomaly-detection-architecture.md)。

## 状态

- `tested`：公开代码路径已接通，并有自动化或真实 artifact smoke。
- `implemented`：代码路径已接通，仍应按实际数据、设备和目标 runtime 验收。
- `—`：不支持，不能在 API 或 UI 中作为可选能力公开。

## 端到端矩阵

数据集导入导出是任务级能力；部署和推理同时包含 sync/async 控制面；Workflow 表示存在通用模型节点和正式 Runtime 调用面。

| model | task | 导入/导出 | 训练/验证 | 评估 | ONNX/OpenVINO/TensorRT | 部署/推理 | Workflow | 前端 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| YOLOX | detection | tested | tested | tested | tested | tested | tested | implemented |
| YOLOv8 | detection | tested | tested | tested | tested | tested | tested | implemented |
| YOLOv8 | classification | tested | tested | tested | tested | tested | tested | implemented |
| YOLOv8 | segmentation | tested | tested | tested | tested | tested | tested | implemented |
| YOLOv8 | pose | tested | tested | tested | tested | tested | tested | implemented |
| YOLOv8 | obb | tested | tested | tested | tested | tested | tested | implemented |
| YOLO11 | detection | tested | tested | tested | tested | tested | tested | implemented |
| YOLO11 | classification | tested | tested | tested | tested | tested | tested | implemented |
| YOLO11 | segmentation | tested | tested | tested | tested | tested | tested | implemented |
| YOLO11 | pose | tested | tested | tested | tested | tested | tested | implemented |
| YOLO11 | obb | tested | tested | tested | tested | tested | tested | implemented |
| YOLO26 | detection | tested | tested | tested | tested | tested | tested | implemented |
| YOLO26 | classification | tested | tested | tested | tested | tested | tested | implemented |
| YOLO26 | segmentation | tested | tested | tested | tested | tested | tested | implemented |
| YOLO26 | pose | tested | tested | tested | tested | tested | tested | implemented |
| YOLO26 | obb | tested | tested | tested | tested | tested | tested | implemented |
| RF-DETR | detection | tested | tested | tested | tested | tested | tested | implemented |
| RF-DETR | segmentation | tested | tested | tested | tested | tested | tested | implemented |
| PatchCore | anomaly | tested | tested | tested | tested | tested | tested | tested |
| MH-PatchCore | anomaly | tested | tested | tested | tested | tested | tested | tested |
| EfficientAD | anomaly | tested | tested | tested | tested | tested | tested | tested |
| SuperSimpleNet | anomaly | tested | tested | tested | tested | tested | tested | tested |
| Dinomaly | anomaly | tested | tested | tested | tested | tested | tested | tested |
| INP-Former | anomaly | tested | tested | tested | tested | tested | tested | tested |
| FRE | anomaly | tested | tested | tested | tested | tested | tested | tested |
| FoundAD | anomaly | tested | tested | tested | tested | tested | tested | tested |
| AnomalyVFM | anomaly | tested | tested（零样本单遍标定） | tested | —（仅 PyTorch） | tested（CUDA / CPU） | tested | tested |
| GLASS | anomaly | tested | tested | tested | tested | tested | tested | tested |

2026-10-13 真实短链覆盖上述 18 组合：首轮 16 通过，YOLO26 segmentation 与 RF-DETR segmentation 使用原模型续验通过。表内 `tested` 表示当前 nano、固定 batch 1、fp32、小数据集的调用与产物验证，不代表所有 scale、精度、设备或长期运行均已验收；首次数值拒绝与 GPU 租约冲突仍保留在 [代码与链路核对](../../operations/code-audit-20261013.md) 中。前端另完成主要页面与实际节点预览验证，未逐项通过 UI 重跑全部训练组合。

`implemented` 不是精度承诺。模型准确率取决于数据、标注、训练参数、checkpoint、评估口径和目标 runtime；进入现场前必须使用目标数据与硬件验收。

## 数据格式

| task | 导入/导出格式 |
| --- | --- |
| classification | ImageNet directory / `imagenet-classification-v1` |
| detection | COCO、VOC、YOLO / `coco-detection-v1`、`voc-detection-v1`、`yolo-detection-v1` |
| segmentation | COCO、YOLO、VOC indexed mask / `coco-instance-seg-v1`、`yolo-instance-seg-v1`、`voc-instance-seg-v1` |
| pose | COCO Keypoints、YOLO Pose / `coco-keypoints-v1`、`yolo-pose-v1` |
| obb | DOTA、YOLO OBB / `dota-obb-v1`、`yolo-obb-v1` |
| anomaly | 标准样本媒体、MVTec AD 单品类与多 SKU / `amvision-anomaly-v1`、`mvtec-anomaly-v1` |

完整字段和目录规范见 [模型数据集格式](../datasets/model-contract.md)。公开注册表不保留未实现格式占位。

## 运行时后端

| backend | 当前边界 |
| --- | --- |
| `pytorch` | 训练输出验证、部署和推理 |
| `onnxruntime` | ONNX artifact 加载与推理 |
| `openvino` | CPU/GPU/NPU 取决于设备和 OpenVINO 环境 |
| `tensorrt` | NVIDIA GPU，要求 wheel、DLL、engine 和 driver 版本匹配 |

转换 artifact 必须实际加载和推理，不能只以文件生成成功作为通过。

## 评估边界

评估按任务和入口区分。平台独立 segmentation 评估当前使用项目内 COCO-style AP 与 mask IoU，OBB 使用 rotated IoU；pose 独立评估使用真实 pycocotools bbox/keypoints AP。训练 Core 的检测、分割和姿态评估另有 pycocotools 路径，不能据此把全部平台评估都描述成同一实现。

公开指标不是参考 validator 全部 stats 的逐字段复制；应同时核对 checkpoint、split、阈值、预处理、maxDets 与类别/关键点映射。训练期 best checkpoint 使用各 Core 的明确指标，segmentation 的 bbox 与 mask 指标分开比较。实现入口为 `backend/service/application/models/evaluation/` 下的 `segmentation_evaluation.py`、`pose_evaluation.py`、`obb_evaluation.py`、`coco_style_metrics.py` 和 `pycocotools_metrics.py`。

RF-DETR 当前不公开 LoRA/PEFT，不接受任意 Python optimizer callable。配置必须可序列化、可复现、可审计。

## 验收入口

统一矩阵入口：

```powershell
python -m tests.integration.model_task_e2e_matrix --start-processes
```

该入口覆盖真实数据导入、导出、短训练、评估、三类转换 artifact、独立进程 sync/async 推理和清理。筛选运行只能证明子集，不能替代完整矩阵。

其他证据：

- `tests/integration/test_non_detection_runtime_backend_smoke_matrix.py`
- `tests/integration/test_yolov8_detection_runtime_backend_smoke.py`
- `tests/test_rfdetr_segmentation_task_smoke.py`
- `tests/test_non_detection_training_model_type_matrix.py`
- `tests/test_anomalib_core_offline_weights.py`
- `tests/test_mvtec_anomaly_dataset_format.py`
- `tests/test_anomaly_training_and_calibration.py`
- `tests/test_anomaly_evaluation_and_thresholds.py`
- `tests/test_anomaly_export_and_parity.py`
- `tests/test_anomaly_deployment_package_transfer.py`
- `tests/test_anomaly_auto_annotation.py`
- `tests/test_workflow_anomaly_nodes.py`
- `tests/test_anomaly_tiled_ensemble.py`
- `docs/api/postman/` 中的模型与 Workflow collection

长期训练、精度对比和持续负载不放入默认快速 pytest；执行方式见 [full core 验收](../../development/model-validation.md) 和 [完整发行栈排障](../../operations/release-full-troubleshooting.md)。

## 事实来源

- 模型/任务注册表与训练参数 registry
- 数据集格式注册表
- conversion planner 与 runtime backend registry
- Deployment/Workflow 节点 catalog
- OpenAPI 与前端 bootstrap capability

新增组合必须先完成实现和测试，再更新本矩阵；不能先把未实现项写成 `implemented`。
