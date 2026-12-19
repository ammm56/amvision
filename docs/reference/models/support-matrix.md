# 模型支持矩阵

本文是当前模型与任务组合的能力入口，只描述正式代码路径。`projectsrc/` 仅用于开发期参考，不属于运行时、发行包或默认测试的必需依赖；可选参考数值测试在资源存在时读取它。

## 模型与任务

按 `model_type` 与 `task_type` 配对，当前[平台注册表](../../../backend/service/domain/models/platform_model_support.py)共支持 **15 个模型家族、6 类任务、28 个组合**。同一组合下的 `model_scale`、推理后端和设备不重复计数。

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

RF-DETR 仅支持检测与实例分割。YOLOE、SAM3、LocateAnything 通过自定义节点和工作流运行，单独管理。标注工作台还提供语义分割编辑，不能据此推断存在语义分割训练模型。

异常检测包含 10 个离线模型和 18 个预训练档位，详见[模型规格](../../../backend/service/domain/models/anomaly_model_spec.py)与[输入尺寸](input-sizes.md)。

| 模型 | `model_scale` | 使用说明 |
| --- | --- | --- |
| PatchCore、MH-PatchCore、SuperSimpleNet | `default` | SuperSimpleNet 支持无监督与监督模式 |
| EfficientAD | `small`、`medium` | 按档位核对输入尺寸 |
| Dinomaly、INP-Former | `small`、`base`、`large` | 按档位选择本地预训练权重 |
| FRE | `default` | 可用于纯 CPU 工控机 |
| FoundAD | `dinov2-small`、`dinov2-base`、`dinov2-large`、`dinov3-base` | 支持少样本训练 |
| AnomalyVFM | `default` | 零样本标定，仅支持 PyTorch CUDA 或 CPU。迁移包包含并校验 `model.safetensors` |
| GLASS | `default` | 使用本地 DTD 纹理合成缺陷 |

训练、评估与推理入口见[异常检测 API](../../api/anomaly.md)，部署阈值与运行时限制见[运行时配置](../../architecture/models/deployment-runtime.md#异常检测纯前向运行时与外部滑窗边界)。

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

### 验证范围

- **YOLOX、YOLOv8/11/26、RF-DETR** 共 18 个组合。[2026-10-13 短链验证](../../operations/code-audit-20261013.md)使用小数据集、固定 batch 1 和 FP32。首轮通过 16 组，YOLO26 与 RF-DETR 的实例分割使用原模型续验通过。前端覆盖主要页面与节点预览，未逐组通过界面重跑训练。
- **异常检测**另有 10 个组合。[第一批记录](../../development/anomaly-detection-implementation-plan.md)包含离线训练、标定、转换一致性、自动标注和滑窗验证。[第二批记录](../../development/anomaly-detection-batch2-plan.md)包含 MVTec AD 实样、选定档位的四后端 FP32 对照、AnomalyVFM 迁移包和工作台验证。各项结果限于记录中的权重、输入、设备与精度。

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

YOLOX、YOLOv8/11/26 和 RF-DETR 的 18 组短链入口如下。

```powershell
python -m tests.integration.model_task_e2e_matrix --start-processes
```

该入口覆盖真实数据导入、导出、短训练、评估、三类转换文件、独立进程同步和异步推理及清理。[脚本](../../../tests/integration/model_task_e2e_matrix.py)的任务列表不含 `anomaly`。异常检测应按上述两批记录和下列专项用例单独验证，筛选运行仅证明所选子集。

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
