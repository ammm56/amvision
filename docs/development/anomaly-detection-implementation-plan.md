# 工业异常与瑕疵检测实施基线

状态：第一批（Phase 0–5：5 模型 8 档位，2026-12-17）与第二批（Phase B2-0 – B2-5：5 模型 10 档位，2026-12-18）已全部通过验收门禁，平台工业异常检测 **10 模型 18 档位**端到端闭环已正式交付。依据 [ADR-0016](../decisions/ADR-0016-anomaly-detection-architecture.md) 组织；第二批增量实施详情与真实工业数据实测见 [工业异常与瑕疵检测第二批实施规划](anomaly-detection-batch2-plan.md)。第三批规划项在通过验收门禁前仍不作为当前已交付功能。

---

## 1. 目标、范围与关联文档

本规划面向 amvar 本地优先工业视觉工作台，基于 `anomalib` v2.9.x 裁剪内嵌核心构建端到端异常与瑕疵检测能力，覆盖数据集导入与标注、离线训练与标定、工业指标评估与阈值定稿、四后端纯净前向导出、部署与只读阈值推理、异常自动标注闭环、Workflow 三端口编排以及高分辨率滑窗切片集成。

| 批次 / 范围 | 纳入内容 | 明确边界 |
| --- | --- | --- |
| 第一批（Phase 0–5 首发闭环） | `patchcore`、`mh-patchcore`、`efficient-ad`（`small`/`medium`）、`supersimplenet`（无监督/监督双模式）、`dinomaly`（`small`/`base`/`large`）；`amvision-anomaly-v1` + `mvtec-anomaly-v1`（单品类与多 SKU）；纯净前向 ONNX / OpenVINO / TensorRT 导出与四后端统一后处理；双层阈值冻结；推理工作台；异常自动标注；Workflow 三端口节点；Phase 5 外部滑窗切片集成 | 全部运行与训练严格离线；不通过 `pip install anomalib` 引入完整上游包；首期不修改既有检测/分类/分割/姿态/OBB 公开契约 |
| 第二批（Phase B2-0 – B2-5 已交付） | `foundad`（`dinov2-small`/`dinov2-base`/`dinov2-large`/`dinov3-base`，1–8 图少样本）、`anomalyvfm`（零样本 PyTorch 预筛，支持 CUDA / CPU，推荐 GPU，方案 A 跨机迁移包）、`inp-former`（`small`/`base`/`large`，抗光照与批次漂移）、`fre`（纯 CPU 工控机极速方案）、`glass`（精细边界判别分割 + 本地 DTD 合成） | 全部 5 个模型（10 档位）已完成离线移植、训练/标定、AutoBatch、导出/迁移包、真实 MVTec AD 实测与亮/暗双主题浏览器验收（与第一批合计 10 模型 18 档位）；详见 [第二批实施规划](anomaly-detection-batch2-plan.md) |
| 第三批（特种模态与双轨复判） | `cfm`（3D / RGB-D 跨模态异常检测）；Workflow 双轨编排（监督检测/分割 + 异常模型 + 灰区样本路由本地 VLM 复判） | `cfm` 复用既有 `amvision-rgbd-v1` / `amvision-point-cloud-v1`；VLM 逻辑复判以 Workflow 节点组合实现，不内嵌到核心异常训练器 |
| 明确排除 | `padim`、`stfpm`、`fastflow`、`reverse-distillation`；在线实验追踪（W&B / Comet / MLflow / Gradio）；导出计算图内置归一化/阈值/滑窗；推理页临时修改阈值；视频异常模型 | 不再维护已淘汰算法，不引入 `FrEIA`、`open-clip-torch`、`ollama`、`matplotlib`、`jsonargparse` |

### 关联文档

| 文档 | 用途 |
| --- | --- |
| [ADR-0016：工业异常与瑕疵检测架构与算法栈](../decisions/ADR-0016-anomaly-detection-architecture.md) | 架构决策、未采用方案与长期边界 |
| [工业异常与瑕疵检测第二批实施规划](anomaly-detection-batch2-plan.md) | 第二批 5 模型（10 档位）详细实施步骤、离线补丁与验收门禁 |
| [推理结果-异常热图-暗色设计规范](../design/frontend/prompts/推理完整设计请求/推理结果-异常热图-暗色.txt) | 异常推理工作台视觉、语义、交互与亮暗双主题硬性约束 |
| [许可、来源与贡献](../legal/README.md) | 第三方许可与发行归档规范 |
| [模型支持矩阵](../reference/models/support-matrix.md) | 平台当前已落地模型矩阵（随阶段验收后同步更新） |
| [模型部署导入导出](model-deployment-import-export.md) | 部署迁移包清单、哈希校验与快照还原约定 |
| [标注页面设计](../design/frontend/annotation-pages-design.md) | 异常标注页面、区域编辑与发布流程 |
| [自动标注设计](../design/frontend/auto-annotation-design.md) | 项目内已部署模型交互辅助、批量自动标注与 5 图预览约定 |

---

## 2. 端到端系统架构

```mermaid
flowchart LR
    DS["数据集导入 (amvision-anomaly-v1 / mvtec-anomaly-v1)"] --> TR["Anomaly 训练 Worker (anomalib_core 离线权重)"]
    ANN["标注工作台 (人工 / 自动标注发布)"] --> TR
    TR --> ART["ModelVersion (checkpoint + metadata.json)"]
    ART --> EV["Anomaly 评估 Worker (AUROC / FPR@Recall / AUPRO / AUPIMO)"]
    EV -->|"一键更新操作阈值 (保留 raw_calibration)"| ART
    ART --> CV["纯净前向导出 Worker (ONNX / OpenVINO / TensorRT)"]
    CV --> RT["四后端统一运行时 (PyTorch / ORT / OV / TRT + 共享 AnomalyPostProcessor)"]
    ART --> RT
    RT --> DEP["DeploymentInstance (继承或覆写阈值快照 + 迁移包)"]
    DEP --> INF["推理工作台 (只读模型阈值 + 异常分数色标)"]
    DEP --> WF["Workflow 三端口节点 (anomaly / heatmap_image / mask_image)"]
    WF --> DWN["OpenCV 量测 / 存图 / PLC / 本地 VLM 灰区复判"]
    DEP --> AUTO["异常自动标注闭环 (单图辅助 / 批量预标 / 5 图预览)"]
    AUTO -->|"人工修正掩膜 -> 发布新版本 -> SuperSimpleNet 监督微调"| ANN
```

说明：
- 静态导出制品（ONNX / OpenVINO IR / TensorRT Engine）仅承载纯粹前向计算图，所有归一化、阈值判定、原图坐标还原、连通域提取和灰度热图编码由共享 `AnomalyPostProcessor` 在四后端统一执行。
- 评估期更新操作阈值或部署期按工位覆写阈值时，均无需重新训练或重新转换模型。

---

## 3. 三层算法栈与本地预训练资产清单

本地预训练资产统一存放在 `data/files/models/pretrained/anomaly/`，清单记录位于 `data/files/models/pretrained/anomaly/inventory.json`。下表列出全部已核对的本地相对路径、字节数与 SHA-256。

### 3.1 第一批（Phase 0–5 首发 5 模型 8 档位）

| `model_type` | `model_scale` | 骨干 / 组件 | 默认 `SpatialSize` | `preprocess` | `normalization` | 本地相对路径（基于 `data/files/models/pretrained/anomaly/`） | 字节数 | SHA-256 | 关键说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `patchcore` | `default` | `wide_resnet50_2`（`timm` RACM） | `256×256` | `resize` | `imagenet` | `assets/timm-wide-resnet50-2-racm-in1k/weights/wide_resnet50_racm-8234f177.pth` | `275,853,271` | `8234f177589d8239cc335ec7f23d69c8c7a323f9a0ba0f9df830ccb66a6f83fa` | 经典工业单类检测标杆，快速建库验证可分性 |
| `mh-patchcore` | `default` | `wide_resnet50_2.tv2_in1k`（torchvision V2） | `256×256` | `resize` | `imagenet` | `reserve/backbones/torchvision-wide-resnet50-2-v2/wide_resnet50_2-9ba9bcbe.pth` | `275,905,729` | `9ba9bcbebc349d733a72eb7608143fd754e4689ac8d8ce2916ca0bdff6443950` | 3-pass 流式建库 + 协方差白化 + 有界 `memory_bank_size=1000`，解决大样本内存膨胀 |
| `efficient-ad` | `small` | `pdn_small` teacher | `256×256` | `resize` | `zero-to-one` | `assets/efficient-ad-teacher-small/weights/pretrained_teacher_small.pth` | `10,779,695` | `a16ded54719674435576aee641152616a640dfc6dc2b83115dab6e226610ae7d` | 边缘毫秒级推理主力；内部执行 ImageNet 归一化 |
| `efficient-ad` | `medium` | `pdn_medium` teacher | `256×256` | `resize` | `zero-to-one` | `assets/efficient-ad-teacher-medium/weights/pretrained_teacher_medium.pth` | `32,110,817` | `f7356663c8e00ada12ae01fb8c8aad0a1de2f800f8eadf252a46d29bbdfdf718` | 精度更高的高速产线主力；与 `small` 共用 penalty 数据集 |
| `supersimplenet` | `default` | `wide_resnet50_2.tv_in1k`（torchvision V1） | `256×256` | `resize` | `imagenet` | `reserve/backbones/torchvision-wide-resnet50-2-v1/wide_resnet50_2-95faca4d.pth` | `138,223,492` | `95faca4d11227dddf8633dbb5ff6c8a9003c1aa5b8945c73834b8007b10950b8` | 必须使用 V1 权重（禁止混用 V2）；支持 `unsupervised` / `supervised` 双模式 |
| `dinomaly` | `small` | `vit_small_patch14_reg4_dinov2` | `392×392` | `resize` | `imagenet` | `reserve/backbones/dinov2-vits14-reg4/dinov2_vits14_reg4_pretrain.pth` | `88,291,785` | `f433177089a681826f849f194ece3bb48f4d63fb38d32fc837e3dc7a4e5641fb` | Meta 原生键名 `register_tokens`；输入宽高须为 14 倍数 |
| `dinomaly` | `base` | `vit_base_patch14_reg4_dinov2` | `392×392` | `resize` | `imagenet` | `reserve/backbones/dinov2-vitb14-reg4/dinov2_vitb14_reg4_pretrain.pth` | `346,393,545` | `73182a088cf94833c94b1666d1c99e02fe87e2007bff57b564fb6206e25dba71` | Meta 原生键名 `register_tokens`；多 SKU 统一主力 |
| `dinomaly` | `large` | `vit_large_patch14_reg4_dinov2` | `392×392` | `resize` | `imagenet` | `reserve/backbones/dinov2-vitl14-reg4/model.safetensors`（同目录 `config.json`） | `1,217,515,128`（`config.json`: `619`） | `c893d72294d4c327e631ff92f428dbc14c4f93cb5581b6c5f9d89bb5d17def27`（`config.json`: `63039941bb26f4fcf7eefba578a60a1bc3fc6d52b46420f75cc88b31da01ae42`） | `timm` 格式键名 `reg_token`；高精度复杂纹理与离线教师主力 |

`efficient-ad` 共用辅助 penalty 数据集：
- 相对路径：`reserve/auxiliary-datasets/imagenette2.tgz`
- 字节数：`1,557,161,267`
- SHA-256：`6cbfac238434d89fe99e651496f0812ebc7a10fa62bd42d6874042bf01de4efd`
- 策略：首次训练时自动解压至受管本地缓存目录并复用；在精简边缘环境缺失该包时支持显式启用 `use_penalty_dataset=False` 降级训练。

Phase 0 同步任务：更新 `data/files/models/pretrained/anomaly/inventory.json`，补录新增的 `dinov2-vits14-reg4`、`dinov2-vitl14-reg4` 与第二批 `dinov3-vit-base-patch16` 条目，并刷新 `active_asset_ids` 以与第一批 5 模型 8 档位对齐。

### 3.2 明确淘汰的旧模型（4 个）

| 模型 | 淘汰原因 |
| --- | --- |
| `padim` | 依赖逐空间位置多元高斯分布，对工件轻微偏移或形变极度敏感，过杀率高；精度与吞吐生态位已被 `patchcore`、`mh-patchcore`、`efficient-ad` 与 `supersimplenet` 全面覆盖。 |
| `stfpm` | 基础师生特征金字塔蒸馏易发生浅层异常特征泄漏；速度被 `efficient-ad` 取代，精度被 `dinomaly` 取代。 |
| `fastflow` | Normalizing Flow 依赖额外 `FrEIA`，训练对超参敏感，且流算子在 TensorRT / OpenVINO INT8 量化时精度回退明显。 |
| `reverse-distillation` | 编码-解码特征重建生态位在单类与多类精度上已被 `dinomaly` 超越，边缘轻量场景已被 `efficient-ad` 与 `supersimplenet` 覆盖。 |

### 3.3 第二批（已交付 5 模型 10 档位）资产与准入状态

| 模型 | 适用场景 | 依赖本地资产状态 |
| --- | --- | --- |
| `foundad` | 新品换线 1–8 张图少样本冷启动 | 已就绪：`reserve/backbones/dinov2-vits14/dinov2_vits14_pretrain.pth`（`88,283,115` bytes，SHA-256 `b938bf1bc15cd2ec0feacfe3a1bb553fe8ea9ca46a7e1d8d00217f29aef60cd9`）、`reserve/backbones/dinov2-vitb14/dinov2_vitb14_pretrain.pth`（`346,378,731` bytes，SHA-256 `0b8b82f85de91b424aded121c7e1dcc2b7bc6d0adeea651bf73a13307fad8c73`）、`reserve/backbones/dinov2-vitl14/dinov2_vitl14_pretrain.pth`（`1,217,586,395` bytes，SHA-256 `d5383ea8f4877b2472eb973e0fd72d557c7da5d3611bd527ceeb1d7162cbf428`）与 `reserve/model-snapshots/dinov3-vit-base-patch16/model.safetensors`（`342,579,728` bytes，SHA-256 `1f9ed8a2378d65e24bb710ba522ac9fa7be4e036d7aefb4384ce022833926332`；同目录 `config.json` `669` bytes，SHA-256 `5ca17ece8677541aa067db570946330ecca4125b713a51e89be9e7ec97395e94`） |
| `anomalyvfm` | 零样本视觉基础模型预筛（PyTorch，支持 CUDA / CPU，推荐 GPU） | 已就绪：`reserve/model-snapshots/anomalyvfm/model.safetensors`（`1,421,491,228` bytes，SHA-256 `50a219ba436ed656ad3c0405f9e81df8ad00b2e715c98be66d7e2edb62a83a37`）与 `config.json`（`157` bytes） |
| `inp-former` | 强光照波动与跨批次域漂移 | 已就绪：完整复用第一批 3 档 DINOv2-reg4 本地权重（`small` / `base` / `large`） |
| `fre` | 无独立 GPU 的纯 CPU 工控机极速训练与推理 | 已就绪：`reserve/backbones/torchvision-resnet50/resnet50-11ad3fa6.pth`（`102,540,417` bytes，SHA-256 `11ad3fa62ca79e40addfd354a8ec4b7c75143b3038b8d2a807fbc68deab379ca`）或 `reserve/backbones/timm-resnet50-a1/resnet50_a1_0-14fe96d1.pth` |
| `glass`（可选） | 金属微划痕、玻璃崩边等精细边界判别式分割 | 已就绪：骨干复用 `wide_resnet50_2`，辅助纹理包 `reserve/auxiliary-datasets/dtd-r1.0.1.tar.gz`（`625,239,812` bytes，SHA-256 `e42855a52a4950a3b59612834602aa253914755c95b0cff9ead6d07395f8e205`，含 `5,640` 张纹理图）已核对 |

### 3.4 第三批（特种模态与双轨复判）

- **`cfm`（3D / RGB-D 跨模态异常检测）**：复用已有 `reserve/initializers/point-mae/Point-MAE_pretrain.pth`（`348,288,755` bytes）及平台 `amvision-rgbd-v1` / `amvision-point-cloud-v1` 契约，面向高反光金属、黑件及三维几何形变工位。
- **Workflow 双轨复判**：主检测流并行“监督检测/分割模型（已知高频缺陷）+ 异常检测模型（未知缺陷兜底）”，通过异常节点输出的 `gray_zone` 标志仅将阈值附近的边界样本路由至本地多模态大模型节点（如 Qwen-VL）进行装配与字符逻辑复判。

---

## 4. `anomalib_core` 源码移植、裁剪、离线补丁与法务依赖

### 4.1 目录保留与剔除对照表

源码移植源为参考目录 `projectsrc/anomalib/src/anomalib/`，目标目录为 `backend/service/application/models/anomalib_core/`。移植完成后，项目运行代码不得以任何方式直接引用 `projectsrc/`。

| 分类 | 源子目录 / 模块 | 处置策略 |
| --- | --- | --- |
| 保留 | `data/dataclasses/`、`data/utils/tiler.py` | 保留核心张量数据结构及 `Tiler`（为 Phase 5 外部滑窗预留） |
| 保留 | `metrics/`（`aupro`、`pimo`、`threshold`、`auroc`、`f1_score`、`min_max`） | 保留工业核心指标与 F1 自适应阈值组件，移除外部 logger 依赖 |
| 保留 | `models/components/`（`base`、`feature_extractors`、`filters`、`layers`、`sampling`、`stats`） | 保留共用骨干提取器、高斯滤波、Coreset 采样与模型基类 |
| 保留 | `models/image/{patchcore,mh_patchcore,efficient_ad,supersimplenet,dinomaly,inp_former,fre,foundad,anomalyvfm,glass}` | 涵盖第一批 5 个与第二批 5 个选型模型（共 10 个图像异常模型，按需惰性导入） |
| 保留 | `post_processing/`、`pre_processing/`、`utils/`（精简版） | 保留数学/张量基础工具，剔除网络下载器与 CLI 辅助 |
| 剔除 | `cli/`、`loggers/`、`visualization/`、`pipelines/`、`deploy/`、`engine/`、`callbacks/`、`models/video/`、其余未选型 `models/image/*` | 彻底移除，消除 `matplotlib`、`wandb`、`mlflow`、`comet`、`gradio`、`jsonargparse`、`FrEIA`、`open-clip-torch`、`ollama` 等依赖 |

### 4.2 包重写与惰性导入规范

1. 全量将内部导入 `from anomalib` / `import anomalib` 重写为 `backend.service.application.models.anomalib_core`。
2. 将 `lightning.pytorch` 重写为 `pytorch_lightning`，复用项目已安装的 `pytorch-lightning>=2.6.5,<3`。
3. `anomalib_core/models/__init__.py` 与 `anomalib_core/models/image/__init__.py` 必须改为按需惰性导入（`__getattr__` 或显式子模块导入），禁止在导入包顶层时加载 `timm`、构建模型或触发网络访问。

### 4.3 必须落地的 6 项离线加载与数值稳定性补丁

1. **统一离线权重加载器（`[NEW] backend/service/application/models/anomalib_core/offline_weights.py`）**：
   - 同时支持 `.pth` / `.pt` / `.bin`（优先安全模式 `weights_only=True`，必要时兼容历史 state_dict 包装）与 `.safetensors`（通过 `safetensors.torch.load_file` 加载）。
   - 自动剥离外层 `state_dict` / `model` 字典包装。
   - 自动适配 Meta 原生 DINOv2 与 `timm` 权重键名差异：双向映射 `register_tokens` ↔ `reg_token`，忽略无关的 `mask_token`、`fc.*`、`head.*` 分类头权重。
   - 当目标输入分辨率导致 `pos_embed` token 网格尺寸与预训练权重不同时，执行确定性二维双三次插值重采样。
   - 对核心骨干缺失键严格抛出 `ValueError`，严禁任何静默忽略或隐式回退联网下载。
2. **`TimmFeatureExtractor` 离线改造**：
   - 始终调用 `timm.create_model(..., pretrained=False)`。
   - 当 `pre_trained=True` 时，强制要求传入有效的本地 `pretrained_weights_path` 并经 `offline_weights.py` 加载；缺失路径直接报错。
3. **`PatchcoreModel` 设备对齐修复**：
   - 修复 `compute_anomaly_score()` 中的索引张量构造为 `torch.arange(batch_size, device=patch_scores.device)`，消除多卡或 CUDA 非默认设备上的张量设备不匹配错误。
4. **`MHPatchcoreModel` 导出与流式适配**：
   - 保持 3-pass 流式建库（`max_epochs=3`：Pass 1 PCA 投影 → Pass 2 协方差矩阵统计 → Pass 3 MergeReduce 有界记忆库，默认 `memory_bank_size=1000`），默认骨干锁定 `wide_resnet50_2.tv2_in1k`。
   - 移除 `_compute_anomaly_score()` 中强制提升至 `torch.float64` 的语句（统一使用 `float32`），避免 TensorRT 编译阶段因双精度算子失败；保留内置 ONNX 友好的 `_adaptive_avg_pool1d`。
5. **`EfficientAd` 离线化与数值稳定补丁**：
   - 强校验 `train_batch_size == 1`、`min(height, width) >= 256`（AutoEncoder 含 5 次步长 2 下采样与 `enconv6` 8×8 卷积；推荐 64 的倍数），且外部输入契约使用 `normalization="zero-to-one"`（模型内部执行 ImageNet 归一化）。
   - 彻底移除上游 `download_and_extract` 外网下载，改为接收显式 `teacher_weights_path` 与受管本地 `imagenette2.tgz` 自动解压缓存目录。
   - 修补 `compute_losses()` 支持 `batch_imagenet=None`（当显式配置 `use_penalty_dataset=False` 或本地无 `imagenette2.tgz` 时安全关闭 penalty 项）。
   - 在 `compute_maps()` 中对分位数差 `(qb - qa)` 增加 `.clamp_min(1e-12)`，防止全同正常样本导致除零产生 `NaN` / `Inf`。
   - 当验证集不含正常样本（0 张 `normal`）时，`map_norm_quantiles()` 自动回退使用训练集正常样本计算归一化分位数并记录日志。
6. **`Supersimplenet` 与 `Dinomaly` 关键约束**：
   - `Supersimplenet` 默认骨干严格锁定 torchvision V1 `wide_resnet50_2.tv_in1k`（`wide_resnet50_2-95faca4d.pth`，严禁误用 V2 权重）；显式暴露 `supervised: bool` 参数（`False` 使用特征空间 Perlin 噪声合成异常，不依赖 DTD 外部纹理集；`True` 消费训练集异常像素掩膜）。
   - `Dinomaly` 将 `torch.sort(anomaly_map_flat, ...)` 替换为 `torch.topk(..., sorted=False)` 以提升 ONNX / OpenVINO / TensorRT 导出兼容性；默认输入尺寸 `392×392`（强制校验宽高均为 `patch_size=14` 的整数倍）；显式暴露 Dinomaly2 `use_context_recentering` 参数。

### 4.4 最小依赖增量与法务归档

- **Python 依赖增量**：仅在 `requirements.txt` 与 `requirements_cpu.txt` 中新增 `timm`、`scikit-learn`、`safetensors`（锁定兼容当前 PyTorch 与 Python 3.12 的版本区间）。
- **第三方许可与声明归档**：
  - `[NEW] backend/service/application/models/anomalib_core/LICENSE`（上游 Apache License 2.0 原文）
  - `[NEW] backend/service/application/models/anomalib_core/third-party-programs.txt`（上游随附声明）
  - `[NEW] docs/legal/anomalib-core-notices.md`（参照 `docs/legal/rfdetr-core-notices.md` 记录上游仓库地址、v2.9.x 版本、裁剪范围与本地补丁清单）
  - `[MODIFY] docs/legal/README.md`（在“随项目保留的第三方材料”表格中登记 `Anomalib Core 及相关上游代码`）
  - `[MODIFY] backend/maintenance/release_assembly.py`（在 `SOURCE_LICENSE_NOTICES` 中登记 `("anomalib", ...)`，确保 `assemble-release` 打包时自动归档至 `licenses/anomalib/`）

---

## 5. 数据集双格式契约与 `train` 划分智能适配

### 5.1 数据集格式注册表扩展

在 `backend/contracts/datasets/dataset_formats.py` 中：
- 保留既有 `amvision-anomaly-v1`（`family="amvision-media"`、`task_type="anomaly"`）。
- 新增 `MVTEC_ANOMALY_DATASET_FORMAT: Final[DatasetExportFormatId] = "mvtec-anomaly-v1"`：
  - `family="mvtec"`（同步扩充 `DatasetFormatFamily` 与 `DatasetExportFormatId`）
  - `task_type="anomaly"`
  - `annotation_kind="anomaly-directory-and-mask"`
  - `coordinate_convention="zero-based-pixel-mask"`
  - `class_index_base=None`
  - `split_convention="single-or-multi-sku-mvtec-tree"`
  - `import_enabled=True`、`export_enabled=True`

### 5.2 `mvtec-anomaly-v1` 导入与导出规范（单品类 + 多 SKU）

支持的两种目录结构（ZIP 顶层存在单一包装目录时自动剥离）：

```text
# 形态 A：单品类（Single-SKU）
<root>/
├── train/
│   └── good/*.png|jpg|bmp|tif
├── val/                       # 可选
│   ├── good/*
│   └── <defect_name>/*
├── test/
│   ├── good/*
│   └── <defect_name>/*
└── ground_truth/              # 可选（若提供则须与异常图严格匹配）
    └── <defect_name>/*_mask.png 或 *.png

# 形态 B：多 SKU（Multi-SKU）
<root>/
├── <sku_a>/
│   ├── train/good/*
│   ├── val/...                # 可选
│   ├── test/{good,<defect>}/*
│   └── ground_truth/<defect>/*
└── <sku_b>/
    └── ...
```

解析与映射规则：
1. **字段无损映射**：每条样本严格映射为 `backend/contracts/datasets/sample_media.py` 中的 `Anomaly(id, split, image, label, category, defect, mask)`，不新增私有字段：
   - `label`：`good` 目录固定映射为 `"normal"`，其余子目录映射为 `"anomaly"`。
   - `category`：多 SKU 形态写入 `<sku>` 目录名；单品类形态写入顶层目录名（无有效顶层名时回退 `"default"`）。
   - `defect`：正常样本为 `None`；异常样本写入 `<defect_name>`。
   - `mask`：在 `ground_truth/<defect_name>/` 下优先匹配 `<stem>_mask.png`，其次匹配 `<stem>.png`；导入时写入 `.asset-mask`（8-bit `L` 二值 PNG）与 `.asset-mask-preview`（RGBA 橙色叠加预览 PNG）。
2. **严格校验**：
   - 掩膜必须为单通道或可无损转为单通道二值图，尺寸必须与对应原图 `(width, height)` 完全一致；不一致直接拒绝导入并报告具体文件路径。
   - 遵守当前单图像素上限 `16,777,216`（对齐 `backend/service/application/annotation_anomaly.py` 的 `require_anomaly_size()`；Phase 5 滑窗切片阶段再独立评估放开高分辨率限制边界）。
3. **无 `val/` 划分处理**：
   - 导入阶段严格保留原始 `train` / `test` 归属，不静默篡改样本 split。
   - 训练阶段若目标数据集版本中 `val` 样本数为 0，训练配置显式选择“使用 `test` 作为验证集（存在 `test` 时）”或“按固定随机种子从 `train` 正常样本切分比例作为纯正常验证集”，并将实际验证来源写入训练报告与 `metadata.json`。

### 5.3 标注发布与训练前 `train` 划分智能适配

- **标注发布保持通用**：`backend/workers/datasets/annotation_publication.py` 与 `backend/service/application/annotation_anomaly.py` 维持通用数据集版本发布语义，不在发布时硬锁 `train` 集必须全为正常图。
- **无监督单类训练 preflight**（`patchcore`、`mh-patchcore`、`efficient-ad`、`dinomaly`、`supersimplenet(training_mode="unsupervised")`）：
  - 若 `train` 划分中存在 `label == "anomaly"` 样本，preflight 自动过滤仅保留 `label == "normal"` 样本送入训练，并在任务事件与训练摘要中记录 `filtered_train_anomaly_count` 及明确告警。
  - 若过滤后 `train` 正常样本数为 0，立即校验失败并返回可操作错误信息。
- **`supersimplenet` 监督模式 preflight**（`training_mode="supervised"`）：
  - 强制要求 `train` 划分同时包含至少 1 张 `normal` 样本与 1 张 `anomaly` 样本。
  - 强制校验 `train` 划分中所有 `anomaly` 样本均具备有效非空像素掩膜（`.asset-mask`）；若缺失掩膜，拒绝启动并返回明确提示，引导用户在标注页补全缺陷区域掩膜或切换回 `unsupervised` 模式。

---

## 6. 纯净前向导出图、`metadata.json` Schema、双层阈值冻结与四后端统一后处理

### 6.1 纯净前向导出契约 (`AnomalyExportWrapper`)

所有导出后端（ONNX、OpenVINO IR、TensorRT Engine）统一包裹 `AnomalyExportWrapper(nn.Module)`：
- **输入张量**：`input`，形状 `float32[B, 3, H, W]`，通道顺序 `RGB`，已完成与 `ModelInputSpec` 一致的缩放与归一化。
- **输出张量**：
  - `pred_score`：`float32[B]`，原始未归一化整图异常分数。
  - `anomaly_map`：`float32[B, 1, H, W]`，原始未归一化像素级异常响应图，空间尺寸与输入 `(H, W)` 对齐。
- **逐模型导出约束**：
  - `patchcore` / `mh-patchcore`：记忆库与协方差投影矩阵固化为模型常驻 buffer，前向不含动态拟合分支；`mh-patchcore` 保持全程 FP32 算子兼容 TensorRT。
  - `efficient-ad`：teacher / student / autoencoder 及内部归一化参数固化在导出图中；外部输入保持 `[0, 1]`。
  - `supersimplenet`：导出时仅保留推理路径（去除训练期异常特征合成噪声分支）。
  - `dinomaly`：使用 `torch.topk(..., sorted=False)` 替代 `torch.sort`，固定输入宽高为 14 倍数。
  - ONNX opset 默认 `17`，支持动态 batch 或静态 batch。OpenVINO IR 与 TensorRT 按[精度验收清单](../api/anomaly.md#转换与部署)开放 FP32、FP16。INT8 仅用于离线对照。

### 6.2 `metadata.json` (`amvar.anomaly-artifact.v1`) 完整 Schema

`metadata.json` 作为模型版本核心文件之一（文件类型 `anomaly-metadata`），随训练产出落盘，随转换产物共享，并随部署迁移包打包校验：

```json
{
  "schema_version": "amvar.anomaly-artifact.v1",
  "model_type": "efficient-ad",
  "model_scale": "small",
  "training_mode": "unsupervised",
  "input_spec": {
    "contract_version": 2,
    "spatial_size": { "width": 256, "height": 256 },
    "tensor_layout": "NCHW",
    "tensor_shape": [1, 3, 256, 256],
    "dtype": "float32",
    "color_space": "RGB",
    "preprocess": "resize",
    "normalization": "zero-to-one",
    "interpolation": "bilinear",
    "padding_value": null,
    "center": false,
    "scaleup": true,
    "auto": false,
    "stride": null,
    "postprocess_contract": "anomalib-anomaly-v1",
    "preprocess_contract_version": 1,
    "postprocess_contract_version": 1
  },
  "center_crop": null,
  "raw_calibration": {
    "image_min": 0.0412,
    "image_max": 1.8425,
    "pixel_min": 0.0103,
    "pixel_max": 2.3108,
    "raw_image_threshold": 0.6284,
    "raw_pixel_threshold": 0.7150,
    "threshold_source": "f1_adaptive",
    "normal_quantile": null,
    "validation_split_used": "val"
  },
  "active_thresholds": {
    "image_threshold": 0.5,
    "pixel_threshold": 0.5,
    "updated_from": "training_default",
    "updated_at": "2026-12-17T00:00:00Z"
  },
  "postprocess_defaults": {
    "min_region_area_pixels": 16,
    "max_regions": 64
  },
  "tiling": null
}
```

字段约束说明：
- `input_spec` 必须可被 `backend/service/domain/models/model_input_spec.py` 中的 `ModelInputSpec.from_payload()` 无损反序列化。默认 `preprocess="resize"` 时 `center` 必须为 `false`、`padding_value` 与 `stride` 必须为 `null`、`auto` 必须为 `false`。
- 仅当训练显式启用 `center_crop_size` 时，`input_spec.preprocess` 设为 `"resize-center-crop"`、`center` 设为 `true`，且 `center_crop` 记录 `{"resize_size": {"width": ..., "height": ...}, "crop_size": {"width": ..., "height": ...}}`。
- `raw_calibration` 训练写入后**永久不可变**；评估页更新操作阈值仅修改 `active_thresholds`。
- `tiling` 在 Phase 0–4 固定为 `null`，Phase 5 启用切片时写入 `{"tile_size": {"width": ..., "height": ...}, "stride": {"width": ..., "height": ...}, "blend_mode": "feather", "image_score_aggregation": "max"}`。

### 6.3 确定性归一化、纯正常回退、坐标还原与缺陷区域提取

四后端共享唯一 `AnomalyPostProcessor`，计算公式完全一致：

1. **固定锚点归一化**（调整操作阈值时不改变 `[0.0, 1.0]` 分数标尺）：
   - 整图异常分数：
     $$\text{score\_norm} = \mathrm{clip}\left(\frac{\text{raw\_score} - \text{raw\_image\_threshold}}{\max(\text{image\_max} - \text{image\_min}, 10^{-12})} + 0.5,\ 0.0,\ 1.0\right)$$
   - 像素异常图：
     $$\text{pixel\_norm} = \mathrm{clip}\left(\frac{\text{raw\_map} - \text{raw\_pixel\_threshold}}{\max(\text{pixel\_max} - \text{pixel\_min}, 10^{-12})} + 0.5,\ 0.0,\ 1.0\right)$$
   - 业务判定：
     - `is_anomalous = (score_norm >= effective_image_threshold)`
     - `binary_mask = (pixel_norm >= effective_pixel_threshold)`
     - 当 `effective_*_threshold == 0.5` 时，判定点精确等价于原始标定阈值 `raw_*_threshold`。
2. **纯正常验证集回退规则**（当验证集不含异常图，无法计算 `F1AdaptiveThreshold` 时）：
   - `raw_image_threshold = quantile(val_normal_image_scores, q=0.99)`
   - `image_max = max(val_normal_image_scores.max(), raw_image_threshold + max(3 * std(val_normal_image_scores), 1e-6))`
   - 像素级采用相同 `q=0.99` 分位数与 `3 * std` 上界保护。
   - `raw_calibration.threshold_source = "normal_quantile_fallback"`，`normal_quantile = 0.99`，并在前端评估页提示当前阈值来自纯正常分位数回退，建议补充异常验证集复核。
3. **原图坐标还原**：
   - `preprocess == "resize"`：将 `pixel_norm` 双线性插值回原图 `(H_orig, W_orig)`，热图与原图 1:1 像素对齐。
   - `preprocess == "resize-center-crop"`：先在 `resize_size` 画布中央贴回 `crop_size` 区域（周边补 `0.0`），再双线性插值回原图 `(H_orig, W_orig)`。
4. **连通域缺陷区域提取 (`defect_regions[]`)**：
   - 对原图尺寸 `binary_mask` 执行 `cv2.connectedComponentsWithStats` 与 `cv2.findContours`，过滤 `area_pixels < min_region_area_pixels`，按 `max_score` 降序截断至 `max_regions`。
   - 每条区域输出：`region_id`、`bbox_xyxy`（`[x1, y1, x2, y2]` 原图像素）、`area_pixels`、`max_score`、`mean_score`、`polygon`（简化闭合多边形顶点列表）。
5. **热图与掩膜编码**：
   - 灰度热图 PNG：单通道 `uint8(round(pixel_norm * 255))`，保证文件体积小、无预设伪彩信息损失，前端按统一色带实时着色，Workflow `heatmap_image` 端口可直接流转。
   - 二值掩膜 PNG：单通道 `uint8`（`0` / `255`），可直接作为标注掩膜与 Workflow `mask_image` 端口输入。

### 6.4 双层阈值冻结流转

```mermaid
flowchart LR
    T["训练完成: 写入不可变 raw_calibration + active_thresholds (0.5)"] --> E["评估页: 依据 FPR@Recall 一键更新 ModelVersion.active_thresholds"]
    E --> D["部署创建向导: 默认继承版本阈值或显式覆写 -> 锁定至 DeploymentInstance 快照"]
    T --> D
    D --> P["部署迁移包: 打包 metadata.json + 阈值覆写快照并校验 SHA-256"]
    D --> I["推理工作台: 模型阈值严格只读展示"]
```

---

## 7. 后端服务、API、Worker、Runtime、部署迁移、自动标注与 Workflow 集成契约

### 7.1 领域模型与注册表扩展

| 模块路径 | 变更内容 |
| --- | --- |
| `backend/service/domain/models/model_task_types.py` | 新增 `ANOMALY_TASK_TYPE: Final[ModelTaskType] = "anomaly"`，加入 `ModelTaskType` 与 `SUPPORTED_MODEL_TASK_TYPES` |
| `backend/service/domain/models/anomaly_model_spec.py` (`[NEW]`) | 定义第一批 5 个 `model_type`（`patchcore`、`mh-patchcore`、`efficient-ad`、`supersimplenet`、`dinomaly`）、各自支持的 `scales`、默认 `SpatialSize`、默认 `normalization`、支持构建格式（`onnx`、`openvino-ir`、`tensorrt-engine`）及支持数据集格式（`amvision-anomaly-v1`、`mvtec-anomaly-v1`） |
| `backend/service/domain/models/platform_model_support.py` | 将 `ANOMALY_TASK_TYPE` 与 5 个异常 `model_type` 纳入 `SUPPORTED_PLATFORM_TASK_TYPES` 与 `SUPPORTED_PLATFORM_MODEL_TYPES` |
| `backend/service/domain/models/model_input_spec.py` | 扩展 `build_platform_model_input_spec()` 支持 5 个异常 `model_type`，`postprocess_contract="anomalib-anomaly-v1"`，严格满足 `preprocess="resize"` 下 `center=False, padding_value=None, stride=None, auto=False` |
| `backend/service/domain/files/anomaly_model_file_types.py` (`[NEW]`) | 定义文件类型：`anomaly-checkpoint`、`anomaly-metadata`、`anomaly-onnx`、`anomaly-openvino-ir`、`anomaly-tensorrt-engine`、`anomaly-training-metrics`、`anomaly-eval-report` |
| `backend/service/application/models/catalog/anomaly_pretrained_catalog.py` (`[NEW]`) | 实现 `AnomalyPretrainedModelCatalogSeeder`，扫描 `data/files/models/pretrained/anomaly/`，在启动阶段登记第一批 8 个可用预训练模型引用 |

### 7.2 REST API 清单（`/api/v1`）

| 能力域 | 拟定接口路径与方法 | 说明 |
| --- | --- | --- |
| 训练任务 | `POST /api/v1/anomaly/training-tasks`、`GET /api/v1/anomaly/training-tasks`、`GET /api/v1/anomaly/training-tasks/{task_id}` | 提交与查询异常训练任务；请求体包含 `model_type`、`model_scale`、`dataset_version_id`、`input_size`、`training_mode`（`supersimplenet`）、`use_context_recentering`（`dinomaly`）、可选 `center_crop_size` 等 |
| 评估报告与阈值定稿 | `POST /api/v1/anomaly/evaluation-tasks`、`GET /api/v1/models/{model_id}/versions/{version_id}/evaluation-reports`、`PATCH /api/v1/models/{model_id}/versions/{version_id}/anomaly-thresholds` | 执行评估与查询工业评估报告；`PATCH` 仅更新 `ModelVersion` 的 `active_thresholds` 并写入审计来源与时间，绝不覆盖 `raw_calibration` |
| 模型转换 | `POST /api/v1/anomaly/conversion-tasks`、`GET /api/v1/anomaly/conversion-tasks/{task_id}` | 导出纯净前向 `onnx` / `openvino-ir` / `tensorrt-engine`（共享伴随 `anomaly-metadata`） |
| 部署管理 | 复用既有部署路由并支持 `anomaly` 任务与可选 `anomaly_thresholds_override` | 创建部署时继承 `ModelVersion.active_thresholds` 或显式覆写，锁定进 `runtime_target_snapshot` |
| 推理服务 | `POST /api/v1/anomaly/deployments/{deployment_instance_id}/predict`（同步）、`POST /api/v1/anomaly/inference-tasks`（异步）、热图/掩膜媒体读取路由 | 同步与异步推理均使用锁定阈值，不接受请求体临时覆盖判定阈值 |

### 7.3 Worker、Runtime 与 Inference Daemon

- `backend/workers/consumer_registry.py`：注册异常任务队列与消费者（`anomaly_training`、`anomaly_evaluation`、`anomaly_conversion`、`anomaly_inference`）。
- `backend/service/application/runtime/anomaly/` (`[NEW]`)：
  - `postprocessor.py`：四后端唯一共享的 `AnomalyPostProcessor`。
  - `runtime.py`：`DefaultAnomalyModelRuntime`，加载 `metadata.json` 与对应后端 Predictor（`PyTorchAnomalyPredictor`、`OnnxAnomalyPredictor`、`OpenVinoAnomalyPredictor`、`TensorRtAnomalyPredictor`）。
- 接入 `backend/service/application/runtime/deployment/runtime_factory.py`、`backend/service/application/runtime/tasks/task_prediction_runtime.py` 与 `backend/inference_daemon/runtime.py`。

### 7.4 部署迁移包扩展

现有 `backend/service/application/deployments/package_manifest.py` 仅打包 `runtime_file`、`checkpoint_file`、`labels_file`、OpenVINO `.bin` 与 ONNX external data。Phase 2 必须扩展：
- 在 `ModelDeploymentPackage` 与 `compile_deployment_package()` 中新增 `metadata_file` 槽位（`file_type="anomaly-metadata"`），计算并记录 SHA-256。
- 在 `package_import.py` 导入还原时强制校验 `metadata.json` 完整性与 schema 版本，并完整恢复 `runtime_target_snapshot` 中的 `anomaly_thresholds_override`，保证跨机器导入后判定结果一致。

### 7.5 异常自动标注数据闭环

- 修改 `backend/service/application/auto_annotation_deployments.py`：将 `"anomaly"` 加入 `DEPLOYMENT_TASK_TYPES`（当前为 `{"classification", "detection", "segmentation", "obb", "pose"}`）。
- 实现异常推理结果到标注草稿 `Draft(is_anomalous=..., objects=[...])` 的转换：
  - `is_anomalous` 直接取模型判定结果。
  - `defect_regions[]` 转换为可编辑多边形或 RLE 区域对象写入画布。
- 同时复用既有的单图交互辅助（编辑器内一键预测）、批量自动标注与“先抽 5 张预览效果（不落库）”机制，闭环支持“无监督初筛部署 → 自动预标注 → 人工修正掩膜 → 发布版本 → `SuperSimpleNet` 监督微调”。

### 7.6 Workflow 核心节点与三端口契约

- 新增公开 payload 契约：`anomaly-result.v1`，包含字段：`verdict`（`"normal" | "anomaly"`）、`is_anomalous`（`bool`）、`anomaly_score`（`float`，`[0.0, 1.0]`）、`decision_threshold`（`float`）、`pixel_threshold`（`float`）、`defect_regions`（列表）、`gray_zone`（`bool`，当 `abs(anomaly_score - decision_threshold) <= gray_zone_margin` 时为 `true`）。
- 参照 `backend/nodes/core_nodes/model/deployment/deployment_classification.py` 新增两个核心节点：
  - `core.model.anomaly`（单图）
  - `core.model.anomaly_batch`（批量）
- 输出端口固定为 3 个：
  1. `anomaly`（`anomaly-result.v1`）：供通用规则判定、PLC / MES 协议输出及灰区条件分支节点使用。
  2. `heatmap_image`（`image-ref.v1`）：供图像预览与归档存图节点使用。
  3. `mask_image`（`image-ref.v1`）：供 `opencv.nodes` 连通域面积、长度、外接矩形与标定物理量测节点直接连线。
- 参数支持可选 `gray_zone_margin`（默认 `0.0`，大于 `0` 时激活灰区标记，便于路由至本地 VLM 复判节点）。

---

## 8. 工业评估指标与前端工作台 UI 规范

### 8.1 工业评估报告 Schema 与操作能力

评估报告落盘为 `anomaly-eval-report` JSON 并在模型版本评估页展示：
- **整图指标**：`auroc`、`f1`、`precision`、`recall`、`aupr`、`confusion_matrix`（TP / FP / TN / FN）、正常与异常样本分数分布直方图。
- **产线零漏检工作点表**：计算并展示 `FPR@Recall=95%`、`FPR@Recall=99%`、`FPR@Recall=100%` 对应的归一化阈值、过杀率与实际误报/漏检样本数；每行提供一键“设为版本默认阈值”按钮（调用 `PATCH .../anomaly-thresholds` 更新 `active_thresholds`，同时保留原始 `raw_calibration` 供审计对照）。
- **像素级定位指标**（验证集存在掩膜时计算）：`pixel_auroc`、`pixel_f1`、`aupro`（`@0.05` / `@0.10` / `@0.30`）、`aupimo`。
- **多维度拆解与样本诊断**：按 `category`（SKU）与 `defect`（缺陷子类）拆分指标表，并展示典型误报（FP）与漏检（FN）样本的热图缩略图。

### 8.2 异常推理工作台硬性 UI 红线

严格遵循[推理结果-异常热图-暗色设计规范](../design/frontend/prompts/推理完整设计请求/推理结果-异常热图-暗色.txt)：
- **只读模型阈值**：左侧参数区展示短标签 `模型阈值`（如 `0.60`），严格只读，不允许在推理页临时改动已发布模型阈值。
- **图像保真与叠加**：主图保持原始宽高比，禁止拉伸变形，暗色主题不对原图施加暗色滤镜；热图在低响应区保持轻透，仅高亮异常缺陷区域，不糊盖原图表面纹理。
- **主图工具栏**：包含图层下拉（`热图` / `掩膜` / `轮廓` / `原图`）、透明度滑块（默认 `40%`）、适配窗口 / `1:1`、详情面板开关与独立大图工作区入口。详情面板默认关闭，以右侧非模态覆盖层打开，底层布局不重排、不预留固定第三栏、不对图像与导航加遮罩。
- **右侧独立色标**：图像内部右侧展示 `0.0 → 1.0` 小色标，文字明确标为 `异常分数`，禁止标为“概率”或“置信度”。
- **业务判定与服务状态分离**：图下紧凑摘要显示业务判定（`判定 异常` 橙色 / `判定 正常`）、`异常分数`、`阈值`；服务状态单独以绿色显示 `推理成功`，同步调用不显示伪队列或自动重试状态。
- **禁止编造信息**：无依据时不显示假缺陷类别名、不显示 GT、不显示未经标定的物理面积。
- **亮暗双主题一致**：亮色与暗色（背景 `#101010`、表面 `#171918`、控件 `#242825`、正文 `#F2F2F2`、品牌 `#00D992`）保持全部数据、布局与控件可用状态一致。

### 8.3 其余前端页面适配要点

- **数据集导入页**：在 `anomaly` 任务下同时支持选择 `amvision-anomaly-v1` 与 `mvtec-anomaly-v1`（附单品类 / 多 SKU 目录结构说明）。
- **训练任务页**：支持第一批 5 模型与 8 档位选择；选 `supersimplenet` 时展示 `unsupervised` / `supervised` 模式切换及掩膜前置条件提示；选 `dinomaly` 时展示 `use_context_recentering` 选项并校验输入宽高为 14 倍数；高级折叠区提供可选 `center_crop_size`。
- **转换与部署向导**：支持四后端导出与部署；部署创建向导默认展示继承自 `ModelVersion` 的操作阈值，并允许勾选“按当前部署覆写阈值”写入部署快照。
- **标注工作台**：在 `anomaly` 标注作业的交互辅助与自动标注页中自动列出本项目活跃异常模型部署，复用单图写入、批量自动标注与 5 图预览界面。

---

## 9. Phase 0 → Phase 5 逐阶段详细实施步骤与验收门禁

所有后端命令均先执行 `conda activate amvision` 后在仓库根目录运行；每个阶段完成后须清理仓库根目录 `.tmp/` 中的临时产物。

### Phase 0：源码隔离移植、依赖法务、领域契约与双格式数据集导入

- [x] **0.1 最小依赖与法务归档**（2026-12-17 已验收）
  - `[MODIFY] requirements.txt`、`requirements_cpu.txt`：新增 `timm`、`scikit-learn`、`safetensors`。
  - `[NEW] backend/service/application/models/anomalib_core/LICENSE`、`third-party-programs.txt`、`docs/legal/anomalib-core-notices.md`。
  - `[MODIFY] docs/legal/README.md`、`backend/maintenance/release_assembly.py`（登记 `SOURCE_LICENSE_NOTICES`）。
  - `[MODIFY] data/files/models/pretrained/anomaly/inventory.json`：补录 `dinov2-vits14-reg4`、`dinov2-vitl14-reg4`、`dinov3-vit-base-patch16` 并刷新 `active_asset_ids`。
- [x] **0.2 `anomalib_core` 裁剪移植与 6 项离线补丁**（2026-12-17 已验收；`EfficientAd` 最小输入尺寸依 `AutoEncoder.enconv6` 约束锁定为 `256`）
  - `[NEW] backend/service/application/models/anomalib_core/`：按第 4.1–4.3 节完成目录裁剪、包重写、`pytorch_lightning` 适配、惰性导入及 `offline_weights.py` 与 5 模型补丁。
  - `[NEW] tests/test_anomalib_core_offline_weights.py`：在断网/禁止 socket 条件下校验全部第一批 8 档位权重加载成功（覆盖 `.pth` Meta 键与 `.safetensors` timm 键），且缺失路径严格抛出 `ValueError`。
- [x] **0.3 双格式数据集（单品类 + 多 SKU `mvtec-anomaly-v1`）**（2026-12-17 已验收）
  - `[MODIFY] backend/contracts/datasets/dataset_formats.py`、`backend/service/domain/datasets/dataset_import.py`、`backend/service/application/datasets/imports/service.py`、`backend/service/application/datasets/formats/export_support.py`。
  - `[NEW] backend/service/application/datasets/imports/formats/mvtec_anomaly.py`：实现单品类与多 SKU ZIP 导入导出、掩膜配对与尺寸校验、映射至 `sample_media.Anomaly`。
  - `[NEW] tests/test_mvtec_anomaly_dataset_format.py`：覆盖单品类导入、多 SKU 导入、掩膜尺寸错配拒绝、导回 ZIP 往返一致。
- [x] **0.4 模型领域规格与预训练目录登记**（2026-12-17 已验收）
  - `[MODIFY] backend/service/domain/models/model_task_types.py`、`platform_model_support.py`、`model_input_spec.py`、`backend/service/api/bootstrap.py`。
  - `[NEW] backend/service/domain/models/anomaly_model_spec.py`、`backend/service/domain/files/anomaly_model_file_types.py`、`backend/service/application/models/catalog/anomaly_pretrained_catalog.py`。
- **Phase 0 验收门禁**：
  ```powershell
  conda activate amvision
  python -m ruff check backend tests
  python -m pytest tests/test_anomalib_core_offline_weights.py tests/test_mvtec_anomaly_dataset_format.py tests/test_model_profiles.py tests/test_local_auth_api.py
  ```
  控制面测试全绿，确认无任何外网请求、无未声明依赖且既有 5 类视觉任务零回归。

### Phase 1：后端训练、离线标定、工业评估与核心 API / Worker 闭环

- [x] **1.1 异常训练执行器与智能 `train` preflight**（2026-12-17 已验收）
  - `[NEW] backend/service/application/models/anomaly/{artifact_metadata.py,postprocessor.py,dataset_loader.py,trainer.py,training_task_service.py}`（preflight 校验、5 模型离线训练适配器、`imagenette2.tgz` 本地缓存与降级、`metadata.json` 写出器、纯正常 `q=0.99` 回退标定、零 PyTorch 惰性启动与 `anomaly-metadata` 原子文件登记）。
  - `[NEW] backend/workers/training/anomaly_training_queue_worker.py`、`[MODIFY] backend/workers/consumer_registry.py`、`backend/workers/settings.py`、`runtimes/manifests/worker-profiles/training.json`。
- [x] **1.2 工业评估器与阈值定稿接口**（2026-12-17 已验收）
  - `[NEW] backend/service/application/models/anomaly/{evaluator.py,evaluation_task_service.py}`（Image/Pixel、`FPR@Recall=95%/99%/100%`、`AUPRO@0.05/@0.10/@0.30`、`AUPIMO`、按 SKU 与缺陷子类拆解、FP/FN 热图快照）及 `backend/workers/evaluation/anomaly_evaluation_queue_worker.py`。
  - `[NEW] backend/service/api/rest/v1/routes/anomaly_training_tasks/`、`anomaly_evaluation_tasks/`（`POST /models/anomaly/evaluation-tasks/from-model` 零冲突复用既有 `dense_routes.py` & `reports.py`）；扩展模型目录路由支持 `PATCH /models/catalog/{model_id}/versions/{model_version_id}/anomaly-thresholds`（不可变 `raw_calibration`）。
  - `[MODIFY] backend/service/api/rest/v1/router.py`、`training_preflight.py`、`training_parameter_{schemas,capabilities,catalog}.py`、`submission_checks.py`。
- [x] **1.3 Phase 1 自动化测试**（2026-12-17 已验收，52/52 通过）
  - `[NEW] tests/test_anomaly_training_and_calibration.py`：覆盖全部 5 个模型离线训练烟测（含 `efficient-ad` 无 penalty 降级、`supersimplenet` 无监督与监督双模式、无监督自动过滤 `train` 异常图、监督缺掩膜拒绝、纯正常验证集 `q=0.99` 回退与 checkpoint 重载一致性）。
  - `[NEW] tests/test_anomaly_evaluation_and_thresholds.py`：覆盖多 SKU 导入、训练/评估 API 与 Worker 全闭环、`FPR@Recall`、`AUPRO`/`AUPIMO`、多 SKU 拆解、三图层 PNG 读取与 `PATCH .../anomaly-thresholds` 不可变 `raw_calibration` 校验。
- **Phase 1 验收门禁**：
  ```powershell
  conda activate amvision
  python -m ruff check backend tests
  python -m pytest tests/test_anomaly_training_and_calibration.py tests/test_anomaly_evaluation_and_thresholds.py
  ```
  5 个模型均离线跑通训练 → `metadata.json` 落盘 → 工业评估 → 阈值更新闭环。

### Phase 2：纯净前向导出、四后端推理守护进程与部署迁移包

- [x] **2.1 纯净前向导出与转换 Worker**
  - `[NEW] backend/service/application/models/anomaly/exporter.py`（`AnomalyExportWrapper`、ONNX / OpenVINO IR / TensorRT FP32/FP16/INT8 导出器；FP32 显式关闭 TF32；EfficientAD 导出期静态分支兼容 TensorRT）。
  - `[NEW] backend/service/application/models/anomaly/conversion_task_service.py`（接入原子 `complete_conversion_publication`）、`backend/workers/conversion/anomaly_conversion_queue_worker.py`、`backend/service/api/rest/v1/routes/anomaly_conversion_tasks/`。
- [x] **2.2 四后端统一运行时与共享后处理**
  - `[NEW] backend/service/application/runtime/anomaly/{predictors.py,runtime.py}`（共用 `backend/service/application/models/anomaly/postprocessor.py`；支持 `artifact_object_prefix` 落盘热图/掩膜/预览图并跨进程透传）。
  - `[MODIFY] backend/service/application/runtime/deployment/runtime_factory.py`、`backend/service/application/runtime/tasks/task_prediction_runtime.py`、`backend/service/api/bootstrap.py`、`backend/inference_daemon/runtime.py`、`backend/workers/inference/inference_queue_worker.py`、`runtimes/manifests/worker-profiles/{conversion.json,inference.json}`。
  - `[NEW] backend/service/application/deployments/anomaly_deployment_service.py`、`backend/service/api/rest/v1/routes/anomaly_deployments/`、`backend/service/api/rest/v1/routes/anomaly_inference_tasks/`（`extra="forbid"` 强制只读阈值语义返回 422；部署创建支持继承与显式覆写）。
- [x] **2.3 部署迁移包 `metadata.json` 扩展**
  - `[MODIFY] backend/contracts/deployments/model_package.py`、`backend/service/application/deployments/package_manifest.py`、`package_import.py`、`transfer_service.py`（打包校验 `metadata_file` + SHA-256、剥离本机 URI、导入重写目标 URI 并保留 `anomaly_thresholds_override`）。
- [x] **2.4 Phase 2 自动化测试**
  - `[NEW] tests/test_anomaly_export_and_parity.py`：PatchCore 与 EfficientAD 在 PyTorch / ONNX Runtime / OpenVINO IR / TensorRT FP32 四后端实测 `score_norm` 与 `pixel_norm` 最大绝对误差 `<= 1e-3`，验证转换 Worker、`422` 阈值拒绝与产物下载安全边界。
  - `[NEW] tests/test_anomaly_deployment_package_transfer.py`：验证导出迁移包内含 `anomaly-metadata` 与部署阈值覆写快照（`0.73 / 0.61`），跨项目导入还原后推理阈值与判定完全一致。
- **Phase 2 验收门禁（2026-12-17 已通过：4/4 专项测试 + 56/56 回归测试全绿，ruff 0 errors，`.tmp/` 已清理）**：
  ```powershell
  conda activate amvision
  python -m ruff check backend tests
  python -m pytest tests/test_anomaly_export_and_parity.py tests/test_anomaly_deployment_package_transfer.py
  ```

### Phase 3：前端全链路工作台与异常自动标注闭环

- [x] **3.1 后端自动标注适配**（2026-12-17 已验收，7/7 通过）
  - `[MODIFY] backend/service/application/deployments/published_inference_gateway.py`、`backend/service/application/auto_annotation_deployments.py`、`auto_annotations.py`、`annotation_assist.py`、`backend/service/api/rest/v1/routes/auto_annotations.py`、`auto_annotation_repository.py`：接通 `anomaly` 已发布推理网关与异常结果转标注 `Draft`（含正常图像级判定、异常缺陷多边形、5 图无落库预览、整批直写与一键撤销）。
  - `[NEW] tests/test_anomaly_auto_annotation.py`：验证来源发现、单图交互预标、批量自动标注、整批撤销与 5 图预览（不落库）。
- [x] **3.2 前端工作台全页面适配（Vue 3 + TypeScript）**（2026-12-17 已验收：全量 `vue-tsc` 0 错、`npm run test:unit` 全绿、`npm run build` 通过、独立隔离库亮暗双主题端到端浏览器验收通过）
  - 数据集导入页增加 `mvtec-anomaly-v1` 支持（单 SKU 与多 SKU 目录识别、排除 `ground_truth/` 掩膜计数、目录树示例）。
  - 训练任务页接入 5 模型表单、模式（`supersimplenet` 无监督/监督）与高级项校验（`dinomaly` 14 倍数 / 默认 392、`efficient-ad` 最小 256 / 固定 batch=1、`center_crop` 成对校验）。
  - 评估报告页接入 `FPR@Recall` 表格与一键设阈值交互（仅更新 `active_thresholds`，保留不可变 `raw_calibration`）、多 SKU/缺陷拆解、工业指标卡片与 FP/FN 快照，并补齐 `dense_routes.py` 序列化 `model_id`/`model_version_id`/`metadata`。
  - 转换与部署向导接入四后端选择与阈值继承/覆写冻结。
  - 推理工作台严格按第 8.2 节与[推理结果-异常热图-暗色设计规范](../design/frontend/prompts/推理完整设计请求/推理结果-异常热图-暗色.txt)实现热图/掩膜/轮廓/原图叠加、透明度滑块（默认 40%）、右侧 `异常分数` 色标、只读 `模型阈值`、业务判定与服务状态分离、默认关闭的非模态右侧详情抽屉（仅展示 px² 实测指标）、独立大图工作区与亮暗双主题（暗色禁用按钮中性灰、原图无暗色滤镜）。
  - 标注页自动标注与交互辅助接入本项目活跃异常部署（只读 `模型阈值`、5 图预览与单图一键预测写入缺陷多边形）。
- **Phase 3 验收门禁（2026-12-17 已通过：后端异常回归 15/15 通过，ruff 0 错；前端 `typecheck` 0 错、全量 `test:unit` 333 套件全绿、`vite build` 成功；亮暗双主题浏览器全链路实测通过并清理 `.tmp/`）**：
  ```powershell
  conda activate amvision
  python -m pytest tests/test_anomaly_auto_annotation.py
  Set-Location frontend/web-ui
  npm run typecheck
  npm run test:unit
  npm run build
  Set-Location ../..
  ```
  并完成浏览器端到端验收：核对亮暗双主题下的推理工作台布局、只读阈值、色标文案、图层切换、透明度调节及异常自动标注 5 图预览与落库回流。

### Phase 4：Workflow 三端口核心节点与双轨复判模板

- [x] **4.1 Workflow 核心节点与契约**（2026-12-17 已验收）
  - `[MODIFY] backend/nodes/core_catalog.py`、`backend/nodes/payload_adapters.py`、`backend/nodes/core_nodes/logic/value/payload_to_value.py`（登记 `anomaly-result.v1`、`anomaly-results-batch.v1`）。
  - `[NEW] backend/nodes/core_nodes/model/deployment/deployment_anomaly.py`、`deployment_anomaly_batch.py`、`backend/nodes/core_nodes/logic/value/anomaly_results_batch_to_items.py`（输出 `anomaly`、`heatmap_image`、`mask_image` 三端口与 `gray_zone` 标志，严禁临时阈值覆写）。
  - `[MODIFY] backend/nodes/core_nodes/support/{deployment_model.py,deployment_batch.py,deployment_result_payloads.py,typed_payload_bridges.py}`、`published_inference_gateway.py`、`workflows/service_runtime/{context.py,builders.py}`、`bootstrap.py` 及前端部署选择器（兼容 `core.model.inference` 与 4 语言 i18n）与调用面板契约标签。
- [x] **4.2 双轨复判示例与端到端回归**（2026-12-17 已验收）
  - `[NEW] tests/test_workflow_anomaly_nodes.py`：验证 Preview IPC 网关单图/批量透传与 `core.model.anomaly` 三端口分别直连 `custom.opencv.connected-components` 面积/轮廓量测、热图/掩膜存盘与 `gray_zone` 条件分支节点及批量拆箱。
  - `[NEW] docs/examples/workflows/anomaly_dual_track_inspection.{template.json,application.json}` 与 `anomaly-dual-track-inspection.md` 新增“监督模型 + 异常模型 + 灰区 VLM 复判”双轨模板示例并纳入仓库级图/绑定校验。
- **Phase 4 验收门禁（2026-12-17 已通过：4 套后端测试 77/77 全绿，前端选择器单测 10/10 通过、`vue-tsc` 0 错、`vite build` 成功；隔离实机浏览器完成 `core.model.anomaly` 节点三端口、部署选择器弹窗加载与 `metal_scratch.png` 预览热图/掩膜渲染验证，`.tmp/` 已清理）**：
  ```powershell
  conda activate amvision
  python -m ruff check backend custom_nodes tests
  python -m pytest tests/test_workflow_anomaly_nodes.py
  ```
  浏览器验证图编辑器连线、Preview 热图/掩膜查看及 App 发布运行通过。

### Phase 5：高分辨率滑窗切片集成（Tiled Ensemble）与后续批次准入

- [x] **5.1 外部滑窗切片训练与推理闭环**（2026-12-17 已验收：`tests/test_anomaly_tiled_ensemble.py` 3/3 全绿、`training-parameter-support.test.ts` 33/33 全绿）
  - `[NEW] backend/service/application/runtime/anomaly/tiling.py`：封装 `anomalib_core.data.utils.tiler.Tiler`，实现单行条带（O(1) 行内存峰值）训练期按需裁块与推理期批量前向 + 二维线性羽化拼接（feather blend），切片逻辑严格位于静态导出图之外；同步为 ONNX Runtime / OpenVINO / TensorRT 预测器补齐静态 batch 自动分块兼容。
  - 激活 `metadata.json.tiling` 字段（`tile_size`、`stride`、`blend_mode="feather"`、`image_score_aggregation`），强制与 `center_crop` 互斥；未启用切片保持 `16,777,216`（16MP）上限，仅启用滑窗切片时按受控上限放宽至 `100,000,000` 像素（单边 `<= 16,384`、总切片 `<= 2,048`），同步接入训练器、全图拼接标定、评估器、四后端运行时与前后端训练参数表单。
  - `[NEW] tests/test_anomaly_tiled_ensemble.py`：在 4K（`3840×2160`）`28×28` 微瑕合成数据集上实测通过，验证 ONNX 单切片静态输入 `[1, 3, 256, 256]`、滑窗微瑕检出与分离度优于整图降采样，以及 PyTorch / ONNX Runtime / OpenVINO / TensorRT FP32 四后端滑窗拼接数值一致（`<= 1e-3`）与评估器兼容。
- [x] **5.2 Batch 2 与 Batch 3 准入检查表及公开文档转正**（2026-12-17 已验收）
  - 已完成 Batch 1 公开能力向 [模型支持矩阵](../reference/models/support-matrix.md)、[数据集格式](../reference/datasets/README.md)（含 [MVTec 异常格式](../reference/datasets/mvtec-anomaly.md)）及 [模型发布运行时配置](../architecture/models/deployment-runtime.md) 的同步转正。
  - 第二批 5 模型（`inp-former`、`fre`、`foundad`、`anomalyvfm`、`glass`，共 10 档位）的详细实施规划与分阶段验收门禁见[工业异常与瑕疵检测第二批实施规划](anomaly-detection-batch2-plan.md)。后续新增第二批与第三批模型均须复用相同架构规范：
    1. 校验本地预训练资产 SHA-256 并更新 `inventory.json`。
    2. 遵循 `anomalib_core` 离线加载、无外网请求。
    3. 复用 `amvar.anomaly-artifact.v1`（`cfm` 另按三维契约扩展）与双层阈值治理。
    4. 补齐对应离线训练/推理/导出单测后再开放至 `anomaly_model_spec.py`。

---

## 10. 已知工程风险、排雷清单与文档同步规则

### 10.1 工程排雷清单

1. **开发环境解释器隔离**：不得依赖系统默认 Python 或在文档中硬编码本机 Conda 绝对路径；开发与测试命令统一以 `conda activate amvision` 为前提。
2. **`ModelInputSpec` 严格校验**：`preprocess="resize"` 时 `ModelInputSpec._validate_preprocess_semantics()` 强制要求 `center=False`、`padding_value=None`、`stride=None`、`auto=False`，构造异常输入契约时不得遗漏。
3. **DINOv2 权重键名差异**：`dinov2-vits14-reg4` 与 `dinov2-vitb14-reg4` 为 Meta `.pth`（键名 `register_tokens`），而 `dinov2-vitl14-reg4` 为 `timm` `.safetensors`（键名 `reg_token`）；必须全部经由 `offline_weights.py` 统一加载。
4. **`SuperSimpleNet` 骨干版本锁定**：必须绑定 torchvision V1 `wide_resnet50_2-95faca4d.pth`（`wide_resnet50_2.tv_in1k`），严禁与 `mh-patchcore` 的 V2 权重混用。
5. **`EfficientAd` 训练与归一化约束**：必须强制 `train_batch_size=1`、`min(H, W) >= 256` 且 `normalization="zero-to-one"`；缺失 `imagenette2.tgz` 时必须走显式降级分支，不得触发隐式下载。
6. **`MHPatchcore` 双精度导出陷阱**：必须移除 `_compute_anomaly_score()` 的 `float64` 强制转换，否则 TensorRT 转换会失败或回退失败。
7. **高分辨率像素上限边界**：当前 `annotation_anomaly.py` 的 `require_anomaly_size()` 与 `model_input_spec.py` 的 `MAX_MODEL_INPUT_PIXELS` 均限制在 `16,777,216` 像素；Phase 0–4 遵守该上限，Phase 5 引入滑窗切片时再对整图与切片尺寸分别建界。
8. **平台控制面测试联动**：向 `SUPPORTED_PLATFORM_TASK_TYPES` 新增 `"anomaly"` 会联动影响 `tests/test_model_profiles.py`、`tests/test_local_auth_api.py` 与系统 bootstrap 能力目录，Phase 0 须同步更新预期。
9. **发行法务打包**：每次新增内嵌第三方源码或补丁文件，必须同步更新 `docs/legal/README.md` 与 `backend/maintenance/release_assembly.py` 中的 `SOURCE_LICENSE_NOTICES`。
10. **临时目录清理**：每个阶段测试与验收结束后，确认无占用进程后必须清理仓库根目录 `.tmp/` 中的缓存与中间文件。

### 10.2 文档同步与转正规则

- 各阶段代码落地并通过对应验收门禁前，不得修改 `docs/architecture/models/`、`docs/reference/models/support-matrix.md`、`docs/reference/datasets/README.md` 与 `docs/api/` 宣称新能力已可用。
- 每个 Phase 验收通过后，同步执行两项文档更新：
  1. 在本文件第 9 节勾选已完成条目并记录对应验证提交号与日期。
  2. 将该阶段已交付的公开能力沉淀至对应架构专题、参考手册与 API 文档。
