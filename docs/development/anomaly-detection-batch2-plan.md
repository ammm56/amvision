# 工业异常与瑕疵检测第二批实施规划（Batch 2）

状态：Phase B2-0 – B2-5 已全部通过验收门禁并交付（2026-12-18）。依据 [ADR-0016](../decisions/ADR-0016-anomaly-detection-architecture.md) 与第一批基线 [工业异常与瑕疵检测实施基线](anomaly-detection-implementation-plan.md) 组织，第二批 5 模型（10 档位）已与第一批合并形成 10 模型 18 档位公开能力，并已同步转正至模型支持矩阵与运行时参考文档。

---

## 1. 目标、范围与全链路统一原则

在第一批（Phase 0–5：`patchcore`、`mh-patchcore`、`efficient-ad`、`supersimplenet`、`dinomaly`）端到端闭环稳定交付的基础上，本规划将第二批 **5 个工业异常检测模型（共 10 个预训练档位）** 完整接入 amvar 工作台，补齐强光照抗漂移、纯 CPU 工控机极速运行、1–8 图少样本冷启动、零样本视觉基础模型预筛与精细边界判别式分割五类核心工业场景。

| `model_type` | `model_scale` | 适用工业场景 | 训练 / 标定形态 | 静态导出支持 |
| --- | --- | --- | --- | --- |
| `inp-former` | `small` / `base` / `large` | 强光照波动、跨批次色差与纹理域漂移 | 无监督梯度训练（单图动态提取内生正常原型） | ONNX / OpenVINO / TensorRT 全支持 |
| `fre` | `default` | 无独立 GPU 的纯 CPU 低成本工控机极速检测 | 无监督浅层线性绑定自编码器训练 | ONNX / OpenVINO / TensorRT 全支持 |
| `foundad` | `dinov2-small` / `dinov2-base` / `dinov2-large` / `dinov3-base` | 新品换线 1–8 张正常图少样本冷启动 | 无监督轻量流形投影器 + CutPaste 自监督训练 | ONNX / OpenVINO / TensorRT 全支持（含 DINOv3 RoPE 四后端 `<= 1e-3` 实测通过） |
| `anomalyvfm` | `default` | 零样本视觉基础模型预筛（RADIO + DoRA） | 1 轮零样本单遍标定（不训练权重） | **仅 PyTorch（支持 CUDA / CPU，推荐 GPU）** |
| `glass` | `default` | 金属微划痕、玻璃崩边等精细边界判别分割 | 无监督全局梯度上升 GAS + 本地 DTD 纹理合成 LAS | ONNX / OpenVINO / TensorRT 全支持 |

### 全链路统一约束

1. **数据集与标注完全统一**：全部 5 个新模型统一复用 `amvision-anomaly-v1` 与 `mvtec-anomaly-v1`（单品类与多 SKU），沿用现有异常标注页（手动标注、交互式单图预测、自动标注 5 图预览与批量预标、版本发布），不引入平行数据集格式或额外标注流程。
2. **训练、AutoBatch、评估、部署、推理与 Workflow 一致**：
   - 沿用统一 `/models` 训练向导、显存占比 AutoBatch + 首轮 CUDA OOM 自动折半降批、不可变 `raw_calibration` + 可定稿 `active_thresholds` 双层阈值冻结、共享 `AnomalyPostProcessor`、亮/暗双主题只读阈值推理工作台、外部滑窗切片（Tiled Ensemble）及 Workflow 三端口节点（`core.model.anomaly` / `core.model.anomaly_batch`）。
3. **零新增 Python 依赖、严格离线**：
   - 经当前 `amvision` Conda 环境核对（`torch 2.12.1`、`torchvision 0.27.1`、`timm 1.0.31`、`safetensors 0.8.0`、`scikit-learn 1.9.1`、`scipy 1.18.1`、`opencv 5.1.0`），第二批全部 5 个模型均无需新增任何外部 Python 依赖。
   - `anomalyvfm` 在移除 `hf_hub_download` 后为纯 PyTorch + `safetensors` 实现（零 `huggingface_hub` / `transformers` 运行时依赖）；`glass` 上游已采用纯 `torchvision.transforms.v2` 与静态卷积高斯平滑（零 `imgaug` 依赖）。

```mermaid
flowchart LR
    DS["统一异常数据集与标注发布 (amvision-anomaly-v1 / mvtec-anomaly-v1)"] --> TR["统一训练与标定 Worker (Batch 1 + Batch 2)"]
    TR -->|"inp-former / fre / foundad / glass: 梯度训练与显存占比 AutoBatch"| MV["标准 ModelVersion (checkpoint + metadata.json)"]
    TR -->|"anomalyvfm: 1 轮零样本单遍标定 (轻量权重引用)"| MV
    MV --> EV["统一工业评估页 (AUROC / AUPRO / AUPIMO / FPR@Recall / 设默认阈值)"]
    MV -->|"inp-former / fre / foundad / glass"| CV["纯净前向导出 (ONNX / OpenVINO / TensorRT)"]
    MV -->|"anomalyvfm (PyTorch CUDA / CPU，推荐 GPU)"| DEP["统一部署管理 (冻结阈值快照 + 迁移包)"]
    CV --> DEP
    DEP --> INF["推理工作台 (亮/暗双主题 · 只读模型阈值)"]
    DEP --> AUTO["异常自动标注 (单图辅助 / 5图预览 / 批量预标)"]
    DEP --> WF["Workflow 三端口节点 (anomaly / heatmap_image / mask_image)"]
```

---

## 2. 已确认的关键架构决策

1. **决策 1：`AnomalyVFM` 零样本统一流转与跨机迁移包策略（已锁定方案 A）**
   - **统一入口与 `max_epochs` 契约**：`anomalyvfm` 接入现有 `/models` 训练向导，Step 2 **必选数据集**；遵循 `TrainingExecutionPolicyRequest.max_epochs >= 1`（`backend/service/api/rest/v1/routes/training_execution_schemas.py:91`），`max_epochs` 只读锁定为 `1（零样本单遍标定，不训练权重）`（与 `patchcore` 保持一致）。Worker 不执行梯度训练，支持两种标定模式：
     - `calibration_mode="dataset"`（默认）：在所选数据集的验证/正常样本上运行 1 遍前向推理，拟合产线工况 `raw_calibration` 与 `active_thresholds`（无异常样本时复用纯正常 `q=0.99` 回退）。
     - `calibration_mode="sigmoid_default"`：直接按模型原生 sigmoid `[0.0, 1.0]` 标尺写入 `image_min=0.0, image_max=1.0, raw_image_threshold=0.5, pixel_min=0.0, pixel_max=1.0, raw_pixel_threshold=0.5`（`threshold_source="zero_shot_sigmoid_default"`），支持无验证异常图时的零样本快速发布。
   - **本地轻量引用落盘**：`anomalyvfm/model.safetensors` 体积为 `1.42 GB` 且参数永久冻结。本地标定生成的 `best.pt` 仅保存轻量引用结构（约 2 KB，记录 `zero_shot_reference=True`、相对权重路径、预期 SHA-256、模型构造参数与 `input_spec`），推理加载时校验 SHA-256 并直读本地 `reserve/model-snapshots/anomalyvfm/model.safetensors`，避免同一机器重复复制 `1.42 GB` 权重。
   - **跨机部署迁移包采用方案 A（自包含打包）**：在 `backend/contracts/deployments/model_package.py` 的 `PortableInference` 新增向后兼容可选字段 `external_weights_file: str | None = None`（保持 `format_id = "amvision.model-deployment.v1"` 以及 `model_package_archive.py` 现有 `ZIP_STORED + allowZip64` 与 `32 GiB` 上限）。`package_manifest.py` 导出 `anomalyvfm` 部署迁移包时自动将引用的 `model.safetensors` 一并打入迁移包并计算 SHA-256 纳入清单；`package_import.py` 导入时校验哈希、落盘至目标项目受管存储，并改写还原后 `best.pt` 中的权重引用路径，确保目标机未预置资产时开箱可导入运行。
   - **PyTorch 运行时与设备边界**：`anomalyvfm` 声明 `supported_build_formats = ()`（仅支持 PyTorch 运行时）。后端转换服务与前端转换向导均显式拦截静态导出并提示直接前往部署页创建 PyTorch 部署。运行设备同时允许 **PyTorch CUDA 与 CPU**（推荐 CUDA；`768×768 FP32` 实测峰值显存仅 `1.50 GB`），选择 CPU 时不硬性阻止，但在前端界面与运行日志中显式提示纯 CPU 推理较慢。
2. **决策 2：`FoundAD` 四档位分辨率与 `DINOv3` 四后端导出边界**
   - `foundad` 覆盖 `4` 个预训练档位：`dinov2-small`、`dinov2-base`、`dinov2-large`（均默认 `518×518`，14 倍数，允许按 14 倍数下调至如 `392×392` / `224×224`）与 `dinov3-base`（默认 `512×512`，16 倍数，允许按 16 倍数下调至如 `256×256`）。
   - `dinov3-base` 采用旋转位置编码（RoPE），当前 `timm 1.0.31` 已实测零缺键离线加载（`162/162`），且 `vit_base_patch16_dinov3.lvd1689m` 已通过 `dynamo=False` 静态 ONNX 导出（`286 MB`）与数值一致性预检（ONNX Runtime 最大偏差 `3.6e-5`、OpenVINO 最大偏差 `5.0e-5`）。阶段 B2-3 将完成完整模型封装的四后端验收并补充 TensorRT FP32/FP16 实测；若 TensorRT 对特定 RoPE 算子存在硬限制，优先做导出兼容补丁，若确受限于厂商引擎则在规格层按档位显式收口导出格式并给出明确提示。
3. **决策 3：极少样本（1–8 shot）标定保护**
   - 针对 `foundad` 1–4 张正常图冷启动场景，若目标数据集无 `val` 且无 `test` 划分且 `train` 正常样本数 `<= 2`，禁止将训练集切空；允许自动在 `train` 正常样本自身执行标定（`validation_split_used="train_self"`）并写入明确告警，引导后续补充异常验证样本复核工作点。
4. **决策 4：第三方代码许可与权重许可边界**
   - `inp_former`、`foundad`、`anomalyvfm` 上游代码均为 Apache-2.0 / MIT 宽松许可，随源码移植保留各自 `LICENSE` 并在 [anomalib-core-notices.md](../legal/anomalib-core-notices.md)、[许可总览](../legal/README.md) 与 `backend/maintenance/release_assembly.py` 同步归档。
   - `dinov3-vit-base-patch16` 预训练权重遵循 Meta DINOv3 权重许可，在模型规格文档与法务清单中单独标明。

---

## 3. 本地预训练资产与辅助数据集核对清单

全部资产已存放于 `data/files/models/pretrained/anomaly/` 并登记于 `data/files/models/pretrained/anomaly/inventory.json`（共 `31` 项），均已完成离线 `timm` / `safetensors` 实测核验（**0 缺键**）：

| `model_type` | `model_scale` | 骨干 / 架构 | 默认 `SpatialSize` | 尺寸约束 | `normalization` | 本地相对路径（基于 `data/files/models/pretrained/anomaly/`） | 字节数 | SHA-256 | 实测键核验 |
| --- | --- | --- | --- | --- | --- | --- | ---: | --- | --- |
| `inp-former` | `small` | `vit_small_patch14_reg4_dinov2` | `392×392` | 14 倍数 | `imagenet` | `reserve/backbones/dinov2-vits14-reg4/dinov2_vits14_reg4_pretrain.pth` | `88,291,785` | `f433177089a681826f849f194ece3bb48f4d63fb38d32fc837e3dc7a4e5641fb` | 复用 Batch 1（0 缺键） |
| `inp-former` | `base` | `vit_base_patch14_reg4_dinov2` | `392×392` | 14 倍数 | `imagenet` | `reserve/backbones/dinov2-vitb14-reg4/dinov2_vitb14_reg4_pretrain.pth` | `346,393,545` | `73182a088cf94833c94b1666d1c99e02fe87e2007bff57b564fb6206e25dba71` | 复用 Batch 1（0 缺键） |
| `inp-former` | `large` | `vit_large_patch14_reg4_dinov2` | `392×392` | 14 倍数 | `imagenet` | `reserve/backbones/dinov2-vitl14-reg4/model.safetensors` | `1,217,515,128` | `c893d72294d4c327e631ff92f428dbc14c4f93cb5581b6c5f9d89bb5d17def27` | 复用 Batch 1（0 缺键） |
| `fre` | `default` | `resnet50.a1_in1k` (`layer3`) | `256×256` | `>= 64` | `imagenet` | `reserve/backbones/timm-resnet50-a1/resnet50_a1_0-14fe96d1.pth` | `102,483,913` | `14fe96d1f9fb311a60490082d2077e6e60427dcfe21839ddf934cce948f72b0f` | `258/258`（0 缺键） |
| `foundad` | `dinov2-small` | `vit_small_patch14_dinov2.lvd142m` | `518×518` | 14 倍数 | `imagenet` | `reserve/backbones/dinov2-vits14/dinov2_vits14_pretrain.pth` | `88,283,115` | `b938bf1bc15cd2ec0feacfe3a1bb553fe8ea9ca46a7e1d8d00217f29aef60cd9` | `174/174`（0 缺键） |
| `foundad` | `dinov2-base` | `vit_base_patch14_dinov2.lvd142m` | `518×518` | 14 倍数 | `imagenet` | `reserve/backbones/dinov2-vitb14/dinov2_vitb14_pretrain.pth` | `346,378,731` | `0b8b82f85de91b424aded121c7e1dcc2b7bc6d0adeea651bf73a13307fad8c73` | `174/174`（0 缺键） |
| `foundad` | `dinov2-large` | `vit_large_patch14_dinov2.lvd142m` | `518×518` | 14 倍数 | `imagenet` | `reserve/backbones/dinov2-vitl14/dinov2_vitl14_pretrain.pth` | `1,217,586,395` | `d5383ea8f4877b2472eb973e0fd72d557c7da5d3611bd527ceeb1d7162cbf428` | `342/342`（0 缺键） |
| `foundad` | `dinov3-base` | `vit_base_patch16_dinov3.lvd1689m` | `512×512` | 16 倍数 | `imagenet` | `reserve/model-snapshots/dinov3-vit-base-patch16/model.safetensors`（同目录 `config.json`） | `342,579,728` | `1f9ed8a2378d65e24bb710ba522ac9fa7be4e036d7aefb4384ce022833926332` | `162/162`（0 缺键） |
| `anomalyvfm` | `default` | RADIO + DoRA (`r=64`) | `768×768` | 16 倍数 | `zero-to-one` | `reserve/model-snapshots/anomalyvfm/model.safetensors`（同目录 `config.json`） | `1,421,491,228` | `50a219ba436ed656ad3c0405f9e81df8ad00b2e715c98be66d7e2edb62a83a37` | `<All keys matched successfully>`（`532` 张量，`768×768 FP32` 峰值显存 `1.50 GB`） |
| `glass` | `default` | `wide_resnet50_2` (`layer2`/`layer3`) | `288×288` | 16 倍数 | `imagenet` | `assets/timm-wide-resnet50-2-racm-in1k/weights/wide_resnet50_racm-8234f177.pth` | `275,853,271` | `8234f177589d8239cc335ec7f23d69c8c7a323f9a0ba0f9df830ccb66a6f83fa` | `258/258`（0 缺键） |

`glass` 辅助纹理数据集（已校验与上游官方哈希一致）：
- 相对路径：`reserve/auxiliary-datasets/dtd-r1.0.1.tar.gz`
- 字节数：`625,239,812`
- SHA-256：`e42855a52a4950a3b59612834602aa253914755c95b0cff9ead6d07395f8e205`
- 内容校验：有效 `.tar.gz`，共 `5,724` 成员、含 `5,640` 张 JPEG 纹理图（`dtd/images/<category>/*.jpg`）。
- 缓存与降级策略：首次训练时自动解压至受管本地缓存目录并复用；显式关闭 `use_dtd_dataset=False` 或边缘环境缺失该包时回退纯 Perlin 噪声局部合成（`anomaly_source_path=None`）。

---

## 4. `anomalib_core` 增量移植与 10 项离线/稳定性补丁

源码移植源为 `projectsrc/anomalib/src/anomalib/`，目标目录为 `backend/service/application/models/anomalib_core/`。全量重写导入为 `backend.service.application.models.anomalib_core.*`，保持 `models/image/__init__.py` 按需惰性导入，且运行时代码不得直接引用 `projectsrc/`。

1. **`inp_former` — 补丁 1（修复 `large` 档位层索引顺序与非正方形输入 Bug）**：在 `InpFormerModel.__init__` 中先根据 `encoder_name` 解析 `arch_config["target_layers"]`（`large` 为 `[4, 6, 8, 10, 12, 14, 16, 18]`），再构造 `TimmFeatureExtractor(..., pretrained_weights_path=...)`，避免 `large` 误用 `2..9` 层；同时修复 `torch_model.py:329` 中 `side = int(math.sqrt(...))` 仅假设正方形网格导致矩形 14 倍数输入 reshape 崩溃的问题，改为按 `(grid_h, grid_w) = (x.shape[2] // 14, x.shape[3] // 14)` 动态重塑特征图。
2. **`inp_former` — 补丁 2（静态导出算子兼容）**：将推理打分中的 `torch.sort(anomaly_map_flat, dim=1, descending=True)` 替换为 `torch.topk(..., sorted=False)`，提升 ONNX / OpenVINO / TensorRT 导出与数值稳定性。
3. **`inp_former` — 补丁 3（防除零 NaN）**：在 `GlobalCosineHmAdaptiveLoss.forward` 中对 `mean_dist = point_dist.mean()` 增加 `.clamp_min(1e-8)` 保护。
4. **`fre` — 补丁 4（动态推断 `TiedAE.input_dim`）**：支持传入 `input_size=(H, W)` 与 `pretrained_weights_path`，初始化时通过冻结 `feature_extractor + avg_pool2d` 无梯度 dry-run 自动推导 `input_dim` 并将 `latent_dim` 钳位至 `<= input_dim`，彻底解决上游硬编码 `65536` 在非 `256×256` 或变更 `pooling_kernel_size` 时的形状崩溃。
5. **`foundad` — 补丁 5（严格离线编码器加载）**：重写 `foundad/components/encoder_loader.py`，始终使用 `timm.create_model(timm_name, pretrained=False, dynamic_img_size=True)` 并经 `offline_weights.load_local_backbone_weights(..., strict_backbone=True)` 离线加载；缺失权重直接抛出 `ValueError`。
6. **`foundad` — 补丁 6（训练/推理路径解耦）**：`FewShotAugmentation` 与 `CutPasteUnion` 仅在训练循环调用，不进入评估与静态导出前向图。
7. **`anomalyvfm` — 补丁 7（零 `huggingface_hub` 离线加载 + 标准输出契约）**：彻底删除 `hf_hub_download`，要求显式传入本地 `weights_path: Path` 经 `safetensors.torch.load_file(..., device="cpu")` 与 `load_state_dict(strict=True)` 加载；将 `AnomalyVFMModel.forward()` 规范化为返回 `InferenceBatch(pred_score=anomaly_score.reshape(-1), anomaly_map=anomaly_maps)`，并在非 CUDA 设备禁用隐式 `bfloat16`/`fp16` autocast。
8. **`glass` — 补丁 8（离线 DTD 缓存 + 降级模式）**：移植纯 `torchvision.transforms.v2` 实现的 `PerlinAnomalyGenerator` 与 `MultiRandomChoice`，移除 `download_and_extract`，改为受管本地 DTD 缓存目录加载并支持 `anomaly_source_path=None` 降级。
9. **`glass` — 补丁 9（`calculate_center` 字典批次兼容）**：兼容 `batch["image"]` 字典与 `Batch` 对象，对齐平台统一 `DataLoader`。
10. **`glass` — 补丁 10（`RescaleSegmentor` 动态输出尺寸与导出规整）**：确保推理与导出路径按当前输入 `(H, W)` 输出 `[B, 1, H, W]`，与 `AnomalyExportWrapper` 对齐且不含训练期 `augmentor` / `gradient_ascent` 分支。

---

## 5. 后端服务、AutoBatch、导出与部署迁移包扩展契约

### 5.1 领域规格与控制面注册

| 模块路径 | 变更内容 |
| --- | --- |
| `backend/service/domain/models/anomaly_model_spec.py` | 新增 5 个 `model_type` 常量、10 个预训练档位（总计 10 模型 18 档位）、`GLASS_DTD_ARCHIVE_REL`、`AnomalyModelSpec.is_zero_shot`；`anomalyvfm` 声明 `supported_build_formats=()`、`default_normalization="zero-to-one"` |
| `backend/service/domain/models/model_input_spec.py` | 扩展 `build_anomaly_model_input_spec()` 支持 5 个新模型及对应默认归一化 |
| `backend/service/domain/models/platform_model_support.py` | 纳入 5 个新 `model_type` 至平台支持集合 |
| `backend/service/application/datasets/formats/export_support.py` | 为 5 个新模型登记 `amvision-anomaly-v1` 与 `mvtec-anomaly-v1` 支持 |
| `backend/service/application/runtime/targets/runtime_target.py` | 纳入 5 个新 `model_type` 至异常运行时目标解析集合 |
| `backend/service/application/models/anomaly/artifact_metadata.py` | 扩充 `AnomalyModelTypeLiteral`；新增 `threshold_source="zero_shot_sigmoid_default"` 与 `validation_split_used="train_self" \| "zero_shot_default"` |
| `backend/contracts/deployments/model_package.py` | 在 `PortableInference` 新增向后兼容可选字段 `external_weights_file: str | None = None`，保持 `format_id = "amvision.model-deployment.v1"` 不变 |
| `backend/service/api/rest/v1/routes/anomaly_training_tasks/schemas.py` | 扩充请求模型类型字面量与新模型可选参数校验 |
| `backend/service/api/rest/v1/routes/training_parameter_{schemas,capabilities,catalog}.py` | 登记 5 模型专属结构化参数 Schema、默认值与数值边界 |

### 5.2 显存占比 AutoBatch 探针与训练数值策略

- **`backend/service/application/models/anomaly/batch_probe.py`**：
  - `inp-former` / `fre` / `foundad`：复用 `resolve_training_batch_size` 注入真实前向 + 反向 loss 探针（沿用已过滤冻结参数的优化器显存估算）；`fre` 在 CPU 上返回轻量默认批大小（`16`）。
  - `glass`：探针先构造与当前 batch 匹配的 dummy `model.center` 再执行含 GAS 梯度上升的真实 `GlassModel.forward`，准确测量峰值显存。
  - `anomalyvfm`：使用无梯度前向显存探针（`_profile_no_grad_cuda_batch`）为标定阶段选批。
- **混合精度数值边界（`trainer.py`）**：
  - `inp-former` / `foundad`：冻结 ViT 骨干在 Ampere+ GPU 上启用 BF16 AMP，不支持 BF16 时回退 FP32（防 FP16 ViT 溢出）。
  - `glass`：固定 FP32 训练，规避 `BCELoss` 与 GAS `torch.autograd.grad` 在 FP16 autocast 下的数值异常。
  - `fre`：纯 CPU / CUDA FP32 均保持极速低显存。

### 5.3 导出拦截与 `AnomalyVFM` 方案 A 迁移包契约

- **`backend/service/application/models/anomaly/conversion_task_service.py`**：在 `preview_conversion_task` 与 `create_conversion_task` 中强制检查 `spec.supports_build_format(request.target_format)`；对 `anomalyvfm` 明确抛出 `InvalidRequestError`，引导直接创建 PyTorch 部署。
- **`backend/contracts/deployments/model_package.py`、`backend/service/application/deployments/package_manifest.py` & `package_import.py`**（方案 A）：
  - 在 `PortableInference` 上新增向后兼容可选字段 `external_weights_file: str | None = None`，沿用 `format_id = "amvision.model-deployment.v1"` 以及 `model_package_archive.py` 现有 `ZIP_STORED + allowZip64` 与 `32 GiB` 归档上限。
  - 当打包对象为 `anomalyvfm` 且 `best.pt` 为 `zero_shot_reference=True` 时，自动解析其引用的本地 `model.safetensors`，写入迁移包独立槽位并计算 SHA-256 纳入清单。
  - 导入还原时强制校验 `model.safetensors` SHA-256，将其落盘至目标项目受管文件目录，并在还原后的 `best.pt` 中将权重路径更新为目标项目内相对 URI，保障跨机零预置自包含运行。
- **`anomalyvfm` 设备运行提示**：`trainer.py` 与 `runtime/anomaly/predictors.py` 同时支持 PyTorch CUDA 与 CPU；在 CPU 上加载或标定时记录明确的慢速推理告警日志，不硬性阻断执行。

---

## 6. 前端工作台全链路适配规范

保持与现有界面布局、交互简洁度和亮/暗双主题完全一致：

1. **`frontend/web-ui/src/modules/models/training-parameter-support.ts`**：
   - 新增 5 模型参数字段定义、默认值及输入尺寸整除校验（`inp-former` / `foundad(dinov2-small / dinov2-base / dinov2-large)` 校验 14 倍数；`foundad(dinov3-base)` / `anomalyvfm` / `glass` 校验 16 倍数；`fre` 校验 `>= 64`）。
2. **`frontend/web-ui/src/modules/models/components/ModelTrainingForm.vue` & `useModelTrainingState.ts`**：
   - `anomalyvfm`：Step 2 必选数据集；Step 4 `最大训练轮数` 只读锁定为 `1（零样本单遍标定，不训练权重）`（遵循 `max_epochs >= 1` 契约，与 `patchcore` 一致），将 `标定方式` 提升至基础参数区；批次大小区块保留 AutoBatch（用于标定推理显存控制）；选择 CPU 设备时显示明确慢速推理提示（不阻止提交）。
   - `fre` / `foundad` / `glass` / `inp-former`：复用统一显存占比 AutoBatch 区块与简短场景提示，隐藏 YOLO 专属 AMP 与保存设置。
3. **`frontend/web-ui/src/modules/models/pages/ModelOperationsPage.vue` & `ModelConversionForm.vue`**：
   - 当转换源模型类型为 `anomalyvfm` 时，`conversionTargetOptions` 返回空列表，并在目标步骤清晰提示“AnomalyVFM 为零样本 PyTorch 视觉基础模型，不支持静态格式导出，请直接前往部署页创建 PyTorch 部署”（部署页允许选择 CUDA 或 CPU，选择 CPU 时展示慢速推理提示）。
4. **其余模块零平行改造**：数据集导入、标注工作台、异常评估详情页、部署管理、在线推理工作台（亮/暗双主题）、异常自动标注（5 图预览 / 批量 / 单图交互）与 Workflow 编辑器均自动兼容全部 10 个异常模型。

---

## 7. Phase B2-0 → B2-5 分阶段详细实施步骤与验收门禁

所有后端命令先执行 `conda activate amvision` 后在仓库根目录运行；每个阶段验收完成后须确认无占用进程并彻底清理仓库根目录 `.tmp/`。

### Phase B2-0：`anomalib_core` 增量移植、10 项补丁与法务归档

- [x] **B2-0.1 源码裁剪移植与 10 项离线/稳定性补丁**（2026-12-18 已验收：`test_anomalib_core_offline_weights.py` 5/5 全绿，覆盖 10 项补丁与全部 18 档断网离线加载）
  - `[NEW]` `backend/service/application/models/anomalib_core/models/image/{inp_former,fre,foundad,anomalyvfm,glass}/`（含 `glass/dtd_cache.py`；`multi_random_choice.py` 与 `perlin.py` 已复用既有模块）
  - `[MODIFY]` `backend/service/application/models/anomalib_core/models/__init__.py`、`models/image/__init__.py`（惰性导入）
- [x] **B2-0.2 法务与发行归档更新**（2026-12-18 已验收：`tests/test_release_assembly.py` 34/34 全绿）
  - `[MODIFY]` `docs/legal/anomalib-core-notices.md`、`docs/legal/README.md`、`backend/maintenance/release_assembly.py`（补录 `inp_former` / `foundad` / `anomalyvfm` MIT 声明及 DINOv3 权重许可说明）
- [x] **B2-0.3 断网离线权重加载测试**（2026-12-18 已验收）
  - `[MODIFY]` `tests/test_anomalib_core_offline_weights.py`：在禁止外网 socket 条件下验证全部 18 档（含新增 10 档）与 `dtd-r1.0.1.tar.gz` 缓存解压全部通过，缺失路径严格抛出 `ValueError`。
- **Phase B2-0 验收门禁**：
  ```powershell
  conda activate amvision
  python -m ruff check backend tests
  python -m pytest tests/test_anomalib_core_offline_weights.py
  ```

### Phase B2-1：领域规格、控制面注册与参数 Schema

- [x] **B2-1.1 领域模型与平台支持矩阵注册**（2026-12-18 已验收）
  - `[MODIFY]` `anomaly_model_spec.py`、`model_input_spec.py`、`platform_model_support.py`（动态汇聚）、`export_support.py`、`runtime_target.py`、`artifact_metadata.py`、`anomaly_training_tasks/schemas.py`。
- [x] **B2-1.2 结构化训练参数 Schema 与预训练目录登记验证**（2026-12-18 已验收）
  - `[MODIFY]` `training_parameter_schemas.py`、`training_parameter_capabilities.py`、`training_parameter_catalog.py`、`anomaly_pretrained_catalog.py`。
  - 校验 `AnomalyPretrainedModelCatalogSeeder` 可幂等登记全部 10 模型 18 档位（含 `glass` 的 `dtd_archive` 辅助资产）。
- [x] **B2-1.3 控制面回归测试**（2026-12-18 已验收：`test_model_profiles.py` 9/9、`test_local_auth_api.py` 9/9 全绿）
  - `[MODIFY]` 同步更新 `tests/test_model_profiles.py`、`tests/test_local_auth_api.py`（动态校验通过）。
- **Phase B2-1 验收门禁**：
  ```powershell
  conda activate amvision
  python -m ruff check backend tests
  python -m pytest tests/test_model_profiles.py tests/test_local_auth_api.py tests/test_anomalib_core_offline_weights.py
  ```

### Phase B2-2：离线训练器、AutoBatch 探针、极少样本与零样本标定

- [x] **B2-2.1 5 模型训练/标定器与 AutoBatch 显存探测**（2026-12-18 已验收）
  - `[MODIFY]` `backend/service/application/models/anomaly/{trainer.py,batch_probe.py,dataset_loader.py,training_task_service.py}`、`backend/service/domain/models/anomaly_model_spec.py`、`backend/service/application/models/anomalib_core/models/image/foundad/components/augmentation.py`、`backend/service/application/models/anomalib_core/models/image/inp_former/components/loss.py`（修复 BF16 autocast 反向 hook dtype 保持）。
- [x] **B2-2.2 自动化训练、标定与 AutoBatch 测试**（2026-12-18 已验收：`test_anomaly_training_and_calibration.py` + `test_training_batch_policy.py` + `test_anomaly_evaluation_and_thresholds.py` 26/26 全绿，ruff 0 报错）
  - `[MODIFY]` `tests/test_anomaly_training_and_calibration.py`：覆盖 5 新模型离线训练烟测、`foundad` 2-shot 极少样本（`train_self`）、`anomalyvfm` `dataset` 与 `sigmoid_default` 双标定（`< 64 KB` 轻量引用 + CPU 告警）、`glass` 有/无 DTD 降级、`fre` 纯 CPU 闭环与 5 模型 AutoBatch 显存探测。
- **Phase B2-2 验收门禁**：
  ```powershell
  conda activate amvision
  python -m ruff check backend tests
  python -m pytest tests/test_anomaly_training_and_calibration.py tests/test_training_batch_policy.py tests/test_anomaly_evaluation_and_thresholds.py
  ```

### Phase B2-3：四后端纯净前向导出、PyTorch 专属拦截与方案 A 迁移包

- [x] **B2-3.1 转换格式拦截与导出适配**（2026-12-18 已验收）
  - `[MODIFY]` `backend/service/application/models/anomaly/{conversion_task_service.py,exporter.py}`。
- [x] **B2-3.2 `AnomalyVFM` PyTorch 运行时与方案 A 迁移包自包含打包**（2026-12-18 已验收）
  - `[MODIFY]` `backend/contracts/deployments/model_package.py`、`backend/service/application/runtime/anomaly/{predictors.py,runtime.py}`、`backend/service/application/runtime/targets/anomaly.py`、`backend/service/application/deployments/{package_manifest.py,package_import.py}`。
- [x] **B2-3.3 四后端一致性与迁移包回归测试**（2026-12-18 已验收：`test_anomaly_export_and_parity.py` + `test_anomaly_deployment_package_transfer.py` 12/12 全绿；`inp-former` / `fre` / `foundad(dinov2-small)` / `foundad(dinov3-base)` 含 DINOv3 RoPE / `glass` 均实测通过 PyTorch + ONNXRuntime + OpenVINO + TensorRT FP32 四后端 `<= 1e-3` 一致性，`anomalyvfm` 方案 A 迁移包脱离默认预置目录独立推理一致）
  - `[MODIFY]` `tests/test_anomaly_export_and_parity.py`（验证 `inp-former`、`fre`、`foundad`、`glass` 四后端 `score_norm` / `pixel_norm` 误差 `<= 1e-3`，并验证 `anomalyvfm` 转换提交返回预期 `InvalidRequestError`）。
  - `[MODIFY]` `tests/test_anomaly_deployment_package_transfer.py`（验证 `anomalyvfm` 迁移包内含 `model.safetensors`、SHA-256 校验与跨项目脱离源预置目录导入还原成功）。
- **Phase B2-3 验收门禁**：
  ```powershell
  conda activate amvision
  python -m ruff check backend tests
  python -m pytest tests/test_anomaly_export_and_parity.py tests/test_anomaly_deployment_package_transfer.py
  ```

### Phase B2-4：前端工作台适配与单测构建

- [x] **B2-4.1 训练与转换表单适配**（2026-12-18 已验收）
  - `[MODIFY]` `training-parameter-support.ts`、`useTrainingParameters.ts`、`useModelTrainingState.ts`、`ModelTrainingForm.vue`、`PlatformBaseModelPickerDialog.vue`、`ModelOperationsPage.vue`、`ModelConversionForm.vue`、`DeploymentCreateWizard.vue`。
- [x] **B2-4.2 前端单元测试与生产构建**（2026-12-18 已验收：Vitest 4 文件 74/74 全绿，`vue-tsc --noEmit && vite build` 0 报错通过）
  - `[MODIFY]` `training-parameter-support.test.ts`、`ModelTrainingForm.test.ts`、`PlatformBaseModelPickerDialog.test.ts`、`tests/frontend/models/test_model_operations_page.ts`。
- **Phase B2-4 验收门禁**：
  ```powershell
  npm --prefix frontend/web-ui run test -- --run src/modules/models/training-parameter-support.test.ts src/modules/models/components/ModelTrainingForm.test.ts src/modules/models/components/PlatformBaseModelPickerDialog.test.ts tests/frontend/models/test_model_operations_page.ts
  npm --prefix frontend/web-ui run build
  ```

### Phase B2-5：真实 `Q:\MVTec_AD\data` 精度实测、亮暗浏览器 E2E 与公开文档转正

- [x] **B2-5.1 真实工业数据 5 模型精度实测**（2026-12-18 已验收：7 组实测全通过，硬件环境 NVIDIA GeForce RTX 3060 Laptop GPU；`fre` 使用纯 CPU）
  - 实测汇总表（测试集 `bottle` 83 张，`bottle + tile` 多 SKU 200 张；全部使用离线预置权重与统一评估管线）：

| 模型与档位 | 数据与配置 | 训练 / 标定耗时 | 推理延迟 | Image AUROC | Pixel AUROC | AUPRO@0.30 | AUPIMO | FPR@Recall99 | Image F1 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `inp-former` (`small`) | 单 SKU `bottle`（209→83，`392×392`，15 ep，CUDA AutoBatch=15） | `246.6 s` | `36.5 ms` | `1.0000` | `0.9754` | `0.9422` | `0.7532` | `0.0000` | `0.9920` |
| `inp-former` (`small`) | 多 SKU `bottle + tile`（439→200，`392×392`，15 ep，CUDA AutoBatch=15） | `484.1 s` | `34.1 ms` | `1.0000`（`bottle` `1.0000` / `tile` `1.0000`） | `0.9713` | `0.9181` | `0.7507` | `0.0000` | `1.0000`（0 FP / 0 FN） |
| `fre` (`default`) | 纯 CPU `bottle`（209→83，`256×256`，30 ep，Fixed=16，`device="cpu"`，冻结特征缓存） | `108.7 s` | PyTorch CPU `82.3 ms` / OpenVINO CPU `39.8 ms` | `0.9873` | `0.9738` | `0.8726` | `0.3082` | `0.1000` | `0.9844`（Recall 100%，0 FN） |
| `foundad` (`dinov2-base`) | 4-shot `bottle`（4→83，`518×518`，30 ep，CUDA AutoBatch=4） | `39.0 s` | `234.9 ms` | `0.9373` | `0.8311` | `0.6993` | `0.0912` | `1.0000` | `0.9231` |
| `foundad` (`dinov3-base`) | 4-shot `bottle`（4→83，`512×512`，30 ep，CUDA AutoBatch=4） | `43.2 s` | `171.3 ms` | `0.9976` | `0.9722` | `0.9439` | `0.4902` | `0.0500` | `0.9841`（1 FP / 1 FN） |
| `anomalyvfm` (`default`) | 0-shot `bottle`（0 权重训练，1 遍标定，`768×768`，CUDA AutoBatch=16，`ckpt=2,339 B`） | `214.4 s` | GPU FP32 `2547.7 ms` | `0.9841` | `0.9491` | `0.9010` | `0.7780` | `0.4500` | `0.9683` |
| `glass` (`default`) | `bottle` + 本地 `dtd-r1.0.1.tar.gz`（209→83，`288×288`，25 ep，CUDA AutoBatch=13） | `4176.3 s` | `39.9 ms` | `0.9984` | `0.9766` | `0.9563` | `0.7378` | `0.0500` | `0.9841` |

- [x] **B2-5.2 亮 / 暗双主题实时浏览器全链路验收**（2026-12-18 已验收：7/7 检查项全部通过，0 控制台错误、0 页面异常、0 失败 HTTP 请求）
  - 首轮实测暴露并顺带修复两项真实缺陷与一项文案微瑕：（1）补全异常训练版本元数据 `task_type` / `category_names` 并向前端 4 处 `conversionSourceIssue(...)` 透传 `task_type`；（2）在 `DeploymentCreateWizard.vue` 与 `DeploymentSourcePickerDialog.vue` 补齐异常模型 PyTorch 原始权重直接部署条目（`sourceKind: "model-version"`），保障零转换产物的 `anomalyvfm` 可在界面直接创建部署并展示 CPU 慢速提示；（3）补齐部署向导 Step 1 异常任务输出摘要中文/英文显示。
  - 二轮亮/暗双主题全链路验收确认：10 家族 18 档位选择器、`fre` AutoBatch/CPU、`foundad` `dinov2-base`/`dinov3-base` 分辨率自动切换（`518×518` ↔ `512×512`）、`anomalyvfm` 只读 `max_epochs=1` 标定表单与转换页拦截、部署向导 PyTorch 直接部署与 CPU 提示、`fre-onnx-live` 启动及 `bottle_defect.png` 实时同步推理（`判定 异常`，`异常分数 0.79`，`服务端 77.9 ms`）、`FRE-Bottle-实测评估` 详情页以及 `/annotations` 与 `/workflows` 页面均正常通过，所有隔离进程已停止且 `.tmp/` 已彻底清理。
- [x] **B2-5.3 公开文档转正**（2026-12-18 已验收）
  - 已同步更新 `docs/development/anomaly-detection-implementation-plan.md`、`docs/reference/models/support-matrix.md`、`docs/architecture/models/deployment-runtime.md` 与 `docs/decisions/ADR-0016-anomaly-detection-architecture.md`（升级为 10 模型 18 档位，标注 `anomalyvfm` PyTorch 专属且支持 CUDA/CPU、方案 A 迁移包边界及 `fre` 纯 CPU 推荐）。

---

## 8. 工程排雷清单与文档转正纪律

1. **尺寸整除差异**：`inp-former` 与 `foundad(dinov2-small / dinov2-base / dinov2-large)` 必须为 `14` 倍数，`foundad(dinov3-base)`、`anomalyvfm` 与 `glass` 必须为 `16` 倍数；前后端校验须按 `(model_type, model_scale)` 精确区分。
2. **`inp_former` `large` 层索引与非正方形输入陷阱**：上游 `__init__` 先建编码器再解析 `large` 目标层，移植时必须先解析层索引再构造 `TimmFeatureExtractor`；同时上游 `torch_model.py:329` 使用 `side = int(math.sqrt(...))` 仅假设正方形网格，必须改为 `(grid_h, grid_w) = (x.shape[2] // 14, x.shape[3] // 14)` 以兼容矩形 14 倍数输入。
3. **`fre` 维度硬编码陷阱**：严禁保留上游硬编码 `input_dim=65536`，必须按输入尺寸与 `pooling_kernel_size` 动态推导。
4. **`glass` 数值精度陷阱**：GAS 阶段包含 `torch.autograd.grad` 与 `BCELoss`，严禁在 FP16 autocast 上下文中直接调用，训练固定使用 FP32。
5. **`anomalyvfm` 契约、设备与迁移包边界**：严格遵循 `max_epochs >= 1`（只读锁定 `1`，不执行梯度训练）与 Step 2 必选数据集；同时兼容 CUDA 与 CPU（推荐 CUDA，CPU 显式慢速提示）；本地标定采用轻量引用避免重复占用 `1.42 GB`，跨机导出迁移包通过 `PortableInference.external_weights_file` 按方案 A 随包打入并做 SHA-256 完整性校验，导入测试须覆盖脱离本地预置目录的独立还原。
6. **`foundad` 1–2 shot 验证切分边界**：极少样本下无 `val`/`test` 时启用 `train_self` 回退，严禁切分导致 `train` 为空。
7. **文档转正纪律**：各阶段在通过对应验收门禁前，不得提前修改 `docs/reference/models/support-matrix.md` 或 `docs/architecture/models/deployment-runtime.md` 宣称第二批模型已上线；每个 Phase 通过后同步勾选本文件第 7 节条目并记录提交号与实测结果。
