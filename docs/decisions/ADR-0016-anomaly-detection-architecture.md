# ADR-0016：工业异常与瑕疵检测架构与算法栈

## 状态

已接受，第一批（Phase 0–5：5 模型 8 档位）与第二批（Phase B2-0 – B2-5：5 模型 10 档位）均已实施交付，合计 **10 模型 18 档位**（2026-12-18）。

唯一详细实施基线与分阶段验收清单见[工业异常与瑕疵检测实施基线](../development/anomaly-detection-implementation-plan.md)（第一批）与[工业异常与瑕疵检测第二批实施规划](../development/anomaly-detection-batch2-plan.md)（第二批）。第一批与第二批共 10 个离线模型（18 档位）、`mvtec-anomaly-v1` 数据集格式、四后端纯净前向导出、`AnomalyVFM` PyTorch 专属直接部署与方案 A 跨机迁移包、Workflow 三端口节点与外部滑窗切片已通过全部验收门禁并同步转正至公开支持矩阵与运行时参考文档；第三批规划项在通过验收门禁前仍属于后续演进边界，不作为当前公开运行时能力宣称。

## 背景

工业视觉质检普遍存在正常样本充足、异常样本稀缺、高分辨率微小瑕疵、多 SKU 混线、光照与批次漂移以及装配逻辑错误等场景，仅靠有监督目标检测、分类或实例分割模型无法覆盖未知缺陷兜底与低样本冷启动需求。amvar 需要一套本地优先、可离线运行、覆盖训练、评估、导出、部署、推理、自动标注闭环与 Workflow 编排的工业异常检测体系。

直接以第三方包形式引入 `anomalib` 会带来过重传递依赖（CLI、在线实验日志器、matplotlib 可视化与多套可选大模型依赖），并在运行阶段触发隐式联网权重下载，与 amvar 的本地离线部署、Bundled Python Runtime 及既有 `pytorch_lightning` 版本约束冲突。同时，若将归一化、阈值判定、连通域提取或滑窗切片直接写入 ONNX / OpenVINO / TensorRT 导出计算图，会导致跨后端算子兼容性问题与数值漂移，并使现场阈值调整被迫重新转换模型。因此，需要在现有模块化单体、独立 Worker 与统一推理守护进程框架下明确架构边界。

## 决策

1. **核心源码内嵌隔离与全离线运行**：基于 `anomalib` v2.9.x 裁剪移植至 `backend/service/application/models/anomalib_core/`（对齐 `rfdetr_core` 隔离范式），重写包路径并适配项目现有 `pytorch_lightning`，剔除 CLI、在线日志器、matplotlib 可视化、视频模型与未选型图像模型，实行惰性导入与严格离线本地权重加载。依赖仅增量引入 `timm`、`scikit-learn`、`safetensors` 三项最小依赖，并按 Apache-2.0 规范随仓库与发行包归档第三方许可及修改声明。
2. **三层工业算法栈与明确淘汰清单**：
   - 第一批（首发 5 个核心模型、8 个预训练档位）：`patchcore`（经典单类标杆）、`mh-patchcore`（流式有界内存协方差记忆库）、`efficient-ad`（`small` / `medium`，高速产线与边缘端主力）、`supersimplenet`（无监督 / 监督双模式数据闭环主力）、`dinomaly`（`small` / `base` / `large`，多 SKU 统一与复杂纹理主力）。
   - 明确淘汰 `padim`、`stfpm`、`fastflow`、`reverse-distillation`，不纳入平台支持矩阵，避免位置敏感度高、生态位被替代或量化稳定性差的模型带来长期维护与回归成本。
   - 第二批（已交付 5 个核心模型、10 个预训练档位）：`foundad`（`dinov2-small`/`dinov2-base`/`dinov2-large`/`dinov3-base`，1–8 张图少样本冷启动）、`anomalyvfm`（零样本 PyTorch 预筛，支持 CUDA/CPU 且推荐 GPU，跨机迁移采用方案 A 自包含打包）、`inp-former`（`small`/`base`/`large`，抗光照与批次域偏移）、`fre`（纯 CPU 工控机极速方案）及 `glass`（结合本地 DTD 纹理合成实现精细边界判别分割）。
   - 第三批特种扩展：`cfm`（3D / RGB-D 跨模态异常检测，复用既有 `amvision-rgbd-v1` / `amvision-point-cloud-v1` 契约）以及基于 Workflow 编排的“监督模型（已知缺陷）+ 异常模型（未知缺陷）+ 本地 VLM 灰区复判”双轨架构。
3. **默认整图 `Resize` 预处理与可选中心裁剪**：第一批全部 5 个模型默认采用全图 `ModelInputSpec.preprocess="resize"`，避免上游默认 `Resize + CenterCrop` 裁掉边缘 12.5% 区域造成工业边缘微瑕漏检，并保持热图与原图 1:1 对齐。其中 `efficient-ad` 因内部执行 ImageNet 归一化采用 `normalization="zero-to-one"`，其余 4 个模型采用 `normalization="imagenet"`。保留可选 `center_crop_size` 高级训练参数，仅在显式启用时固化至制品元数据并在后处理还原原图坐标。
4. **纯净前向导出图与四后端统一后处理**：ONNX、OpenVINO IR 与 TensorRT Engine 仅导出纯净前向计算图，输入输出张量固定为 `input: float32[B, 3, H, W] -> (pred_score: float32[B], anomaly_map: float32[B, 1, H, W])`。输入契约、原始标定参数、生效阈值与切片配置固化在伴随制品 `metadata.json`（`amvar.anomaly-artifact.v1`）中，由 amvar 在 PyTorch、ONNX Runtime、OpenVINO 与 TensorRT 四后端执行完全一致的确定性后处理（分数归一化、阈值判定、原图坐标还原、二值掩膜、连通域 `defect_regions[]` 提取及 8-bit 灰度热图生成）。
5. **双层阈值冻结与只读推理治理**：训练完成后向 `ModelVersion` 写入不可变的原始标定统计 `raw_calibration`（有异常验证集时使用 F1 自适应阈值，纯正常验证集时回退至正常样本分位数 `q=0.99` 并标记回退来源）与默认操作阈值 `active_thresholds`。评估页允许工程师结合零漏检指标一键更新 `ModelVersion` 的推荐操作阈值而不覆盖 `raw_calibration`；部署创建向导默认继承模型版本阈值并允许按工位显式覆写，锁定进入 `DeploymentInstance` 运行快照及部署迁移包；推理页 `模型阈值` 严格只读，防止现场随意改动已发布判定标准。
6. **双数据集格式与单/多 SKU 统一建模**：在复用既有 `amvision-anomaly-v1` 格式基础上新增 `mvtec-anomaly-v1`，统一支持单品类目录树（`train/good`、`test/<defect>`、`ground_truth/<defect>`）与多 SKU 目录树（`<sku>/train/good`、`<sku>/test/<defect>`、`<sku>/ground_truth/<defect>`）的 ZIP 直接导入，并无损映射至现有 `sample_media.Anomaly(label, category, defect, mask)` 契约，不引入平行私有字段。
7. **通用标注发布与按训练模式智能适配 `train` 划分**：保持标注发布链路通用化，不在数据集发布阶段按特定算法硬性限制 `train` 集构成。无监督单类模型在训练前检查（preflight）自动将 `train` 集过滤为仅含 `normal` 样本并显式记录过滤数量与提示；`supersimplenet` 监督模式在 preflight 强制校验 `train` 同时包含正常与异常样本且所有训练异常样本具备像素掩膜。
8. **高分辨率切片集成采用协议先行、后置落地策略**：首期在 `metadata.json` 中预留 `tiling: null` 并在 `anomalib_core` 保留 `Tiler` 工具，优先打通整图端到端训练、导出、部署、推理、自动标注与 Workflow 闭环；最后阶段交付训练与推理成对的外部滑窗切片及羽化热图拼接，且切片逻辑保持在静态导出图之外，不破坏四后端导出稳定性。
9. **面向产线验收的工业评估指标体系**：评估报告同时输出整图指标（AUROC、F1、Precision、Recall、AUPR、混淆矩阵、分数分布直方图）、产线零漏检导向指标（`FPR@Recall=95%/99%/100%` 及对应推荐阈值）、像素定位指标（Pixel AUROC、Pixel F1、AUPRO、AUPIMO）、按 SKU（`category`）与缺陷子类（`defect`）拆解统计以及典型误报/漏检热图快照。
10. **异常推理工作台视觉与语义边界**：遵循既定异常热图工作台规范，业务判定（`判定 异常` 橙色 / `判定 正常`）与服务状态（`推理成功` 绿色）明确分离；右侧色标固定标注 `异常分数`（范围 `0.0 → 1.0`，不称概率）；提供图层切换与透明度调节；不编造无依据的缺陷类别名称、GT 或物理面积；保持亮暗双主题数据、布局与控件语义一致。
11. **异常检测自动标注闭环**：将 `anomaly` 接入项目内已部署模型自动标注适配层，支持编辑器单图交互式辅助（写入 `is_anomalous` 与可编辑区域掩膜）及批量自动标注（含 5 图不落库预览），形成“无监督部署初筛 → 自动预标注 → 人工修正 → `SuperSimpleNet` 监督微调”的数据飞轮。
12. **Workflow 三端口直连与双轨复判扩展边界**：新增核心节点 `core.model.anomaly` 与 `core.model.anomaly_batch`，暴露 `anomaly`（`anomaly-result.v1`）、`heatmap_image`（`image-ref.v1`）、`mask_image`（`image-ref.v1`）三个输出端口，与 OpenCV 尺寸/面积量测、图像保存、通用规则判定、PLC/MES 协议及本地 VLM 灰区复判节点直接连线编排；VLM 语义/逻辑复判以 Workflow 组合实现，不内嵌到核心异常检测训练与部署框架。

## 与既有决策的关系

- [ADR-0001：模块化单体与独立 Worker](ADR-0001-modular-monolith-with-workers.md)：异常检测训练、评估、转换与推理沿用独立 Worker、队列与推理守护进程架构，不新建平行微服务。
- [ADR-0002：Bundled Python Runtime](ADR-0002-bundled-python-runtime.md)：新增依赖（`timm`、`scikit-learn`、`safetensors`）与本地预训练权重目录约定必须兼容同目录 Python 离线分发，不依赖运行期联网安装。
- [ADR-0004：模型 Deployment Runtime 参数](ADR-0004-model-deployment-runtime-options.md)：异常检测部署沿用既有的 PyTorch / ONNX Runtime / OpenVINO / TensorRT 后端、设备与精度参数治理边界。
- [ADR-0006：任务终态、转换发布与节点超时治理](ADR-0006-task-execution-and-runtime-reliability.md)：异常训练、评估与转换任务遵守既有终态语义与不可变制品发布规则。
- [ADR-0011：工业二维视觉节点覆盖与节点粒度](ADR-0011-industrial-vision-node-coverage.md)：异常检测模型节点归属 `core.model.*`，与 `opencv.nodes` 几何量测和 Core 业务规则节点解耦，模型输出不直接替代物理尺寸标定。
- [ADR-0015：3D Metrology 节点包与三维测量边界](ADR-0015-3d-metrology.md)：3D / RGB-D 跨模态异常检测（`cfm`）归入后续第三批规划，复用既有 `amvision-rgbd-v1` / `amvision-point-cloud-v1` 数据契约，不与二维图像协议混淆。

## 未采用方案

| 方案 | 未采用原因 |
| --- | --- |
| 直接 `pip install anomalib` 作为运行依赖 | 传递依赖过重（CLI、在线日志器、matplotlib 与多项可选重依赖），默认行为含隐式联网下载，与离线发行及现有 `pytorch_lightning` 边界冲突。 |
| 保留 `padim` / `stfpm` / `fastflow` / `reverse-distillation` | 分别在位置对齐敏感度、生态位重合或 TensorRT/OpenVINO 量化稳定性上存在明显短板，已被第一批 5 个模型完整覆盖。 |
| 将归一化、阈值判定与滑窗切片内置于 ONNX / OpenVINO / TensorRT 导出图 | 引入动态形状、控制流或非标准算子，增加多推理引擎编译失败与数值漂移风险，且调整操作阈值时被迫重新转换模型。 |
| 沿用上游默认 `Resize(256) + CenterCrop(224)` 预处理 | 固定裁掉图像四周 12.5% 边界，导致边缘缺陷盲区并破坏原图与热图的直接空间对应关系。 |
| 在推理页面允许操作员直接临时修改判定阈值 | 破坏已发布产线部署判定标准的受控冻结、可追溯与可复现治理原则。 |
| 在标注发布阶段禁止 `train` 集包含异常图 | 阻碍 `SuperSimpleNet` 监督微调及同一数据集版本在多算法间的复用。 |
| 将 VLM-AD（如 LLaVA）直接内嵌到核心异常检测训练与部署器 | 多模态大模型资源形态与轻量视觉检测部署差异极大，通过 Workflow 将低置信度灰区样本路由至本地多模态节点更易控制节拍与维护边界。 |

## 影响

- **依赖与法务归档**：`requirements.txt` 与 `requirements_cpu.txt` 需增量加入 `timm`、`scikit-learn`、`safetensors`；`docs/legal/README.md`、`docs/legal/anomalib-core-notices.md` 及 `backend/maintenance/release_assembly.py`（`SOURCE_LICENSE_NOTICES`）须同步归档上游 Apache-2.0 许可与声明。
- **平台控制面与迁移兼容性**：扩展 `model_task_types.py`、`platform_model_support.py`、`dataset_formats.py`、`package_manifest.py`、`package_import.py` 与 `auto_annotation_deployments.py` 支持 `anomaly` 时，须同步更新既有控制面测试与部署包元数据文件槽位校验，不破坏已有检测/分类/分割/姿态/OBB 链路。
- **文档治理与实施纪律**：本 ADR 不授权跳步实现或提前将未交付契约写入现网文档。各项改动须按[工业异常与瑕疵检测实施基线](../development/anomaly-detection-implementation-plan.md)分阶段实施并逐项通过验收门禁后，再同步更新 `docs/architecture/models/`、`docs/reference/models/support-matrix.md`、`docs/reference/datasets/README.md` 与 `docs/api/`。
