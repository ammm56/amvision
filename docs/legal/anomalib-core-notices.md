# Anomalib core 来源声明

本文档记录 `backend/service/application/models/anomalib_core/` 中裁剪、改写代码的来源与本地修改边界。`anomalib_core` 根目录保留上游 Apache-2.0 许可证文本（`LICENSE`）与 `third-party-programs.txt`，详细裁剪与离线改造说明统一记录在本文档。

## 适用范围

- `backend/service/application/models/anomalib_core/__init__.py`
- `backend/service/application/models/anomalib_core/offline_weights.py`
- `backend/service/application/models/anomalib_core/data/dataclasses/`
- `backend/service/application/models/anomalib_core/data/transforms/`
- `backend/service/application/models/anomalib_core/data/utils/`（`tiler.py`、`generators/`）
- `backend/service/application/models/anomalib_core/metrics/`
- `backend/service/application/models/anomalib_core/models/components/`
- `backend/service/application/models/anomalib_core/models/image/patchcore/`
- `backend/service/application/models/anomalib_core/models/image/mh_patchcore/`
- `backend/service/application/models/anomalib_core/models/image/efficient_ad/`
- `backend/service/application/models/anomalib_core/models/image/supersimplenet/`
- `backend/service/application/models/anomalib_core/models/image/dinomaly/`
- `backend/service/application/models/anomalib_core/models/image/inp_former/`
- `backend/service/application/models/anomalib_core/models/image/fre/`
- `backend/service/application/models/anomalib_core/models/image/foundad/`
- `backend/service/application/models/anomalib_core/models/image/anomalyvfm/`
- `backend/service/application/models/anomalib_core/models/image/glass/`
- `backend/service/application/models/anomalib_core/post_processing/`
- `backend/service/application/models/anomalib_core/pre_processing/`
- `backend/service/application/models/anomalib_core/utils/`

## 上游项目

- Anomalib（`open-edge-platform/anomalib`，v2.9.x）
  - Copyright (C) 2022-2026 Intel Corporation.
  - Licensed under the Apache License, Version 2.0.
- PatchCore / MH-PatchCore
  - 基于 Anomalib 上游实现（Apache License 2.0）。
- EfficientAD
  - 基于 Anomalib 上游实现（Apache License 2.0）。
- SuperSimpleNet
  - Original Code: Copyright (c) 2024 Blaž Rolih（MIT License）；Modified by Intel Corporation（Apache License 2.0）。
- Dinomaly
  - Based on Dinomaly by guojiajeremy（MIT License）；Modified by Intel Corporation（Apache License 2.0）。
- INP-Former
  - Based on INP-Former by Wei Luo（MIT License，随目录保留 `inp_former/LICENSE`）；Modified by Intel Corporation（Apache License 2.0）。
- FRE
  - 基于 Anomalib 上游实现（Apache License 2.0）。
- FoundAD
  - Based on FoundAD by the FoundAD authors（MIT License，随目录保留 `foundad/LICENSE`）；Modified by Intel Corporation（Apache License 2.0）。
  - 注意：`foundad` 的 `dinov3-base` 档位所使用的 `dinov3-vit-base-patch16` 预训练权重文件（本地外置资产，不随源码分发）遵循 Meta DINOv3 权重许可条款，商业分发或再分发前须单独核实。
- AnomalyVFM
  - Derived from AnomalyVFM by Matic Fučka（MIT License，随目录保留 `anomalyvfm/LICENSE`）；Modified by Intel Corporation（Apache License 2.0）。
- GLASS
  - 基于 Anomalib 上游实现（Apache License 2.0）。

## 本项目修改规则

- 运行时代码不得依赖 `projectsrc/`。
- 包路径统一重写为 `backend.service.application.models.anomalib_core.*`，Lightning 依赖统一适配项目现有 `pytorch_lightning`。
- 彻底移除上游 `cli/`、`callbacks/`、`deploy/`、`engine/`、`loggers/`、`pipelines/`、`visualization/`、`models/video/`、`models/components/flow/`、`models/components/base/export_mixin/` 及未选型图像模型，不引入 `FrEIA`、`matplotlib`、`omegaconf`、`jsonargparse`、`open-clip-torch`、`ollama`、`wandb`、`mlflow`、`comet`、`gradio`。
- 实行严格全离线权重加载：所有骨干和教师权重必须通过显式本地路径（`data/files/models/pretrained/anomaly/`）加载，禁止隐式联网下载；新增 `offline_weights.py` 统一支持 `.pth` / `.safetensors` 与 Meta / `timm` DINOv2 键名适配。
- 实施第一批 6 项工业导出与稳定性补丁：`TimmFeatureExtractor` 离线加载、`PatchcoreModel` 设备对齐、`MHPatchcoreModel` 去除 `float64` 兼容 TensorRT、`EfficientAd` 离线化及 `batch_imagenet=None` / 除零保护 / 纯正常分位数回退、`Supersimplenet` 锁定 V1 骨干、`Dinomaly` 使用 `topk` 替代 `sort`。
- 实施第二批 10 项离线与稳定性补丁：`InpFormer` 先解析 `large` 目标层与矩形输入网格重塑、`topk` 评分替换与 loss 分母防除零；`FRE` 动态推导 `TiedAE.input_dim` 并钳位 `latent_dim`；`FoundAD` 严格离线加载 DINOv2/DINOv3 编码器与训练/推理增强解耦；`AnomalyVFM` 彻底移除 `huggingface_hub`、改为纯本地 `safetensors` 加载、统一返回 `InferenceBatch` 并禁用非 CUDA 隐式 autocast；`GLASS` 移除在线下载并新增本地 DTD 离线缓存解压、兼容字典批次 `calculate_center` 与动态尺寸 `[B, 1, H, W]` 输出。
- 后续扩展第三批模型时，须同步更新本文档与随附许可文件。
