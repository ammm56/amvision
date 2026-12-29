"""工业异常与瑕疵检测五模型离线训练执行器与 checkpoint 管理器。

支持第一批 5 个核心模型的严格离线训练、验证标定与模型状态持久化：
- ``patchcore``（``wide_resnet50_2``，单次特征提取 + 贪心核心集下采样）
- ``mh-patchcore``（``wide_resnet50_2.tv2_in1k``，3-pass 流式 PCA / 协方差白化 / MergeReduce 有界记忆库）
- ``efficient-ad``（``pdn_small`` / ``pdn_medium``，本地教师权重 + 可选本地 ``imagenette2.tgz`` penalty 数据集）
- ``supersimplenet``（``wide_resnet50_2.tv_in1k`` V1 权重，支持 ``unsupervised`` 与 ``supervised`` 双模式）
- ``dinomaly``（DINOv2-reg4 ``small`` / ``base`` / ``large``，冻结骨干 + Bottleneck/Decoder 重建）
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import math
import random
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Any, Literal

import numpy as np
import torch
from torch import nn
from torch.utils.data import DataLoader
from torchvision.datasets import ImageFolder
from torchvision.transforms import v2 as tv_transforms

from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomalib_core.models.image.efficient_ad.lightning_model import (
    _extract_tar_safely,
)
from backend.service.application.models.anomalib_core.offline_weights import (
    load_local_backbone_weights,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyActiveThresholds,
    AnomalyArtifactMetadata,
    AnomalyModelTypeLiteral,
    AnomalyPostprocessDefaults,
    AnomalyRawCalibration,
    AnomalyTilingConfig,
    AnomalyTrainingModeLiteral,
    CenterCropConfig,
    SpatialSizeSchema,
    write_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.checkpoint_selection import (
    validate_checkpoint_selection,
)
from backend.service.application.models.anomaly.dataset_loader import (
    AnomalyDatasetBundle,
    AnomalyPreflightResult,
    AnomalySampleItem,
    AnomalyTorchDataset,
    ValFallbackStrategy,
    inspect_anomaly_training_dataset,
    load_binary_mask,
    load_rgb_image,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
    calibrate_anomaly_outputs,
    summarize_calibration,
)
from backend.service.application.models.anomaly.precision import (
    anomaly_inference_precision,
)
from backend.service.application.models.training.amp_policy import (
    TrainingAmpRuntime,
    build_training_autocast_context,
    resolve_training_amp_runtime,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_PRETRAINED_CATALOG_ROOT,
    ANOMALYVFM_MODEL_TYPE,
    DINOMALY_MODEL_TYPE,
    EFFICIENT_AD_IMAGENETTE_ARCHIVE_REL,
    EFFICIENT_AD_MODEL_TYPE,
    FOUNDAD_MODEL_TYPE,
    FRE_MODEL_TYPE,
    GLASS_DTD_ARCHIVE_REL,
    GLASS_MODEL_TYPE,
    INP_FORMER_MODEL_TYPE,
    MH_PATCHCORE_MODEL_TYPE,
    PATCHCORE_MODEL_TYPE,
    SUPERSIMPLENET_MODEL_TYPE,
    resolve_anomaly_pretrained_asset,
    validate_anomaly_spatial_size,
    validate_foundad_projector_embed_dim,
)
from backend.service.domain.models.model_input_spec import (
    ModelInputSpec,
    SpatialSize,
    build_anomaly_model_input_spec,
)

logger = logging.getLogger(__name__)

ANOMALY_CHECKPOINT_FORMAT = "amvar.anomaly-checkpoint.v1"

ProgressCallback = Callable[[str, float, dict[str, Any]], None]
CancelCheckCallback = Callable[[], bool]


@dataclass(frozen=True)
class AnomalyTrainingConfig:
    """描述单次异常检测模型离线训练的完整参数配置。"""

    model_type: AnomalyModelTypeLiteral
    model_scale: str = "default"
    training_mode: AnomalyTrainingModeLiteral = "unsupervised"
    input_width: int | None = None
    input_height: int | None = None
    center_crop_width: int | None = None
    center_crop_height: int | None = None
    max_epochs: int = 10
    batch_mode: Literal["auto", "fixed"] = "fixed"
    batch_size: int | None = 8
    batch_target_memory_fraction: float = 0.6
    batch_minimum_size: int = 1
    batch_maximum_size: int | None = None
    batch_recover_on_oom: bool = True
    batch_oom_max_retries: int = 3
    learning_rate: float | None = None
    weight_decay: float | None = None
    num_workers: int = 0
    seed: int = 42
    device: str = "auto"
    val_fallback_strategy: ValFallbackStrategy = "auto"
    val_split_ratio: float = 0.15
    normal_quantile: float = 0.99
    # 模型专属参数
    coreset_sampling_ratio: float = 0.1
    # 固定评分模式在建库前选定，不根据验证图的标签或掩膜切换特征。
    image_scoring: Literal["auto", "peak", "local_detail"] = "auto"
    resize_mode: Literal["linear", "antialias"] = "linear"
    num_neighbors: int = 9
    pca_variance_ratio: float = 0.99
    covariance_shrinkage: float = 0.07
    memory_bank_size: int = 1000
    local_coreset_size: int = 256
    use_penalty_dataset: bool = True
    perlin_threshold: float = 0.2
    use_context_recentering: bool = False
    bottleneck_dropout: float = 0.2
    decoder_depth: int = 8
    # Batch 2 模型专属参数
    inp_num: int = 6
    remove_class_token: bool = True
    pooling_kernel_size: int = 2
    latent_dim: int = 220
    pred_depth: int = 6
    pred_emb_dim: int = 384
    n_layer: int = 3
    top_k: int = 10
    foundad_dropout: float = 0.2
    use_few_shot_augmentation: bool = True
    calibration_mode: Literal["dataset", "sigmoid_default"] = "dataset"
    vfm_precision: Literal["float32", "float16"] = "float32"
    use_dtd_dataset: bool = True
    glass_step: int = 20
    gaussian_noise_std: float = 0.015
    radius_quantile: float = 0.75
    focal_loss_quantile_threshold: float = 0.5
    # 本地离线权重与辅助数据路径（为空时按预训练目录自动解析）
    pretrained_weights_path: Path | None = None
    imagenette_archive_path: Path | None = None
    imagenette_cache_dir: Path | None = None
    dtd_archive_path: Path | None = None
    dtd_cache_dir: Path | None = None
    # Phase 5 外部滑窗切片配置（为 None 时走整图单次前向）
    tiling: AnomalyTilingConfig | None = None
    max_tiles_per_train_image: int | None = None
    # Dinomaly 与 INP-Former 训练精度，权重和标定仍使用 FP32。
    training_precision: Literal["auto", "fp32", "bf16"] = "auto"
    # 仅有独立、包含两类样本的验证集时记录重建模型的整图 AUROC。
    evaluation_interval: int = 5
    # 只允许独立验证集参与选轮，沿用末轮交付时不额外保存模型副本。
    checkpoint_selection: Literal["last", "image_auroc", "pixel_f1"] = "last"


@dataclass(frozen=True)
class AnomalyTrainingOutcome:
    """一次离线异常检测训练完成后的产出路径与核心摘要。"""

    checkpoint_path: Path
    metadata_path: Path
    metrics_path: Path
    metadata: AnomalyArtifactMetadata
    metrics: dict[str, Any]
    preflight: AnomalyPreflightResult
    duration_seconds: float
    warnings: tuple[str, ...] = field(default_factory=tuple)


def resolve_torch_device(device_spec: str) -> torch.device:
    """解析目标训练/推理 PyTorch 设备，默认自动优先 CUDA。"""

    normalized = (device_spec or "auto").strip().lower()
    if normalized == "auto":
        return torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
    if normalized.startswith("cuda") and not torch.cuda.is_available():
        raise InvalidRequestError(f"请求设备 {device_spec!r} 不可用：当前环境未检测到 CUDA")
    return torch.device(normalized)


def _seed_everything(seed: int) -> None:
    """固定 Python / NumPy / PyTorch 随机种子，保障标定与训练可复现。"""

    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def _resolve_cuda_amp_config(
    device: torch.device,
    *,
    prefer_fp16: bool = False,
    allow_fp16: bool = True,
) -> tuple[bool, torch.dtype, torch.amp.GradScaler | None]:
    """根据设备与模型数值特性返回 CUDA 自动混合精度配置。

    说明：
    - ``SuperSimpleNet`` 含 ``Conv2d(1537 -> 128, k=5)``，在 Windows cuDNN 上 FP16 + GradScaler
      吞吐较 BF16 高约 2.4 倍且显存减半；
    - ``Dinomaly``（ViT / DINOv2）在 FP16 窄指数范围下易溢出 NaN，因此仅在支持 BF16 的
      Ampere 及以上 GPU 启用 BF16，不支持 BF16 时回退 FP32。
    """

    if device.type != "cuda":
        return False, torch.float32, None
    if prefer_fp16 and allow_fp16:
        return True, torch.float16, torch.amp.GradScaler("cuda")
    if torch.cuda.is_bf16_supported():
        return True, torch.bfloat16, None
    if allow_fp16:
        return True, torch.float16, torch.amp.GradScaler("cuda")
    return False, torch.float32, None


def resolve_anomaly_input_contract(
    config: AnomalyTrainingConfig,
) -> tuple[ModelInputSpec, CenterCropConfig | None]:
    """根据训练配置校验并构造 ``ModelInputSpec`` 与可选 ``CenterCropConfig``。"""

    asset = resolve_anomaly_pretrained_asset(
        model_type=config.model_type,
        model_scale=config.model_scale,
    )
    width = config.input_width if config.input_width is not None else asset.default_spatial_size.width
    height = config.input_height if config.input_height is not None else asset.default_spatial_size.height

    center_crop: CenterCropConfig | None = None
    if config.center_crop_width is not None or config.center_crop_height is not None:
        crop_w = config.center_crop_width if config.center_crop_width is not None else width
        crop_h = config.center_crop_height if config.center_crop_height is not None else height
        if crop_w > width or crop_h > height:
            raise InvalidRequestError("center_crop 尺寸不能大于 input_size 缩放尺寸")
        center_crop = CenterCropConfig(
            resize_size=SpatialSizeSchema(width=width, height=height),
            crop_size=SpatialSizeSchema(width=crop_w, height=crop_h),
        )
        final_size = SpatialSize(width=crop_w, height=crop_h)
    else:
        final_size = SpatialSize(width=width, height=height)

    try:
        validate_anomaly_spatial_size(
            model_type=config.model_type,
            model_scale=config.model_scale,
            spatial_size=final_size,
        )
        if config.model_type == FOUNDAD_MODEL_TYPE:
            validate_foundad_projector_embed_dim(
                model_scale=config.model_scale,
                pred_emb_dim=config.pred_emb_dim,
            )
    except ValueError as error:
        raise InvalidRequestError(str(error)) from error

    input_spec = build_anomaly_model_input_spec(
        model_type=config.model_type,
        spatial_size=final_size,
        center_crop=center_crop is not None,
        resize_mode=config.resize_mode,
    )
    return input_spec, center_crop


def resolve_local_pretrained_weights_path(
    *,
    model_type: str,
    model_scale: str,
    pretrained_root: Path | None = None,
    explicit_path: Path | None = None,
) -> Path:
    """解析并校验第一批模型的本地离线预训练权重文件路径。"""

    if explicit_path is not None:
        resolved = explicit_path.resolve()
        if not resolved.is_file():
            raise InvalidRequestError("找不到指定的本地预训练权重文件", details={"path": str(resolved)})
        return resolved

    asset = resolve_anomaly_pretrained_asset(model_type=model_type, model_scale=model_scale)
    base_dir = pretrained_root or (Path("data/files") / ANOMALY_PRETRAINED_CATALOG_ROOT)
    candidate = (base_dir / asset.weight_relative_path).resolve()
    if not candidate.is_file():
        raise InvalidRequestError(
            f"缺少 {model_type}({model_scale}) 的本地离线预训练权重文件，禁止联网下载",
            details={"expected_path": str(candidate)},
        )
    return candidate


def build_anomaly_torch_model(
    *,
    model_type: str,
    model_scale: str,
    pretrained_weights_path: Path | None,
    pre_trained: bool = True,
    training_mode: AnomalyTrainingModeLiteral = "unsupervised",
    model_kwargs: dict[str, Any] | None = None,
) -> tuple[nn.Module, dict[str, Any]]:
    """按模型类型构建纯 PyTorch 异常检测核心模型并返回初始化配置字典。"""

    kwargs = dict(model_kwargs or {})
    asset = resolve_anomaly_pretrained_asset(model_type=model_type, model_scale=model_scale)
    normalized_type = asset.model_type

    if normalized_type == PATCHCORE_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.patchcore.torch_model import (
            PatchcoreModel,
        )

        init_cfg = {
            "backbone": asset.backbone,
            "layers": list(kwargs.get("layers", ("layer2", "layer3"))),
            "num_neighbors": int(kwargs.get("num_neighbors", 9)),
        }
        init_cfg["score_fraction"] = float(kwargs.get("score_fraction", 0.0))
        init_cfg["image_metric"] = str(kwargs.get("image_metric", "euclidean"))
        init_cfg["spatial_support"] = bool(kwargs.get("spatial_support", False))
        init_cfg["area_gain"] = float(kwargs.get("area_gain", 0.0))
        init_cfg["relative_detail"] = bool(kwargs.get("relative_detail", False))
        model = PatchcoreModel(
            score_fraction=init_cfg["score_fraction"],
            image_metric=init_cfg["image_metric"],
            spatial_support=init_cfg["spatial_support"],
            area_gain=init_cfg["area_gain"],
            relative_detail=init_cfg["relative_detail"],
            backbone=init_cfg["backbone"],
            layers=init_cfg["layers"],
            pre_trained=pre_trained,
            num_neighbors=init_cfg["num_neighbors"],
            pretrained_weights_path=pretrained_weights_path if pre_trained else None,
        )
        return model, init_cfg

    if normalized_type == MH_PATCHCORE_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.mh_patchcore.torch_model import (
            MHPatchcoreModel,
        )

        init_cfg = {
            "backbone": asset.backbone,
            "layers": list(kwargs.get("layers", ("layer2", "layer3"))),
            "pca_variance_ratio": float(kwargs.get("pca_variance_ratio", 0.99)),
            "covariance_shrinkage": float(kwargs.get("covariance_shrinkage", 0.07)),
            "memory_bank_size": int(kwargs.get("memory_bank_size", 1000)),
            "local_coreset_size": int(kwargs.get("local_coreset_size", 256)),
            "num_neighbors": int(kwargs.get("num_neighbors", 9)),
        }
        model = MHPatchcoreModel(
            backbone=init_cfg["backbone"],
            layers=init_cfg["layers"],
            pre_trained=pre_trained,
            pca_variance_ratio=init_cfg["pca_variance_ratio"],
            covariance_shrinkage=init_cfg["covariance_shrinkage"],
            memory_bank_size=init_cfg["memory_bank_size"],
            local_coreset_size=init_cfg["local_coreset_size"],
            num_neighbors=init_cfg["num_neighbors"],
            pretrained_weights_path=pretrained_weights_path if pre_trained else None,
        )
        return model, init_cfg

    if normalized_type == EFFICIENT_AD_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.efficient_ad.torch_model import (
            EfficientAdModel,
            EfficientAdModelSize,
        )

        size_enum = EfficientAdModelSize.M if asset.model_scale == "medium" else EfficientAdModelSize.S
        init_cfg = {
            "teacher_out_channels": int(kwargs.get("teacher_out_channels", 384)),
            "model_size": size_enum.value,
            "padding": bool(kwargs.get("padding", False)),
            "pad_maps": bool(kwargs.get("pad_maps", True)),
        }
        model = EfficientAdModel(
            teacher_out_channels=init_cfg["teacher_out_channels"],
            model_size=size_enum,
            padding=init_cfg["padding"],
            pad_maps=init_cfg["pad_maps"],
        )
        if pre_trained:
            if pretrained_weights_path is None:
                raise InvalidRequestError("efficient-ad 必须提供本地 teacher 权重路径")
            load_local_backbone_weights(
                model.teacher,
                pretrained_weights_path,
                strict_backbone=True,
            )
            model.teacher.eval()
            for param in model.teacher.parameters():
                param.requires_grad = False
        return model, init_cfg

    if normalized_type == SUPERSIMPLENET_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.supersimplenet.torch_model import (
            SupersimplenetModel,
        )

        supervised = training_mode == "supervised"
        init_cfg = {
            "backbone": asset.backbone,
            "layers": list(kwargs.get("layers", ("layer2", "layer3"))),
            "perlin_threshold": float(kwargs.get("perlin_threshold", 0.2)),
            "stop_grad": not supervised,
            "adapt_cls_features": bool(kwargs.get("adapt_cls_features", False)),
            "supervised": supervised,
        }
        model = SupersimplenetModel(
            perlin_threshold=init_cfg["perlin_threshold"],
            backbone=init_cfg["backbone"],
            layers=init_cfg["layers"],
            stop_grad=init_cfg["stop_grad"],
            adapt_cls_features=init_cfg["adapt_cls_features"],
            pre_trained=pre_trained,
            pretrained_weights_path=pretrained_weights_path if pre_trained else None,
        )
        return model, init_cfg

    if normalized_type == DINOMALY_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.dinomaly.torch_model import (
            DinomalyModel,
        )

        decoder_depth = int(kwargs.get("decoder_depth", 8))
        raw_fuse_decoder = kwargs.get("fuse_layer_decoder")
        if raw_fuse_decoder is not None:
            fuse_layer_decoder = raw_fuse_decoder
        elif decoder_depth == 8:
            fuse_layer_decoder = None
        elif decoder_depth >= 2:
            mid = max(1, decoder_depth // 2)
            fuse_layer_decoder = [list(range(mid)), list(range(mid, decoder_depth))]
        else:
            fuse_layer_decoder = [[0]]

        init_cfg = {
            "encoder_name": asset.backbone,
            "bottleneck_dropout": float(kwargs.get("bottleneck_dropout", 0.2)),
            "decoder_depth": decoder_depth,
            "fuse_layer_decoder": fuse_layer_decoder,
            "use_context_recentering": bool(kwargs.get("use_context_recentering", False)),
            "remove_class_token": bool(kwargs.get("remove_class_token", False)),
        }
        model = DinomalyModel(
            encoder_name=init_cfg["encoder_name"],
            bottleneck_dropout=init_cfg["bottleneck_dropout"],
            decoder_depth=init_cfg["decoder_depth"],
            fuse_layer_decoder=init_cfg["fuse_layer_decoder"],
            use_context_recentering=init_cfg["use_context_recentering"],
            remove_class_token=init_cfg["remove_class_token"],
            pre_trained=pre_trained,
            pretrained_weights_path=pretrained_weights_path if pre_trained else None,
        )
        for param in model.parameters():
            param.requires_grad = False
        for param in model.bottleneck.parameters():
            param.requires_grad = True
        for param in model.decoder.parameters():
            param.requires_grad = True
        if pre_trained:
            for mod in (model.bottleneck, model.decoder):
                for sub in mod.modules():
                    if isinstance(sub, nn.Linear):
                        nn.init.trunc_normal_(sub.weight, std=0.01, a=-0.03, b=0.03)
                        if sub.bias is not None:
                            nn.init.constant_(sub.bias, 0.0)
                    elif isinstance(sub, nn.LayerNorm):
                        nn.init.constant_(sub.bias, 0.0)
                        nn.init.constant_(sub.weight, 1.0)
        return model, init_cfg

    if normalized_type == INP_FORMER_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.inp_former.torch_model import (
            InpFormerModel,
        )

        init_cfg = {
            "encoder_name": asset.backbone,
            "inp_num": int(kwargs.get("inp_num", 6)),
            "remove_class_token": bool(kwargs.get("remove_class_token", True)),
        }
        model = InpFormerModel(
            encoder_name=init_cfg["encoder_name"],
            inp_num=init_cfg["inp_num"],
            remove_class_token=init_cfg["remove_class_token"],
            pre_trained=pre_trained,
            pretrained_weights_path=pretrained_weights_path if pre_trained else None,
        )
        for param in model.parameters():
            param.requires_grad = False
        trainable_groups = _inp_former_trainable_groups(model)
        for group in trainable_groups:
            for param in group.parameters():
                param.requires_grad = True
        if pre_trained:
            for mod in trainable_groups:
                for sub in mod.modules():
                    if isinstance(sub, nn.Linear):
                        nn.init.trunc_normal_(sub.weight, std=0.01, a=-0.03, b=0.03)
                        if sub.bias is not None:
                            nn.init.constant_(sub.bias, 0.0)
                    elif isinstance(sub, nn.LayerNorm):
                        if sub.bias is not None:
                            nn.init.constant_(sub.bias, 0.0)
                        if sub.weight is not None:
                            nn.init.constant_(sub.weight, 1.0)
        return model, init_cfg

    if normalized_type == FRE_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.fre.torch_model import (
            FREModel,
        )

        raw_size = kwargs.get("input_size")
        if isinstance(raw_size, (list, tuple)) and len(raw_size) == 2:
            resolved_hw = (int(raw_size[0]), int(raw_size[1]))
        else:
            resolved_hw = asset.default_spatial_size.hw
        layer_name = str(kwargs.get("layer", "layer3"))
        pooling_kernel_size = int(kwargs.get("pooling_kernel_size", 2))
        latent_dim = int(kwargs.get("latent_dim", 220))
        explicit_input_dim = (
            int(kwargs["input_dim"]) if kwargs.get("input_dim") is not None else None
        )
        model = FREModel(
            backbone=asset.backbone,
            layer=layer_name,
            input_dim=explicit_input_dim,
            latent_dim=latent_dim,
            pre_trained=pre_trained,
            pooling_kernel_size=pooling_kernel_size,
            input_size=resolved_hw,
            pretrained_weights_path=pretrained_weights_path if pre_trained else None,
        )
        for param in model.feature_extractor.parameters():
            param.requires_grad = False
        for param in model.fre_model.parameters():
            param.requires_grad = True
        init_cfg = {
            "backbone": asset.backbone,
            "layer": layer_name,
            "input_dim": int(model.input_dim),
            "latent_dim": int(model.latent_dim),
            "pooling_kernel_size": pooling_kernel_size,
            "input_size": [resolved_hw[0], resolved_hw[1]],
        }
        return model, init_cfg

    if normalized_type == FOUNDAD_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.foundad.torch_model import (
            FoundADModel,
        )

        pred_emb_dim = int(kwargs.get("pred_emb_dim", 384))
        try:
            validate_foundad_projector_embed_dim(
                model_scale=asset.model_scale,
                pred_emb_dim=pred_emb_dim,
            )
        except ValueError as error:
            raise InvalidRequestError(str(error)) from error
        raw_size = kwargs.get("input_size")
        if isinstance(raw_size, (list, tuple)) and len(raw_size) == 2:
            resolved_hw = (int(raw_size[0]), int(raw_size[1]))
        else:
            resolved_hw = asset.default_spatial_size.hw
        init_cfg = {
            "encoder_name": asset.backbone,
            "pred_depth": int(kwargs.get("pred_depth", 6)),
            "pred_emb_dim": pred_emb_dim,
            "n_layer": int(kwargs.get("n_layer", 3)),
            "top_k": int(kwargs.get("top_k", 10)),
            "dropout": float(kwargs.get("dropout", kwargs.get("foundad_dropout", 0.2))),
            "input_size": [resolved_hw[0], resolved_hw[1]],
        }
        model = FoundADModel(
            encoder_name=init_cfg["encoder_name"],
            pred_depth=init_cfg["pred_depth"],
            pred_emb_dim=init_cfg["pred_emb_dim"],
            n_layer=init_cfg["n_layer"],
            top_k=init_cfg["top_k"],
            dropout=init_cfg["dropout"],
            image_size=resolved_hw,
            pre_trained=pre_trained,
            pretrained_weights_path=pretrained_weights_path if pre_trained else None,
        )
        return model, init_cfg

    if normalized_type == ANOMALYVFM_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.anomalyvfm.torch_model import (
            AnomalyVFMModel,
        )

        precision = str(kwargs.get("precision", kwargs.get("vfm_precision", "float32"))).strip().lower()
        if precision not in {"float32", "float16"}:
            precision = "float32"
        init_cfg = {"precision": precision}
        model = AnomalyVFMModel(
            weights_path=pretrained_weights_path if pre_trained else None,
            load_weights=pre_trained,
            precision=precision,
        )
        for param in model.parameters():
            param.requires_grad = False
        model.eval()
        return model, init_cfg

    if normalized_type == GLASS_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.glass.torch_model import (
            GlassModel,
        )

        raw_size = kwargs.get("input_size")
        if isinstance(raw_size, (list, tuple)) and len(raw_size) == 2:
            resolved_hw = (int(raw_size[0]), int(raw_size[1]))
        else:
            resolved_hw = asset.default_spatial_size.hw
        anomaly_source = kwargs.get("anomaly_source_path") if pre_trained else None
        init_cfg = {
            "input_size": [resolved_hw[0], resolved_hw[1]],
            "backbone": asset.backbone,
            "layers": list(kwargs.get("layers", ("layer2", "layer3"))),
            "step": int(kwargs.get("step", kwargs.get("glass_step", 20))),
            "gaussian_noise_std": float(kwargs.get("gaussian_noise_std", 0.015)),
            "radius_quantile": float(kwargs.get("radius_quantile", 0.75)),
            "focal_loss_quantile_threshold": float(kwargs.get("focal_loss_quantile_threshold", 0.5)),
        }
        model = GlassModel(
            input_shape=resolved_hw,
            anomaly_source_path=anomaly_source,
            backbone=init_cfg["backbone"],
            layers=init_cfg["layers"],
            pre_trained=pre_trained,
            step=init_cfg["step"],
            gaussian_noise_std=init_cfg["gaussian_noise_std"],
            radius_quantile=init_cfg["radius_quantile"],
            focal_loss_quantile_threshold=init_cfg["focal_loss_quantile_threshold"],
            pretrained_weights_path=pretrained_weights_path if pre_trained else None,
        )
        return model, init_cfg

    raise InvalidRequestError(f"不支持的异常检测模型类型: {model_type}")


def compute_file_sha256(path: Path) -> str:
    """流式计算本地文件 SHA-256 十六进制摘要。"""

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file_sha256(path: Path, expected_sha256: str | None) -> str:
    """校验本地文件 SHA-256 是否与预期摘要一致，不匹配时立即报错。"""

    actual = compute_file_sha256(path)
    if expected_sha256 and actual.lower() != expected_sha256.strip().lower():
        raise InvalidRequestError(
            "权重文件 SHA-256 校验失败，文件可能已损坏或被篡改",
            details={
                "path": str(path),
                "expected_sha256": expected_sha256,
                "actual_sha256": actual,
            },
        )
    return actual


def resolve_zero_shot_external_weights_path(
    *,
    checkpoint_path: Path,
    payload: dict[str, Any],
    explicit_weights_path: Path | None = None,
    storage_root: Path | None = None,
) -> Path:
    """按优先级解析零样本轻量引用 checkpoint 对应的外部 ``.safetensors`` 权重路径。"""

    candidates: list[Path] = []
    if explicit_weights_path is not None:
        candidates.append(explicit_weights_path)
    candidates.append(checkpoint_path.parent / "anomalyvfm_weights.safetensors")

    rel_raw = payload.get("external_weights_relative_path")
    if isinstance(rel_raw, str) and rel_raw.strip():
        clean_rel = rel_raw.strip().replace("\\", "/")
        candidates.append(checkpoint_path.parent / clean_rel)
        if storage_root is not None:
            candidates.append(storage_root / clean_rel)
        candidates.append(Path("data/files") / clean_rel)

    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file():
            return resolved

    raise InvalidRequestError(
        "找不到 AnomalyVFM 外部权重文件（model.safetensors / anomalyvfm_weights.safetensors）",
        details={
            "checkpoint_path": str(checkpoint_path),
            "external_weights_relative_path": rel_raw,
        },
    )


def save_anomaly_torch_checkpoint(
    path: Path,
    *,
    model: nn.Module,
    model_type: str,
    model_scale: str,
    training_mode: AnomalyTrainingModeLiteral,
    model_init_kwargs: dict[str, Any],
    input_spec: ModelInputSpec,
    center_crop: CenterCropConfig | None = None,
    zero_shot_reference: bool = False,
    external_weights_relative_path: str | None = None,
    external_weights_sha256: str | None = None,
) -> Path:
    """将已训练的 PyTorch 异常模型权重与重建配置保存为 checkpoint（支持零样本轻量引用）。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    if zero_shot_reference:
        cpu_state_dict: dict[str, torch.Tensor] = {}
    else:
        cpu_state_dict = {key: val.detach().cpu() for key, val in model.state_dict().items()}
    payload: dict[str, Any] = {
        "format": ANOMALY_CHECKPOINT_FORMAT,
        "model_type": model_type,
        "model_scale": model_scale,
        "training_mode": training_mode,
        "model_init_kwargs": model_init_kwargs,
        "input_spec": input_spec.to_payload(),
        "center_crop": center_crop.model_dump(mode="json") if center_crop is not None else None,
        "state_dict": cpu_state_dict,
    }
    if zero_shot_reference:
        payload["zero_shot_reference"] = True
        payload["external_weights_relative_path"] = external_weights_relative_path
        payload["external_weights_sha256"] = external_weights_sha256
    torch.save(payload, path)
    return path


def load_anomaly_torch_checkpoint(
    path: Path,
    *,
    device: str | torch.device = "cpu",
    external_weights_path: Path | None = None,
    storage_root: Path | None = None,
) -> tuple[nn.Module, dict[str, Any]]:
    """离线加载异常检测 checkpoint（兼容动态 buffer 恢复与 AnomalyVFM 零样本外部权重校验）。"""

    if not path.is_file():
        raise InvalidRequestError("找不到异常检测模型 checkpoint 文件", details={"path": str(path)})
    payload = torch.load(path, map_location="cpu", weights_only=False)
    if not isinstance(payload, dict) or payload.get("format") != ANOMALY_CHECKPOINT_FORMAT:
        raise InvalidRequestError(
            "异常检测 checkpoint 格式不受支持",
            details={"path": str(path), "format": payload.get("format") if isinstance(payload, dict) else None},
        )

    target_device = torch.device(device) if isinstance(device, str) else device
    model_type = str(payload["model_type"])
    model_scale = str(payload["model_scale"])
    if payload.get("zero_shot_reference") is True:
        resolved_weights = resolve_zero_shot_external_weights_path(
            checkpoint_path=path,
            payload=payload,
            explicit_weights_path=external_weights_path,
            storage_root=storage_root,
        )
        verify_file_sha256(resolved_weights, payload.get("external_weights_sha256"))
        model, _ = build_anomaly_torch_model(
            model_type=model_type,
            model_scale=model_scale,
            pretrained_weights_path=resolved_weights,
            pre_trained=True,
            training_mode=payload.get("training_mode", "unsupervised"),
            model_kwargs=payload.get("model_init_kwargs") or {},
        )
        if model_type == ANOMALYVFM_MODEL_TYPE and target_device.type == "cpu":
            logger.warning("AnomalyVFM 正在 CPU 上加载运行，单图推理较慢，建议优先使用 CUDA GPU。")
    else:
        model, _ = build_anomaly_torch_model(
            model_type=model_type,
            model_scale=model_scale,
            pretrained_weights_path=None,
            pre_trained=False,
            training_mode=payload.get("training_mode", "unsupervised"),
            model_kwargs=payload.get("model_init_kwargs") or {},
        )
        model.load_state_dict(payload["state_dict"], strict=True)
    model = model.to(target_device)
    model.eval()
    return model, payload


@torch.no_grad()
def _predict_dataset_raw(
    model: nn.Module,
    dataset: AnomalyTorchDataset,
    *,
    device: torch.device,
    batch_size: int = 8,
) -> tuple[list[float], list[np.ndarray], list[int], list[np.ndarray | None]]:
    """在指定数据集上执行纯前向推理并收集原始 ``(pred_score, anomaly_map)``。"""

    model.eval()
    loader = DataLoader(dataset, batch_size=max(1, batch_size), shuffle=False, num_workers=0)
    raw_scores: list[float] = []
    raw_maps: list[np.ndarray] = []
    labels: list[int] = []
    masks: list[np.ndarray | None] = []

    sample_offset = 0
    for batch in loader:
        images = batch["image"].to(device=device, dtype=torch.float32)
        with anomaly_inference_precision(device.type):
            output = model(images)
        pred_score = output.pred_score.detach().float().cpu().reshape(-1)
        anomaly_map = output.anomaly_map.detach().float().cpu()
        if anomaly_map.ndim == 4 and anomaly_map.shape[1] == 1:
            anomaly_map = anomaly_map[:, 0]
        elif anomaly_map.ndim == 2:
            anomaly_map = anomaly_map.unsqueeze(0)

        batch_len = int(images.shape[0])
        batch_masks = batch.get("mask")
        for i in range(batch_len):
            item: AnomalySampleItem = dataset.samples[sample_offset + i]
            raw_scores.append(float(pred_score[i].item()))
            raw_maps.append(anomaly_map[i].numpy().astype(np.float32, copy=False))
            labels.append(1 if item.is_anomaly else 0)
            if item.mask_path is not None and item.mask_path.is_file():
                if isinstance(batch_masks, torch.Tensor) and i < int(batch_masks.shape[0]):
                    target_h, target_w = int(anomaly_map[i].shape[-2]), int(anomaly_map[i].shape[-1])
                    mask_tensor = batch_masks[i].detach().float().cpu()
                    if mask_tensor.ndim == 3:
                        mask_tensor = mask_tensor[0]
                    if tuple(mask_tensor.shape[-2:]) != (target_h, target_w):
                        mask_tensor = torch.nn.functional.interpolate(
                            mask_tensor.unsqueeze(0).unsqueeze(0),
                            size=(target_h, target_w),
                            mode="nearest",
                        )[0, 0]
                    masks.append((mask_tensor.numpy() > 0.5).astype(np.uint8))
                else:
                    masks.append(load_binary_mask(item.mask_path, target_hw=anomaly_map[i].shape))
            else:
                masks.append(None)
        sample_offset += batch_len

    return raw_scores, raw_maps, labels, masks


@torch.no_grad()
def _predict_tiled_samples_raw(
    model: nn.Module,
    samples: tuple[AnomalySampleItem, ...],
    *,
    input_spec: ModelInputSpec,
    tiling: AnomalyTilingConfig,
    device: torch.device,
    batch_size: int = 8,
) -> tuple[list[float], list[np.ndarray], list[int], list[np.ndarray | None]]:
    """对高分辨率验证集逐图执行外部滑窗前向与羽化拼接，以与部署期一致的整图尺度完成标定。"""

    from backend.service.application.runtime.anomaly.tiling import (
        predict_tiled_image_raw,
    )

    model.eval()

    def _torch_batch_predictor(batch_nchw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        tensor = torch.from_numpy(batch_nchw).to(device=device, dtype=torch.float32)
        with anomaly_inference_precision(device.type):
            output = model(tensor)
        scores = output.pred_score.detach().float().cpu().numpy().reshape(-1)
        amap = output.anomaly_map.detach().float().cpu().numpy()
        if amap.ndim == 2:
            amap = amap[None, None, :, :]
        elif amap.ndim == 3:
            amap = amap[:, None, :, :]
        return scores, amap

    raw_scores: list[float] = []
    raw_maps: list[np.ndarray] = []
    labels: list[int] = []
    masks: list[np.ndarray | None] = []
    for item in samples:
        rgb = load_rgb_image(item.image_path)
        orig_h, orig_w = rgb.shape[:2]
        raw_score, stitched_map = predict_tiled_image_raw(
            rgb,
            predictor_fn=_torch_batch_predictor,
            input_spec=input_spec,
            tiling=tiling,
            tile_batch_size=max(1, int(batch_size)),
        )
        raw_scores.append(float(raw_score))
        raw_maps.append(stitched_map)
        labels.append(1 if item.is_anomaly else 0)
        if item.mask_path is not None and item.mask_path.is_file():
            masks.append(load_binary_mask(item.mask_path, target_hw=(orig_h, orig_w)))
        else:
            masks.append(None)

    return raw_scores, raw_maps, labels, masks


def _patchcore_score_fraction(samples: tuple[AnomalySampleItem, ...]) -> float:
    """按标定缺陷的典型面积选取高响应区域，给边界和不规则形状预留一半面积。"""
    areas = []
    for sample in samples:
        if sample.is_anomaly and sample.mask_path is not None and sample.mask_path.is_file():
            mask = load_binary_mask(sample.mask_path)
            area = float(np.count_nonzero(mask)) / mask.size
            if area > 0:
                areas.append(area)
    if not areas:
        return 0.0
    # 常见的大面积异常可能掩盖少数细小缺陷。若标定集包含小于最小
    # 评分窗口两倍的异常，保留峰值，避免空间均值把小缺陷与周围背景混合。
    if min(areas) < 0.005:
        return 0.0
    fraction = float(np.median(areas)) * 0.5
    return next((scale for scale in (0.02, 0.01, 0.005, 0.0025) if fraction >= scale), 0.0)


def _relative_score_gap(scores: list[float], labels: list[int]) -> float:
    """按两侧边界的中点归一化间隔，比较不同特征空间的分离程度。"""
    values = np.asarray(scores, dtype=np.float64)
    truth = np.asarray(labels, dtype=bool)
    if not np.isfinite(values).all() or min(truth.sum(), (~truth).sum()) < 3:
        return -math.inf
    low = float(values[truth].min())
    high = float(values[~truth].max())
    return (low - high) / max((low + high) / 2, 1e-12)


def _background_votes(images: torch.Tensor) -> np.ndarray:
    """从 ImageNet 标准化的正常图投票，仅统计与边界相连、颜色一致的平坦区域。"""
    import cv2

    # 按最浅层特征步幅聚合。相对边界中位色的均方差同时反映颜色差与局部纹理。
    edge = torch.cat((images[:, :, 0], images[:, :, -1], images[:, :, :, 0], images[:, :, :, -1]), dim=2)
    delta = images - edge.median(dim=2).values[:, :, None, None]
    energy = (delta * images.new_tensor([0.229, 0.224, 0.225])[None, :, None, None]).square().mean(1, keepdim=True)
    flat = torch.nn.functional.avg_pool2d(energy, 8, ceil_mode=True) < 0.05 ** 2
    votes = np.zeros(flat.shape[-2:], dtype=np.int32)
    for candidate in flat[:, 0].to(torch.uint8).cpu().numpy():
        _, labels = cv2.connectedComponents(candidate, connectivity=8)
        boundary = np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))
        background = np.isin(labels, boundary[boundary != 0])
        # 全幅纹理、空画面或仅有少量平坦边缘时不推断工件范围。
        if 0.05 <= background.mean() <= 0.90:
            votes += background
    return votes


def _spatial_weight(votes: np.ndarray, count: int) -> torch.Tensor:
    """仅降低稳定外部背景的响应，保留边界过渡和至少一半的异常信号。"""
    stable = (votes >= count * 0.95) & (count >= 3)
    support = torch.from_numpy(stable.astype(np.float32))[None, None]
    return 1.0 - 0.5 * torch.nn.functional.avg_pool2d(support, 5, 1, 2, count_include_pad=False)


def _fit_patchcore(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    device: torch.device,
    coreset_sampling_ratio: float,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> dict[str, Any]:
    """执行 PatchCore 单次正常特征提取与贪心核心集下采样。"""

    model.train()
    model.feature_extractor.eval()
    model.embedding_store = []

    total_batches = max(1, len(train_loader))
    # 标准训练加载器按顺序遍历固定尺寸样本。直接填充主机缓冲区，
    # 避免高分辨率建库结束时 vstack 再分配一份完整特征。
    feature_buffer = None
    votes = None
    seen = 0
    offset = 0
    with torch.no_grad():
        for step_idx, batch in enumerate(train_loader):
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            images = batch["image"].to(device=device, dtype=torch.float32)
            if hasattr(model, "spatial_weight"):
                batch_votes = _background_votes(batch["image"])
                votes = batch_votes if votes is None else votes + batch_votes
                seen += len(images)
            model(images)
            chunk = model.embedding_store.pop()
            if feature_buffer is None:
                rows = len(train_loader.dataset) * (chunk.shape[0] // images.shape[0])
                feature_buffer = chunk.new_empty((rows, chunk.shape[1]))
            feature_buffer[offset:offset + len(chunk)].copy_(chunk)
            offset += len(chunk)
            if progress_cb:
                progress_cb(
                    "extracting_features",
                    10.0 + 55.0 * (step_idx + 1) / total_batches,
                    {"step": step_idx + 1, "total_steps": total_batches},
                )

        if progress_cb:
            progress_cb("subsampling_coreset", 70.0, {"coreset_sampling_ratio": coreset_sampling_ratio})
        def on_selection(completed: int, total: int) -> None:
            """大图建库可能耗时数分钟，按批检查取消并上报实际选点进度。"""
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            if progress_cb:
                progress_cb("subsampling_coreset", 70 + 10 * completed / total, {
                    "coreset_selected": completed, "coreset_total": total,
                })

        if feature_buffer is not None:
            model.embedding_store.append(feature_buffer[:offset])
        model.subsample_embedding(
            sampling_ratio=float(coreset_sampling_ratio),
            progress=on_selection if progress_cb or cancel_check else None,
        )

    if votes is not None and feature_buffer is not None and model.training_grid is not None:
        # 均匀抽取训练图估计各位置正常距离。使用次近邻，避免入选核心集的训练特征自匹配为零。
        h, w = model.training_grid
        features = feature_buffer[:offset].view(seen, h * w, -1)
        indices = np.linspace(0, seen - 1, min(seen, 32), dtype=int)
        expected = torch.zeros((1, 1, h, w), device=device)
        if seen >= 3 and model.memory_bank.shape[0] > 1:
            with torch.no_grad(), anomaly_inference_precision(device.type):
                for index in indices:
                    if cancel_check and cancel_check():
                        raise InterruptedError("训练任务已被用户终止")
                    distances, _ = model.nearest_neighbors(features[index].to(device), 2)
                    expected.add_(distances[:, 1].reshape(1, 1, h, w))
                expected = torch.nn.functional.avg_pool2d(
                    expected / len(indices), 3, 1, 1, count_include_pad=False,
                )
        weight = torch.nn.functional.interpolate(_spatial_weight(votes, seen), size=(h, w), mode="bilinear")
        model.spatial_weight = torch.cat([weight.to(device), expected], dim=1)
    memory_bank_rows = int(model.memory_bank.shape[0])
    return {
        "epochs_completed": 1,
        "memory_bank_size": memory_bank_rows,
        "background_fraction": float((votes >= seen * 0.95).mean()) if votes is not None and seen >= 3 else 0.0,
        "score_fraction": model.score_fraction,
        "coreset_sampling_ratio": float(coreset_sampling_ratio),
    }


def _fit_mh_patchcore(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    device: torch.device,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> dict[str, Any]:
    """执行 MH-PatchCore 三阶段流式拟合（Pass 1 PCA → Pass 2 协方差白化 → Pass 3 有界记忆库）。"""

    model.train()
    model.feature_extractor.eval()
    total_batches = max(1, len(train_loader))

    with torch.no_grad():
        # Pass 1: Streaming PCA
        for step_idx, batch in enumerate(train_loader):
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            embeddings = model(batch["image"].to(device=device, dtype=torch.float32))
            model.pca.update(embeddings)
            if progress_cb:
                progress_cb(
                    "mh_patchcore_pca",
                    10.0 + 20.0 * (step_idx + 1) / total_batches,
                    {"pass": 1, "step": step_idx + 1, "total_steps": total_batches},
                )
        model.pca.finalize()

        # Pass 2: Covariance Whitening
        for step_idx, batch in enumerate(train_loader):
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            embeddings = model(batch["image"].to(device=device, dtype=torch.float32))
            projected = model.pca(embeddings)
            model.covariance.update(projected)
            if progress_cb:
                progress_cb(
                    "mh_patchcore_covariance",
                    30.0 + 20.0 * (step_idx + 1) / total_batches,
                    {"pass": 2, "step": step_idx + 1, "total_steps": total_batches},
                )
        model.covariance.finalize()

        # Pass 3: MergeReduce Memory Bank
        for step_idx, batch in enumerate(train_loader):
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            embeddings = model(batch["image"].to(device=device, dtype=torch.float32))
            whitened = model.covariance(model.pca(embeddings))
            model.memory_bank.update(whitened)
            if progress_cb:
                progress_cb(
                    "mh_patchcore_memory_bank",
                    50.0 + 25.0 * (step_idx + 1) / total_batches,
                    {"pass": 3, "step": step_idx + 1, "total_steps": total_batches},
                )
        model.memory_bank.finalize()

    return {
        "epochs_completed": 3,
        "pca_components": int(model.pca.num_components.item()),
        "memory_bank_size": int(model.memory_bank.bank.shape[0]),
    }


def _build_imagenette_penalty_loader(
    *,
    image_size_hw: tuple[int, int],
    archive_path: Path | None,
    cache_dir: Path | None,
    pretrained_root: Path | None,
) -> tuple[DataLoader[Any] | None, str | None]:
    """准备 EfficientAd 本地 ``imagenette2.tgz`` penalty 数据集；缺失时返回降级告警。"""

    resolved_archive = archive_path
    if resolved_archive is None:
        base_dir = pretrained_root or (Path("data/files") / ANOMALY_PRETRAINED_CATALOG_ROOT)
        candidate = (base_dir / EFFICIENT_AD_IMAGENETTE_ARCHIVE_REL).resolve()
        if candidate.is_file():
            resolved_archive = candidate

    resolved_dir = cache_dir
    if resolved_dir is None and resolved_archive is not None:
        resolved_dir = resolved_archive.parent / "_extracted_imagenette2"

    if resolved_dir is None or not resolved_dir.is_dir() or not any(resolved_dir.iterdir()):
        if resolved_archive is None or not resolved_archive.is_file():
            return (
                None,
                "未检测到本地 imagenette2.tgz，EfficientAd 已自动以 use_penalty_dataset=False 降级训练。",
            )
        assert resolved_dir is not None
        _extract_tar_safely(resolved_archive, resolved_dir)

    if (resolved_dir / "imagenette2" / "train").is_dir():
        folder_root = resolved_dir / "imagenette2" / "train"
    elif (resolved_dir / "train").is_dir():
        folder_root = resolved_dir / "train"
    else:
        folder_root = resolved_dir

    transform = tv_transforms.Compose(
        [
            tv_transforms.Resize((image_size_hw[0] * 2, image_size_hw[1] * 2)),
            tv_transforms.RandomGrayscale(p=0.3),
            tv_transforms.CenterCrop((image_size_hw[0], image_size_hw[1])),
            tv_transforms.ToImage(),
            tv_transforms.ToDtype(torch.float32, scale=True),
        ]
    )
    dataset = ImageFolder(folder_root, transform=transform)
    loader = DataLoader(dataset, batch_size=1, shuffle=True, num_workers=0, pin_memory=False)
    return loader, None


@torch.no_grad()
def _compute_efficient_ad_teacher_stats(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    device: torch.device,
) -> dict[str, torch.Tensor]:
    """统计 EfficientAd 冻结教师网络在训练集上的逐通道均值与标准差。"""

    model.teacher.eval()
    count: torch.Tensor | None = None
    channel_sum: torch.Tensor | None = None
    channel_sum_sq: torch.Tensor | None = None

    for batch in train_loader:
        y = model.teacher(batch["image"].to(device=device, dtype=torch.float32))
        if count is None:
            num_channels = y.shape[1]
            count = torch.zeros((num_channels,), dtype=torch.int64, device=y.device)
            channel_sum = torch.zeros((num_channels,), dtype=torch.float64, device=y.device)
            channel_sum_sq = torch.zeros((num_channels,), dtype=torch.float64, device=y.device)
        assert channel_sum is not None and channel_sum_sq is not None
        count += y[:, 0].numel()
        channel_sum += torch.sum(y.double(), dim=[0, 2, 3])
        channel_sum_sq += torch.sum(y.double() ** 2, dim=[0, 2, 3])

    if count is None or channel_sum is None or channel_sum_sq is None:
        raise InvalidRequestError("无法计算 EfficientAd 教师网络统计量：训练集为空")

    mean = channel_sum / count
    var = torch.clamp((channel_sum_sq / count) - mean**2, min=1e-12)
    std = torch.sqrt(var).clamp_min(1e-6)
    return {
        "mean": mean.float()[None, :, None, None],
        "std": std.float()[None, :, None, None],
    }


@torch.no_grad()
def _compute_efficient_ad_quantiles(
    model: nn.Module,
    val_loader: DataLoader[dict[str, Any]],
    fallback_train_loader: DataLoader[dict[str, Any]],
    *,
    device: torch.device,
) -> tuple[dict[str, torch.Tensor], bool]:
    """计算 EfficientAd 特征图分位数；若验证集无正常样本则回退至训练集正常样本。"""

    from backend.service.application.models.anomalib_core.models.image.efficient_ad.torch_model import (
        reduce_tensor_elems,
    )

    model.eval()
    maps_st: list[torch.Tensor] = []
    maps_ae: list[torch.Tensor] = []

    def _collect(loader: DataLoader[dict[str, Any]]) -> None:
        for batch in loader:
            images = batch["image"]
            labels = batch["label"]
            for img, lbl in zip(images, labels, strict=True):
                if int(lbl) == 0:
                    with anomaly_inference_precision(device.type):
                        map_st, map_ae = model.get_maps(
                            img.unsqueeze(0).to(device=device, dtype=torch.float32),
                            normalize=False,
                        )
                    maps_st.append(map_st.detach().cpu())
                    maps_ae.append(map_ae.detach().cpu())

    _collect(val_loader)
    used_fallback = False
    if not maps_st:
        used_fallback = True
        _collect(fallback_train_loader)
    if not maps_st:
        raise InvalidRequestError("EfficientAd 分位数统计失败：验证集与训练集均无正常样本")

    flat_st = reduce_tensor_elems(torch.cat(maps_st)).float()
    flat_ae = reduce_tensor_elems(torch.cat(maps_ae)).float()
    return (
        {
            "qa_st": torch.quantile(flat_st, q=0.9).to(device),
            "qb_st": torch.quantile(flat_st, q=0.995).to(device),
            "qa_ae": torch.quantile(flat_ae, q=0.9).to(device),
            "qb_ae": torch.quantile(flat_ae, q=0.995).to(device),
        },
        used_fallback,
    )


def _fit_efficient_ad(
    model: nn.Module,
    train_dataset: AnomalyTorchDataset,
    val_dataset: AnomalyTorchDataset,
    *,
    config: AnomalyTrainingConfig,
    input_spec: ModelInputSpec,
    device: torch.device,
    pretrained_root: Path | None,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> tuple[dict[str, Any], list[str]]:
    """执行 EfficientAd 离线师生蒸馏与自编码器训练（强制 ``batch_size=1``）。"""

    warnings: list[str] = []
    train_loader = DataLoader(train_dataset, batch_size=1, shuffle=True, num_workers=0)
    val_loader = DataLoader(val_dataset, batch_size=1, shuffle=False, num_workers=0)

    stats = _compute_efficient_ad_teacher_stats(model, train_loader, device=device)
    model.mean_std.update({k: nn.Parameter(v.to(device), requires_grad=False) for k, v in stats.items()})

    penalty_loader: DataLoader[Any] | None = None
    penalty_iter = None
    if config.use_penalty_dataset:
        penalty_loader, warn = _build_imagenette_penalty_loader(
            image_size_hw=input_spec.spatial_size.hw,
            archive_path=config.imagenette_archive_path,
            cache_dir=config.imagenette_cache_dir,
            pretrained_root=pretrained_root,
        )
        if warn:
            warnings.append(warn)
        elif penalty_loader is not None:
            penalty_iter = iter(penalty_loader)

    lr = float(config.learning_rate) if config.learning_rate is not None else 1e-4
    wd = float(config.weight_decay) if config.weight_decay is not None else 1e-5
    epochs = max(1, int(config.max_epochs))
    total_steps = max(1, epochs * len(train_loader))

    optimizer = torch.optim.Adam(
        list(model.student.parameters()) + list(model.ae.parameters()),
        lr=lr,
        weight_decay=wd,
    )
    scheduler = torch.optim.lr_scheduler.StepLR(
        optimizer,
        step_size=max(1, int(0.95 * total_steps)),
        gamma=0.1,
    )

    model.train()
    model.teacher.eval()
    epoch_losses: list[float] = []
    step_counter = 0

    for epoch in range(epochs):
        running_loss = 0.0
        for batch in train_loader:
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            images = batch["image"].to(device=device, dtype=torch.float32)
            batch_imagenet: torch.Tensor | None = None
            if penalty_loader is not None and penalty_iter is not None:
                try:
                    batch_imagenet = next(penalty_iter)[0].to(device=device, dtype=torch.float32)
                except StopIteration:
                    penalty_iter = iter(penalty_loader)
                    batch_imagenet = next(penalty_iter)[0].to(device=device, dtype=torch.float32)

            optimizer.zero_grad(set_to_none=True)
            loss_st, loss_ae, loss_stae = model(batch=images, batch_imagenet=batch_imagenet)
            loss = loss_st + loss_ae + loss_stae
            loss.backward()
            optimizer.step()
            running_loss += float(loss.item())
            step_counter += 1

        # EfficientAd.configure_optimizers 返回 StepLR，Lightning 默认在轮末调用一次。
        scheduler.step()
        avg_loss = running_loss / max(1, len(train_loader))
        epoch_losses.append(avg_loss)
        if progress_cb:
            progress_cb(
                "training",
                10.0 + 60.0 * (epoch + 1) / epochs,
                {"epoch": epoch + 1, "max_epochs": epochs, "train_loss": avg_loss},
            )

    quantiles, used_fallback = _compute_efficient_ad_quantiles(
        model,
        val_loader,
        train_loader,
        device=device,
    )
    model.quantiles.update({k: nn.Parameter(v.to(device), requires_grad=False) for k, v in quantiles.items()})
    if used_fallback:
        warnings.append("验证集不含正常样本，EfficientAd 已自动回退至训练集正常样本统计归一化分位数。")

    return (
        {
            "epochs_completed": epochs,
            "total_steps": step_counter,
            "final_train_loss": epoch_losses[-1] if epoch_losses else None,
            "epoch_losses": epoch_losses,
            "penalty_dataset_active": penalty_loader is not None,
        },
        warnings,
    )


def _fit_supersimplenet(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    config: AnomalyTrainingConfig,
    device: torch.device,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> dict[str, Any]:
    """执行 SuperSimpleNet 离线训练（兼容 ``unsupervised`` 与 ``supervised`` 双模式）。"""

    from backend.service.application.models.anomalib_core.models.image.supersimplenet.loss import (
        SSNLoss,
    )

    supervised = config.training_mode == "supervised"
    grad_clip = 1.0 if supervised else 0.0
    epochs = max(1, int(config.max_epochs))
    base_lr = float(config.learning_rate) if config.learning_rate is not None else 2e-4
    adaptor_lr = base_lr * 0.5
    wd = float(config.weight_decay) if config.weight_decay is not None else 1e-5

    criterion = SSNLoss()
    optimizer = torch.optim.AdamW(
        [
            {"params": model.adaptor.parameters(), "lr": adaptor_lr},
            {"params": model.segdec.parameters(), "lr": base_lr, "weight_decay": wd},
        ]
    )
    m1 = max(1, int(epochs * 0.8))
    m2 = max(m1 + 1, int(epochs * 0.9))
    scheduler = torch.optim.lr_scheduler.MultiStepLR(optimizer, milestones=[m1, m2], gamma=0.4)

    model.train()
    model.feature_extractor.eval()
    use_amp, amp_dtype, scaler = _resolve_cuda_amp_config(
        device,
        prefer_fp16=True,
        allow_fp16=True,
    )
    trainable_params = list(model.adaptor.parameters()) + list(model.segdec.parameters())
    epoch_losses: list[float] = []
    step_counter = 0

    for epoch in range(epochs):
        running_loss = 0.0
        for batch in train_loader:
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            images = batch["image"].to(device=device, dtype=torch.float32)
            labels = batch["label"].to(device=device, dtype=torch.float32)
            masks = batch["mask"].to(device=device, dtype=torch.float32) if supervised else None

            optimizer.zero_grad(set_to_none=True)
            amp_ctx = (
                torch.amp.autocast(device_type="cuda", dtype=amp_dtype)
                if use_amp
                else nullcontext()
            )
            with amp_ctx:
                pred_map, pred_score, target_mask, target_label = model(
                    images=images,
                    masks=masks,
                    labels=labels,
                )
            loss = criterion(
                pred_map=pred_map.float(),
                pred_score=pred_score.float(),
                target_mask=target_mask.float(),
                target_label=target_label.float(),
            )
            if scaler is not None:
                scaler.scale(loss).backward()
                if grad_clip > 0.0:
                    scaler.unscale_(optimizer)
                    nn.utils.clip_grad_norm_(trainable_params, max_norm=grad_clip)
                scaler.step(optimizer)
                scaler.update()
            else:
                loss.backward()
                if grad_clip > 0.0:
                    nn.utils.clip_grad_norm_(trainable_params, max_norm=grad_clip)
                optimizer.step()
            running_loss += float(loss.item())
            step_counter += 1

        scheduler.step()
        avg_loss = running_loss / max(1, len(train_loader))
        epoch_losses.append(avg_loss)
        if progress_cb:
            progress_cb(
                "training",
                10.0 + 65.0 * (epoch + 1) / epochs,
                {"epoch": epoch + 1, "max_epochs": epochs, "train_loss": avg_loss},
            )

    return {
        "epochs_completed": epochs,
        "total_steps": step_counter,
        "final_train_loss": epoch_losses[-1] if epoch_losses else None,
        "epoch_losses": epoch_losses,
        "supervised": supervised,
    }


def _transformer_amp(device: torch.device, precision: str) -> TrainingAmpRuntime:
    """按目标显卡核对原生 BF16 能力，自动模式不使用 FP16 或模拟 BF16。"""
    if precision not in ("auto", "fp32", "bf16"):
        raise InvalidRequestError("异常重建训练精度必须为 auto、fp32 或 bf16")
    context = torch.cuda.device(device) if device.type == "cuda" else nullcontext()
    with context:
        supported = (
            precision != "fp32" and device.type == "cuda"
            and torch.cuda.is_bf16_supported(including_emulation=False)
        )
        if precision == "bf16" and not supported:
            raise InvalidRequestError("所选设备不支持原生 BF16，请选择自动或 FP32")
        return resolve_training_amp_runtime(
            torch_module=torch, device_name=str(device),
            requested_precision="bf16" if supported else "fp32", extra_options=None,
        )


def _fit_dinomaly(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    amp: TrainingAmpRuntime,
    config: AnomalyTrainingConfig,
    device: torch.device,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> dict[str, Any]:
    """执行 Dinomaly 离线训练（冻结 DINOv2-reg4 编码器，仅训练 Bottleneck 与 Decoder）。"""

    from backend.service.application.models.anomalib_core.models.image.dinomaly.components import (
        StableAdamW,
        WarmCosineScheduler,
    )

    epochs = max(1, int(config.max_epochs))
    total_steps = max(1, epochs * len(train_loader))
    base_lr = float(config.learning_rate) if config.learning_rate is not None else 2e-3
    wd = float(config.weight_decay) if config.weight_decay is not None else 1e-4

    trainable_params = [p for p in model.parameters() if p.requires_grad]
    optimizer = StableAdamW(
        [{"params": trainable_params}],
        lr=base_lr,
        betas=(0.9, 0.999),
        weight_decay=wd,
        amsgrad=True,
        # Dinomaly 原始训练配置为 1e-8，INP-Former 单独使用 1e-10。
        eps=1e-8,
    )
    scheduler = WarmCosineScheduler(
        optimizer,
        base_value=base_lr,
        final_value=base_lr * 0.1,
        total_iters=total_steps,
        # 极短训练允许跳过预热，避免唯一一次更新使用零学习率。
        warmup_iters=min(100, total_steps // 4),
    )

    model.train()
    model.encoder.eval()
    autocast = build_training_autocast_context(torch_module=torch, device_name=str(device), runtime=amp)
    epoch_losses: list[float] = []
    global_step = 0

    for epoch in range(epochs):
        running_loss = 0.0
        for batch in train_loader:
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            images = batch["image"].to(device=device, dtype=torch.float32)
            optimizer.zero_grad(set_to_none=True)
            with autocast():
                loss = model(images, global_step=global_step)
            loss_fp32 = loss.float()
            loss_fp32.backward()
            nn.utils.clip_grad_norm_(trainable_params, max_norm=0.1)
            optimizer.step()
            scheduler.step()
            running_loss += float(loss_fp32.item())
            global_step += 1

        avg_loss = running_loss / max(1, len(train_loader))
        epoch_losses.append(avg_loss)
        if progress_cb:
            progress_cb(
                "training",
                10.0 + 65.0 * (epoch + 1) / epochs,
                {"epoch": epoch + 1, "max_epochs": epochs, "train_loss": avg_loss},
            )

    return {
        "epochs_completed": epochs,
        "total_steps": global_step,
        "final_train_loss": epoch_losses[-1] if epoch_losses else None,
        "epoch_losses": epoch_losses,
        "use_context_recentering": bool(config.use_context_recentering),
    }


def _inp_former_trainable_groups(model: nn.Module) -> tuple[nn.Module, ...]:
    """按上游训练器的顺序初始化和优化，避免梯度范数归约顺序变化。"""
    return model.bottleneck, model.decoder, model.aggregation, model.prototype_token


def _fit_inp_former(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    amp: TrainingAmpRuntime,
    config: AnomalyTrainingConfig,
    device: torch.device,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> dict[str, Any]:
    """执行 INP-Former 离线训练（冻结 DINOv2-reg4，仅训练 INP 原型提取器、Bottleneck 与 Decoder）。"""

    from backend.service.application.models.anomalib_core.models.image.dinomaly.components import (
        StableAdamW,
        WarmCosineScheduler,
    )

    epochs = max(1, int(config.max_epochs))
    total_steps = max(1, epochs * len(train_loader))
    base_lr = float(config.learning_rate) if config.learning_rate is not None else 1e-3
    wd = float(config.weight_decay) if config.weight_decay is not None else 1e-4

    groups = nn.ModuleList(_inp_former_trainable_groups(model))
    trainable_params = [p for p in groups.parameters() if p.requires_grad]
    optimizer = StableAdamW(
        [{"params": trainable_params}],
        lr=base_lr,
        betas=(0.9, 0.999),
        weight_decay=wd,
        amsgrad=True,
        eps=1e-10,
    )
    scheduler = WarmCosineScheduler(
        optimizer,
        base_value=base_lr,
        final_value=base_lr * 0.1,
        total_iters=total_steps,
        warmup_iters=min(100, total_steps // 4),
    )

    model.train()
    model.encoder.eval()
    autocast = build_training_autocast_context(torch_module=torch, device_name=str(device), runtime=amp)
    epoch_losses: list[float] = []
    global_step = 0

    for epoch in range(epochs):
        running_loss = 0.0
        for batch in train_loader:
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            images = batch["image"].to(device=device, dtype=torch.float32)
            optimizer.zero_grad(set_to_none=True)
            with autocast():
                loss = model(images)
            loss_fp32 = loss.float()
            loss_fp32.backward()
            nn.utils.clip_grad_norm_(trainable_params, max_norm=0.1)
            optimizer.step()
            scheduler.step()
            running_loss += float(loss_fp32.item())
            global_step += 1

        avg_loss = running_loss / max(1, len(train_loader))
        epoch_losses.append(avg_loss)
        if progress_cb:
            progress_cb(
                "training",
                10.0 + 65.0 * (epoch + 1) / epochs,
                {"epoch": epoch + 1, "max_epochs": epochs, "train_loss": avg_loss},
            )

    return {
        "epochs_completed": epochs,
        "total_steps": global_step,
        "final_train_loss": epoch_losses[-1] if epoch_losses else None,
        "epoch_losses": epoch_losses,
        "inp_num": int(config.inp_num),
    }


def _fit_fre(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    config: AnomalyTrainingConfig,
    device: torch.device,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> dict[str, Any]:
    """执行 FRE 浅层绑定线性自编码器训练（冻结骨干单次提取特征缓存，CPU / CUDA 均极速运行）。"""

    epochs = max(1, int(config.max_epochs))
    base_lr = float(config.learning_rate) if config.learning_rate is not None else 1e-3
    optimizer = torch.optim.Adam(model.fre_model.parameters(), lr=base_lr)
    loss_fn = nn.MSELoss()

    model.train()
    model.feature_extractor.eval()
    epoch_losses: list[float] = []
    step_counter = 0

    # 当冻结骨干特征矩阵可安全放入内存（<= 512 MiB）时，仅单次无梯度提取并复用，避免纯 CPU 多轮重复前向 ResNet-50
    dataset_len = len(train_loader.dataset) if hasattr(train_loader.dataset, "__len__") else 0
    estimated_cache_bytes = dataset_len * int(model.input_dim) * 4
    use_feature_cache = 0 < estimated_cache_bytes <= 512 * 1024 * 1024

    if use_feature_cache:
        cached_chunks: list[torch.Tensor] = []
        with torch.no_grad():
            for batch in train_loader:
                if cancel_check and cancel_check():
                    raise InterruptedError("训练任务已被用户终止")
                images = batch["image"].to(device=device, dtype=torch.float32)
                features_in = model.feature_extractor(images)[model.layer]
                if model.pooling_kernel_size > 1:
                    features_in = torch.nn.functional.avg_pool2d(
                        input=features_in,
                        kernel_size=model.pooling_kernel_size,
                    )
                cached_chunks.append(features_in.flatten(1).detach().cpu())
        cached_features = torch.cat(cached_chunks, dim=0)
        num_samples = int(cached_features.shape[0])
        batch_size = max(1, int(train_loader.batch_size or 16))

        for epoch in range(epochs):
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            perm = torch.randperm(num_samples)
            running_loss = 0.0
            batch_count = 0
            for start in range(0, num_samples, batch_size):
                idx = perm[start : start + batch_size]
                feat_batch = cached_features[idx].to(device=device, dtype=torch.float32)
                optimizer.zero_grad(set_to_none=True)
                feat_out = model.fre_model(feat_batch)
                loss = loss_fn(feat_batch, feat_out)
                loss.backward()
                optimizer.step()
                running_loss += float(loss.item())
                step_counter += 1
                batch_count += 1
            avg_loss = running_loss / max(1, batch_count)
            epoch_losses.append(avg_loss)
            if progress_cb:
                progress_cb(
                    "training",
                    10.0 + 65.0 * (epoch + 1) / epochs,
                    {"epoch": epoch + 1, "max_epochs": epochs, "train_loss": avg_loss},
                )
    else:
        for epoch in range(epochs):
            running_loss = 0.0
            for batch in train_loader:
                if cancel_check and cancel_check():
                    raise InterruptedError("训练任务已被用户终止")
                images = batch["image"].to(device=device, dtype=torch.float32)
                optimizer.zero_grad(set_to_none=True)
                features_in, features_out, _ = model.get_features(images)
                loss = loss_fn(features_in, features_out)
                loss.backward()
                optimizer.step()
                running_loss += float(loss.item())
                step_counter += 1

            avg_loss = running_loss / max(1, len(train_loader))
            epoch_losses.append(avg_loss)
            if progress_cb:
                progress_cb(
                    "training",
                    10.0 + 65.0 * (epoch + 1) / epochs,
                    {"epoch": epoch + 1, "max_epochs": epochs, "train_loss": avg_loss},
                )

    return {
        "epochs_completed": epochs,
        "total_steps": step_counter,
        "final_train_loss": epoch_losses[-1] if epoch_losses else None,
        "epoch_losses": epoch_losses,
        "input_dim": int(model.input_dim),
        "latent_dim": int(model.latent_dim),
        "feature_cache_used": use_feature_cache,
    }


def _fit_foundad(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    config: AnomalyTrainingConfig,
    input_spec: ModelInputSpec,
    device: torch.device,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> dict[str, Any]:
    """执行 FoundAD 少样本流形投影器训练（训练期使用 FewShotAugmentation + CutPaste）。"""

    from backend.service.application.models.anomalib_core.models.image.foundad.components.augmentation import (
        FewShotAugmentation,
    )
    from backend.service.application.models.anomalib_core.models.image.foundad.components.cutpaste import (
        CutPasteUnion,
    )

    epochs = max(1, int(config.max_epochs))
    base_lr = float(config.learning_rate) if config.learning_rate is not None else 1e-3
    wd = float(config.weight_decay) if config.weight_decay is not None else 1e-4

    optimizer = torch.optim.AdamW(
        model.projector.parameters(),
        lr=base_lr,
        weight_decay=wd,
    )
    blur_kernel = 23 if min(input_spec.spatial_size.hw) >= 384 else 11
    few_shot_aug = (
        FewShotAugmentation(blur_kernel_size=blur_kernel)
        if config.use_few_shot_augmentation
        else None
    )
    cutpaste = CutPasteUnion(color_jitter=0.5)

    model.train()
    model.encoder.eval()
    use_amp, amp_dtype, _ = _resolve_cuda_amp_config(
        device,
        prefer_fp16=False,
        allow_fp16=False,
    )
    epoch_losses: list[float] = []
    step_counter = 0

    for epoch in range(epochs):
        running_loss = 0.0
        for batch in train_loader:
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            images = batch["image"].to(device=device, dtype=torch.float32)
            base_images = few_shot_aug(images) if few_shot_aug is not None else images
            augmented = cutpaste(base_images)

            optimizer.zero_grad(set_to_none=True)
            amp_ctx = (
                torch.amp.autocast(device_type="cuda", dtype=amp_dtype)
                if use_amp
                else nullcontext()
            )
            with amp_ctx:
                loss = model(base_images, augmented_images=augmented)
            loss_fp32 = loss.float()
            loss_fp32.backward()
            optimizer.step()
            running_loss += float(loss_fp32.item())
            step_counter += 1

        avg_loss = running_loss / max(1, len(train_loader))
        epoch_losses.append(avg_loss)
        if progress_cb:
            progress_cb(
                "training",
                10.0 + 65.0 * (epoch + 1) / epochs,
                {"epoch": epoch + 1, "max_epochs": epochs, "train_loss": avg_loss},
            )

    return {
        "epochs_completed": epochs,
        "total_steps": step_counter,
        "final_train_loss": epoch_losses[-1] if epoch_losses else None,
        "epoch_losses": epoch_losses,
        "use_few_shot_augmentation": bool(config.use_few_shot_augmentation),
    }


def _fit_anomalyvfm(
    *,
    config: AnomalyTrainingConfig,
    device: torch.device,
    progress_cb: ProgressCallback | None,
) -> tuple[dict[str, Any], list[str]]:
    """执行 AnomalyVFM 零样本单遍标定准备（不更新权重，CPU 模式下记录显式慢速告警）。"""

    warnings: list[str] = []
    if device.type == "cpu":
        msg = "AnomalyVFM 当前在 CPU 上运行，单图推理较慢，建议优先使用 CUDA GPU。"
        logger.warning(msg)
        warnings.append(msg)
    if progress_cb:
        progress_cb(
            "zero_shot_ready",
            65.0,
            {"calibration_mode": config.calibration_mode, "device": str(device)},
        )
    return (
        {
            "epochs_completed": 1,
            "zero_shot": True,
            "calibration_mode": config.calibration_mode,
            "precision": config.vfm_precision,
        },
        warnings,
    )


def _resolve_glass_dtd_dir(
    *,
    config: AnomalyTrainingConfig,
    pretrained_root: Path | None,
) -> tuple[Path | None, str | None]:
    """解析并缓存解压 GLASS 本地 ``dtd-r1.0.1.tar.gz`` 纹理目录；缺失时返回降级告警。"""

    if not config.use_dtd_dataset:
        return None, None

    from backend.service.application.models.anomalib_core.models.image.glass.dtd_cache import (
        ensure_local_dtd_extracted,
    )

    resolved_archive = config.dtd_archive_path
    if resolved_archive is None:
        base_dir = pretrained_root or (Path("data/files") / ANOMALY_PRETRAINED_CATALOG_ROOT)
        candidate = (base_dir / GLASS_DTD_ARCHIVE_REL).resolve()
        if candidate.is_file():
            resolved_archive = candidate

    if resolved_archive is None or not resolved_archive.is_file():
        return (
            None,
            "未检测到本地 dtd-r1.0.1.tar.gz，GLASS 已自动降级为纯 Perlin 噪声局部合成。",
        )

    cache_root = config.dtd_cache_dir or (resolved_archive.parent / "_extracted_dtd")
    images_dir = ensure_local_dtd_extracted(resolved_archive, cache_root)
    return images_dir, None


def _fit_glass(
    model: nn.Module,
    train_loader: DataLoader[dict[str, Any]],
    *,
    config: AnomalyTrainingConfig,
    device: torch.device,
    dtd_active: bool,
    progress_cb: ProgressCallback | None,
    cancel_check: CancelCheckCallback | None,
) -> dict[str, Any]:
    """执行 GLASS 离线训练（固定 FP32，规避 BCELoss 与 GAS autograd.grad 的 FP16 数值异常）。"""

    epochs = max(1, int(config.max_epochs))
    base_lr = float(config.learning_rate) if config.learning_rate is not None else 1e-4

    disc_opt = torch.optim.AdamW(model.discriminator.parameters(), lr=base_lr * 2.0)
    proj_opt = (
        torch.optim.Adam(model.projection.parameters(), lr=base_lr, weight_decay=1e-5)
        if getattr(model, "pre_projection", 0) > 0
        else None
    )

    epoch_losses: list[float] = []
    step_counter = 0

    for epoch in range(epochs):
        if cancel_check and cancel_check():
            raise InterruptedError("训练任务已被用户终止")
        model.calculate_center(train_loader, device)
        model.train()
        model.forward_modules.eval()
        if proj_opt is not None:
            model.projection.train()
        model.discriminator.train()

        running_loss = 0.0
        for batch in train_loader:
            if cancel_check and cancel_check():
                raise InterruptedError("训练任务已被用户终止")
            images = batch["image"].to(device=device, dtype=torch.float32)
            disc_opt.zero_grad(set_to_none=True)
            if proj_opt is not None:
                proj_opt.zero_grad(set_to_none=True)

            _true_loss, _gaus_loss, _bce_loss, _focal_loss, loss = model(images)
            loss.backward()
            if proj_opt is not None:
                proj_opt.step()
            disc_opt.step()
            running_loss += float(loss.item())
            step_counter += 1

        avg_loss = running_loss / max(1, len(train_loader))
        epoch_losses.append(avg_loss)
        if progress_cb:
            progress_cb(
                "training",
                10.0 + 65.0 * (epoch + 1) / epochs,
                {"epoch": epoch + 1, "max_epochs": epochs, "train_loss": avg_loss},
            )

    return {
        "epochs_completed": epochs,
        "total_steps": step_counter,
        "final_train_loss": epoch_losses[-1] if epoch_losses else None,
        "epoch_losses": epoch_losses,
        "dtd_dataset_active": dtd_active,
        "gas_steps": int(config.glass_step),
    }


def _validation_pixel_f1(
    samples: tuple[AnomalySampleItem, ...],
    scores: list[float],
    maps: list[np.ndarray],
    processor: AnomalyPostProcessor,
) -> float:
    """在原图坐标累计像素 F1，正常图上的误报也计入分母。"""
    intersection = predicted = annotated = 0
    for sample, score, heat in zip(samples, scores, maps, strict=True):
        height, width = load_rgb_image(sample.image_path).shape[:2]
        mask = processor.postprocess(
            raw_score=score, raw_map=heat, original_height=height, original_width=width,
        ).binary_mask_orig > 0
        predicted += int(mask.sum())
        if sample.is_anomaly:
            assert sample.mask_path is not None
            truth = load_binary_mask(sample.mask_path, target_hw=(height, width)) > 0
            annotated += int(truth.sum())
            intersection += int((mask & truth).sum())
    return 2 * intersection / max(1, predicted + annotated)


def calibration_diagnostics(
    raw_scores: list[float], val_labels: list[int], raw_calibration: AnomalyRawCalibration,
    samples: tuple[AnomalySampleItem, ...], model_type: str, input_spec: ModelInputSpec,
) -> tuple[dict[str, object], list[str]]:
    """训练和重新标定共用标定摘要、样本追溯和误判提示。"""
    warnings = []
    summary = summarize_calibration(raw_scores, val_labels, raw_calibration)
    # 标定按原图顺序返回；只记录用于复核的样本标识，不保存本机绝对路径。
    if summary["normal_upper_bound"]:
        order = np.argsort(-np.asarray(raw_scores), kind="stable")
        highest = samples[int(order[0])]
        summary["normal_max_sample_id"] = highest.sample_id
        summary["normal_max_file"] = highest.image_path.name
        if len(order) > 1:
            summary["normal_second_max"] = float(raw_scores[int(order[1])])
    if model_type in {PATCHCORE_MODEL_TYPE, EFFICIENT_AD_MODEL_TYPE}:
        summary["resize_mode"] = "antialias" if input_spec.preprocess_contract_version == 2 else "linear"
    if summary["false_negatives"] or summary["false_positives"]:
        advice = (
            "正常图全部判为异常。请检查标注和正常样本覆盖范围，比较不同轮次的整图判定。"
            if summary["normal_count"] and summary["false_positives"] == summary["normal_count"]
            else "请核对异常类型和正常样本覆盖范围，使用独立测试集验收。"
        )
        warnings.append(
            f"标定集整图判定漏检 {summary['false_negatives']} 张、误报 {summary['false_positives']} 张。"
            f"{advice}"
        )

    return summary, warnings


def run_anomaly_training(
    *,
    dataset_bundle: AnomalyDatasetBundle,
    config: AnomalyTrainingConfig,
    output_dir: Path,
    pretrained_root: Path | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_check: CancelCheckCallback | None = None,
) -> AnomalyTrainingOutcome:
    """执行完整异常检测离线训练闭环：预检 → 离线建库/训练 → 验证标定 → 落盘制品。"""

    started = monotonic()
    _seed_everything(config.seed)

    # 1. 智能预检与输入契约构造
    preflight = inspect_anomaly_training_dataset(
        dataset_bundle,
        model_type=config.model_type,
        training_mode=config.training_mode,
        val_fallback_strategy=config.val_fallback_strategy,
        val_split_ratio=config.val_split_ratio,
        seed=config.seed,
        calibration_mode=config.calibration_mode,
    )
    input_spec, center_crop = resolve_anomaly_input_contract(config)
    asset = resolve_anomaly_pretrained_asset(model_type=config.model_type, model_scale=config.model_scale)
    if config.tiling is not None and center_crop is not None:
        raise InvalidRequestError("滑窗切片 tiling 与 center_crop 不能同时启用")
    weights_path = resolve_local_pretrained_weights_path(
        model_type=config.model_type,
        model_scale=config.model_scale,
        pretrained_root=pretrained_root,
        explicit_path=config.pretrained_weights_path,
    )
    device = resolve_torch_device(config.device)
    transformer_amp = (
        _transformer_amp(device, config.training_precision)
        if config.model_type in {DINOMALY_MODEL_TYPE, INP_FORMER_MODEL_TYPE}
        else None
    )

    if progress_cb:
        progress_cb("preflight_completed", 5.0, preflight.summary)

    # 2. 构建数据集并结合 AutoBatch 显存探测与首轮 OOM 降批恢复执行训练
    warnings = list(preflight.warnings)
    glass_dtd_dir: Path | None = None
    if config.model_type == GLASS_MODEL_TYPE:
        glass_dtd_dir, dtd_warn = _resolve_glass_dtd_dir(
            config=config,
            pretrained_root=pretrained_root,
        )
        if dtd_warn:
            warnings.append(dtd_warn)

    model_kwargs: dict[str, Any] = {
        "input_size": list(input_spec.spatial_size.hw),
        "num_neighbors": config.num_neighbors,
        "pca_variance_ratio": config.pca_variance_ratio,
        "covariance_shrinkage": config.covariance_shrinkage,
        "memory_bank_size": config.memory_bank_size,
        "local_coreset_size": config.local_coreset_size,
        "perlin_threshold": config.perlin_threshold,
        "use_context_recentering": config.use_context_recentering,
        "bottleneck_dropout": config.bottleneck_dropout,
        "decoder_depth": config.decoder_depth,
        "inp_num": config.inp_num,
        "remove_class_token": (
            config.remove_class_token
            if config.model_type == INP_FORMER_MODEL_TYPE
            else False
        ),
        "pooling_kernel_size": config.pooling_kernel_size,
        "latent_dim": config.latent_dim,
        "pred_depth": config.pred_depth,
        "pred_emb_dim": config.pred_emb_dim,
        "n_layer": config.n_layer,
        "top_k": config.top_k,
        "dropout": config.foundad_dropout,
        "precision": config.vfm_precision,
        "step": config.glass_step,
        "gaussian_noise_std": config.gaussian_noise_std,
        "radius_quantile": config.radius_quantile,
        "focal_loss_quantile_threshold": config.focal_loss_quantile_threshold,
        "anomaly_source_path": str(glass_dtd_dir) if glass_dtd_dir is not None else None,
    }
    train_dataset = AnomalyTorchDataset(
        preflight.train_samples,
        input_spec=input_spec,
        center_crop=center_crop,
        tiling=config.tiling,
        max_tiles_per_image=config.max_tiles_per_train_image,
    )
    if config.model_type == PATCHCORE_MODEL_TYPE:
        # 切片下整图面积与单片面积不等价，不在测试集回退上拟合额外模型参数。
        model_kwargs["spatial_support"] = config.tiling is None and config.image_scoring != "peak"
        if config.image_scoring == "local_detail":
            model_kwargs.update(image_metric="local_detail", score_fraction=0.0025)
        elif config.image_scoring == "auto":
            model_kwargs["score_fraction"] = (
                _patchcore_score_fraction(preflight.val_samples)
                if config.tiling is None and preflight.validation_split_used == "val"
                else 0.0
            )
        elif config.image_scoring != "peak":
            raise InvalidRequestError("未知的 PatchCore 整图评分方式")
    val_dataset = AnomalyTorchDataset(
        preflight.val_samples,
        input_spec=input_spec,
        center_crop=center_crop,
        tiling=config.tiling,
    )
    selection = config.checkpoint_selection
    validate_checkpoint_selection(config.model_type, selection, config.max_epochs, config.evaluation_interval)
    select_best = selection != "last"
    track_validation = (
        (transformer_amp is not None or select_best)
        and preflight.validation_split_used == "val"
        and {item.label for item in preflight.val_samples} == {"normal", "anomaly"}
    )
    if select_best:
        if not track_validation:
            raise InvalidRequestError("选择最佳权重需要独立的 val 验证集，同时包含正常和异常图片")
        other = (*dataset_bundle.train, *dataset_bundle.test)
        ids = {item.sample_id for item in other}
        paths = {item.image_path.resolve() for item in other}
        for item in preflight.val_samples:
            if item.sample_id in ids or item.image_path.resolve() in paths:
                raise InvalidRequestError("验证集与训练集或测试集存在重复样本，不能用于选择最佳权重")
            if selection == "pixel_f1" and item.is_anomaly and (
                not item.mask_path or not item.mask_path.is_file() or not np.any(load_binary_mask(item.mask_path))
            ):
                raise InvalidRequestError("按像素 F1 选择权重需要每张验证异常图都有非空区域标注")

    from backend.service.application.models.anomaly.batch_probe import (
        resolve_anomaly_training_batch_size,
    )

    oom_recovery_count = 0
    retry_max_batch = config.batch_maximum_size
    effective_batch_mode = str(
        config.batch_mode or ("fixed" if config.batch_size is not None else "auto")
    ).strip().lower()
    oom_cls = getattr(getattr(torch, "cuda", None), "OutOfMemoryError", ())
    dataset_size_for_batch = (
        max(1, len(val_dataset))
        if config.model_type == ANOMALYVFM_MODEL_TYPE
        else max(1, len(train_dataset))
    )

    def _validation_outputs() -> tuple[list[float], list[np.ndarray], list[int], list[np.ndarray | None]]:
        """中间轮验证和最终标定共用相同的预处理、切片和前向路径。"""
        if config.tiling is not None:
            return _predict_tiled_samples_raw(
                model, preflight.val_samples, input_spec=input_spec,
                tiling=config.tiling, device=device, batch_size=eval_batch_size,
            )
        return _predict_dataset_raw(model, val_dataset, device=device, batch_size=eval_batch_size)

    def _metadata(calibration: AnomalyRawCalibration) -> AnomalyArtifactMetadata:
        """选轮与交付共用输入几何、阈值和掩膜还原规则。"""
        return AnomalyArtifactMetadata(
            model_type=config.model_type,
            model_scale=asset.model_scale,
            training_mode=config.training_mode,
            input_spec=input_spec.to_payload(),
            center_crop=center_crop,
            raw_calibration=calibration,
            active_thresholds=AnomalyActiveThresholds(
                image_threshold=0.5, pixel_threshold=0.5, updated_from="training_default",
            ),
            postprocess_defaults=AnomalyPostprocessDefaults(),
            tiling=config.tiling,
        )

    def _record_validation(
        epoch: int, scores: list[float], maps: list[np.ndarray], labels: list[int],
        masks: list[np.ndarray | None],
    ) -> dict[str, float]:
        """按独立验证集选轮。同分保留首次达到该成绩的轮次。"""
        from sklearn.metrics import roc_auc_score

        nonlocal best_state, best_validation
        metrics = {"image_auroc": float(roc_auc_score(labels, scores))}
        if selection == "pixel_f1":
            calibration = calibrate_anomaly_outputs(
                raw_scores=scores, raw_maps=maps, labels=labels, pixel_masks=masks,
                normal_quantile=config.normal_quantile,
            )
            metrics["pixel_f1"] = _validation_pixel_f1(
                preflight.val_samples, scores, maps, AnomalyPostProcessor(_metadata(calibration)),
            )
        entry = {"epoch": epoch, **metrics}
        validation_history.append(entry)
        key = selection if select_best else "image_auroc"
        if best_validation is None or metrics[key] > best_validation[key]:
            best_validation = entry
            # 包含缓冲区。CPU 训练也必须复制，避免后续优化器更新覆盖已选权重。
            if select_best and epoch < config.max_epochs:
                best_state = {k: v.detach().to("cpu", copy=True) for k, v in model.state_dict().items()}
            else:
                best_state = None
        return metrics

    def _tracked_progress(stage: str, pct: float, detail: dict[str, Any]) -> None:
        nonlocal epochs_completed_in_attempt
        if stage == "training" and isinstance(detail.get("epoch"), int):
            epoch = int(detail["epoch"])
            epochs_completed_in_attempt = max(epochs_completed_in_attempt, epoch)
            if "train_loss" in detail:
                detail = {**detail, "train_metrics": {"loss": detail["train_loss"]}}
            if track_validation and epoch < config.max_epochs and epoch % max(1, config.evaluation_interval) == 0:
                # 验证 DataLoader 也会使用随机数。恢复各模块模式，保持冻结编码器为 eval。
                modes = [(module, module.training) for module in model.modules()]
                try:
                    with torch.random.fork_rng(devices=[device] if device.type == "cuda" else []):
                        if config.model_type == EFFICIENT_AD_MODEL_TYPE:
                            # 每轮的学生网络不同，选轮时也必须先计算本轮归一化分位数。
                            val_loader = DataLoader(val_dataset, batch_size=1, shuffle=False)
                            quantiles, _ = _compute_efficient_ad_quantiles(model, val_loader, val_loader, device=device)
                            model.quantiles.update({k: nn.Parameter(v, requires_grad=False) for k, v in quantiles.items()})
                        detail["validation_metrics"] = _record_validation(epoch, *_validation_outputs())
                finally:
                    for module, training in modes:
                        module.training = training
        if progress_cb:
            progress_cb(stage, pct, detail)

    while True:
        _seed_everything(config.seed)
        model, init_cfg = build_anomaly_torch_model(
            model_type=config.model_type,
            model_scale=config.model_scale,
            pretrained_weights_path=weights_path,
            pre_trained=True,
            training_mode=config.training_mode,
            model_kwargs=model_kwargs,
        )
        model = model.to(device)
        epochs_completed_in_attempt = 0
        validation_history: list[dict[str, Any]] = []
        best_validation: dict[str, Any] | None = None
        best_state: dict[str, torch.Tensor] | None = None

        batch_resolution = None
        try:
            batch_resolution = resolve_anomaly_training_batch_size(
                model_type=config.model_type,
                training_mode=config.training_mode,
                model=model,
                device=device,
                input_size_hw=input_spec.spatial_size.hw,
                dataset_size=dataset_size_for_batch,
                batch_mode=effective_batch_mode,
                requested_batch_size=config.batch_size,
                runtime_precision=transformer_amp.precision if transformer_amp else "fp32",
                target_memory_fraction=config.batch_target_memory_fraction,
                minimum_size=config.batch_minimum_size,
                maximum_size=retry_max_batch,
            )
            effective_batch_size = int(batch_resolution.batch_size)
            eval_batch_size = min(16, max(1, effective_batch_size))
            if progress_cb:
                progress_cb(
                    "batch_resolved",
                    8.0,
                    {
                        "batch_size": effective_batch_size,
                        "batch_mode": effective_batch_mode,
                        "batch_resolution_mode": batch_resolution.mode,
                        "batch_target_memory_fraction": batch_resolution.target_memory_fraction,
                        "probed_batch_sizes": list(batch_resolution.probed_batch_sizes),
                        "oom_recovery_count": oom_recovery_count,
                    },
                )
            train_loader = (
                DataLoader(
                    train_dataset,
                    batch_size=effective_batch_size,
                    shuffle=config.model_type
                    in {
                        SUPERSIMPLENET_MODEL_TYPE,
                        DINOMALY_MODEL_TYPE,
                        INP_FORMER_MODEL_TYPE,
                        FRE_MODEL_TYPE,
                        FOUNDAD_MODEL_TYPE,
                        GLASS_MODEL_TYPE,
                    },
                    num_workers=max(0, int(config.num_workers)),
                )
                if len(train_dataset) > 0
                else None
            )

            # 3. 执行模型专属离线拟合/训练
            if config.model_type == PATCHCORE_MODEL_TYPE:
                assert train_loader is not None
                fit_metrics = _fit_patchcore(
                    model,
                    train_loader,
                    device=device,
                    coreset_sampling_ratio=config.coreset_sampling_ratio,
                    progress_cb=_tracked_progress,
                    cancel_check=cancel_check,
                )
                if init_cfg["spatial_support"] and len(train_dataset) >= 3:
                    # 外部背景不足时不假设固定工件，避免全幅纹理的亮度变化触发区域评分。
                    model.relative_detail = init_cfg["relative_detail"] = fit_metrics["background_fraction"] < 0.05
            elif config.model_type == MH_PATCHCORE_MODEL_TYPE:
                assert train_loader is not None
                fit_metrics = _fit_mh_patchcore(
                    model,
                    train_loader,
                    device=device,
                    progress_cb=_tracked_progress,
                    cancel_check=cancel_check,
                )
            elif config.model_type == EFFICIENT_AD_MODEL_TYPE:
                fit_metrics, eff_warnings = _fit_efficient_ad(
                    model,
                    train_dataset,
                    val_dataset,
                    config=config,
                    input_spec=input_spec,
                    device=device,
                    pretrained_root=pretrained_root,
                    progress_cb=_tracked_progress,
                    cancel_check=cancel_check,
                )
                warnings.extend(eff_warnings)
            elif config.model_type == SUPERSIMPLENET_MODEL_TYPE:
                assert train_loader is not None
                fit_metrics = _fit_supersimplenet(
                    model,
                    train_loader,
                    config=config,
                    device=device,
                    progress_cb=_tracked_progress,
                    cancel_check=cancel_check,
                )
            elif transformer_amp is not None:
                assert train_loader is not None
                fit = _fit_dinomaly if config.model_type == DINOMALY_MODEL_TYPE else _fit_inp_former
                fit_metrics = fit(
                    model,
                    train_loader,
                    amp=transformer_amp,
                    config=config,
                    device=device,
                    progress_cb=_tracked_progress,
                    cancel_check=cancel_check,
                )
                fit_metrics["requested_precision"] = config.training_precision
                fit_metrics["training_precision"] = transformer_amp.precision
            elif config.model_type == FRE_MODEL_TYPE:
                assert train_loader is not None
                fit_metrics = _fit_fre(
                    model,
                    train_loader,
                    config=config,
                    device=device,
                    progress_cb=_tracked_progress,
                    cancel_check=cancel_check,
                )
            elif config.model_type == FOUNDAD_MODEL_TYPE:
                assert train_loader is not None
                fit_metrics = _fit_foundad(
                    model,
                    train_loader,
                    config=config,
                    input_spec=input_spec,
                    device=device,
                    progress_cb=_tracked_progress,
                    cancel_check=cancel_check,
                )
            elif config.model_type == ANOMALYVFM_MODEL_TYPE:
                fit_metrics, vfm_warnings = _fit_anomalyvfm(
                    config=config,
                    device=device,
                    progress_cb=_tracked_progress,
                )
                warnings.extend(vfm_warnings)
            elif config.model_type == GLASS_MODEL_TYPE:
                assert train_loader is not None
                fit_metrics = _fit_glass(
                    model,
                    train_loader,
                    config=config,
                    device=device,
                    dtd_active=glass_dtd_dir is not None,
                    progress_cb=_tracked_progress,
                    cancel_check=cancel_check,
                )
            else:
                raise InvalidRequestError(f"不支持的异常检测模型类型: {config.model_type}")

            # 4. 在验证集上执行离线标定（生成不可变 raw_calibration）
            if progress_cb:
                progress_cb("calibrating", 82.0, {"val_sample_count": len(preflight.val_samples)})

            if config.model_type == ANOMALYVFM_MODEL_TYPE and config.calibration_mode == "sigmoid_default":
                raw_calibration = AnomalyRawCalibration(
                    image_min=0.0,
                    image_max=1.0,
                    pixel_min=0.0,
                    pixel_max=1.0,
                    raw_image_threshold=0.5,
                    raw_pixel_threshold=0.5,
                    threshold_source="zero_shot_sigmoid_default",
                    normal_quantile=None,
                    validation_split_used="zero_shot_default",
                )
            else:
                raw_scores, raw_maps, val_labels, val_masks = _validation_outputs()
                if track_validation:
                    epoch = fit_metrics["epochs_completed"]
                    metrics = _record_validation(epoch, raw_scores, raw_maps, val_labels, val_masks)
                    assert best_validation is not None
                    fit_metrics["validation_history"] = validation_history
                    fit_metrics["best_validation"] = best_validation
                    fit_metrics["checkpoint_selection"] = selection
                    fit_metrics["checkpoint_epoch"] = best_validation["epoch"] if select_best else epoch
                    if progress_cb:
                        progress_cb("calibrating", 85.0, {"epoch": epoch, "validation_metrics": metrics})
                    if best_state is not None:
                        model.load_state_dict(best_state, strict=True)
                        best_state = None
                        # 最终标定和落盘必须对应同一轮权重，不能复用末轮热图。
                        raw_scores, raw_maps, val_labels, val_masks = _validation_outputs()
                if (config.model_type == PATCHCORE_MODEL_TYPE and config.image_scoring == "auto"
                        and config.tiling is None
                        and preflight.validation_split_used == "val"):
                    gap = _relative_score_gap(raw_scores, val_labels)
                    # 在独立标定集上比较细节特征和单位向量距离。样本不足、不能分离或
                    # 峰值已分离时保持原模型，避免额外检索成本和测试集泄漏。
                    if math.isfinite(gap) and (model.score_fraction or gap <= 0):
                        original_fraction = model.score_fraction
                        best_metric = model.image_metric
                        best_fraction = original_fraction
                        for metric in ("detail", "unit", "local_detail"):
                            # 局部聚合可能抹去孤立缺陷，仅在已有策略未能分离时再试。
                            if metric == "local_detail" and gap > 0:
                                break
                            if cancel_check and cancel_check():
                                raise InterruptedError("训练任务已被用户终止")
                            model.image_metric = metric
                            model.score_fraction = 0.0025 if metric == "local_detail" else original_fraction or 0.0025
                            scores, maps, _, _ = _predict_dataset_raw(
                                model, val_dataset, device=device, batch_size=eval_batch_size,
                            )
                            candidate_gap = _relative_score_gap(scores, val_labels)
                            if candidate_gap > max(gap, 0.0):
                                best_metric, best_fraction = metric, model.score_fraction
                                raw_scores, raw_maps, gap = scores, maps, candidate_gap
                        model.image_metric = init_cfg["image_metric"] = best_metric
                        model.score_fraction = init_cfg["score_fraction"] = best_fraction
                        fit_metrics.update(image_metric=best_metric, score_fraction=best_fraction)
                if (init_cfg.get("spatial_support") and fit_metrics["background_fraction"] >= 0.05
                        and preflight.validation_split_used in {"val", "train_split"}
                        and not any(val_labels) and len(raw_maps) >= 3):
                    # 只用独立正常标定图确定通道尺度。按小批次复用推理算子，避免重跑特征提取。
                    areas = np.concatenate([
                        model.area_response(torch.from_numpy(np.stack(raw_maps[i:i + 8]))[:, None]).numpy()
                        for i in range(0, len(raw_maps), 8)
                    ])
                    peak = float(areas.max())
                    if peak > 1e-6 and np.isfinite(peak):
                        gain = float(max(raw_scores)) / peak
                        model.area_gain = init_cfg["area_gain"] = gain
                        raw_scores = np.maximum(raw_scores, areas * gain).tolist()
                        fit_metrics["area_gain"] = gain
                raw_calibration = calibrate_anomaly_outputs(
                    raw_scores=raw_scores,
                    raw_maps=raw_maps,
                    labels=val_labels,
                    pixel_masks=val_masks,
                    validation_split_used=preflight.validation_split_used,
                    normal_quantile=config.normal_quantile,
                    spatial_support=bool(init_cfg.get("spatial_support")),
                    # 纯正常标定的像素分位数会天然留下高响应像素。正常图保留
                    # 连续热图用于复核，不把这些像素当作已确认缺陷交给工作流。
                    conditional_localization=(
                        config.model_type == PATCHCORE_MODEL_TYPE
                        and config.tiling is None
                        and (
                            not any(val_labels)
                            or (
                                preflight.validation_split_used == "val"
                                and any(mask is not None and np.any(mask) for mask in val_masks)
                            )
                        )
                    ),
                )

                summary, calibration_warnings = calibration_diagnostics(
                    raw_scores, val_labels, raw_calibration, preflight.val_samples, config.model_type, input_spec,
                )
                warnings.extend(calibration_warnings)
                if config.model_type == PATCHCORE_MODEL_TYPE:
                    summary["score_fraction"] = model.score_fraction
                    summary["image_metric"] = model.image_metric
                    summary["relative_detail"] = model.relative_detail
                    summary["area_gain"] = model.area_gain
                    summary["background_fraction"] = fit_metrics["background_fraction"]
                    summary["localization"] = raw_calibration.localization
                    summary["contrast_fallback"] = raw_calibration.contrast_threshold is not None
                fit_metrics["calibration_summary"] = summary

            # 5. 组装并落盘 checkpoint、metadata.json 与 training_metrics.json
            output_dir.mkdir(parents=True, exist_ok=True)
            artifact_metadata = _metadata(raw_calibration)

            is_zero_shot_ref = config.model_type == ANOMALYVFM_MODEL_TYPE
            external_rel_path = (
                f"{ANOMALY_PRETRAINED_CATALOG_ROOT}/{asset.weight_relative_path}"
                if is_zero_shot_ref
                else None
            )
            external_sha256 = compute_file_sha256(weights_path) if is_zero_shot_ref else None
            checkpoint_path = save_anomaly_torch_checkpoint(
                output_dir / "model_checkpoint.pt",
                model=model,
                model_type=config.model_type,
                model_scale=asset.model_scale,
                training_mode=config.training_mode,
                model_init_kwargs=init_cfg,
                input_spec=input_spec,
                center_crop=center_crop,
                zero_shot_reference=is_zero_shot_ref,
                external_weights_relative_path=external_rel_path,
                external_weights_sha256=external_sha256,
            )
            metadata_path = write_anomaly_artifact_metadata(
                output_dir / "metadata.json",
                artifact_metadata,
            )
            break
        except Exception as error:
            is_oom = bool(
                (oom_cls and isinstance(error, oom_cls))
                or "out of memory" in str(error).lower()
            )
            can_recover = (
                is_oom
                and effective_batch_mode == "auto"
                and bool(config.batch_recover_on_oom)
                and batch_resolution is not None
                and epochs_completed_in_attempt == 0
                and oom_recovery_count < max(0, int(config.batch_oom_max_retries))
            )
            if not can_recover:
                raise
            assert batch_resolution is not None
            next_max = max(max(1, int(config.batch_minimum_size)), int(batch_resolution.batch_size) // 2)
            if next_max >= int(batch_resolution.batch_size):
                raise InvalidRequestError(
                    "AutoBatch 在最小 batch 下仍发生 CUDA OOM",
                    details={
                        "batch_size": int(batch_resolution.batch_size),
                        "minimum_size": int(config.batch_minimum_size),
                        "oom_recovery_count": oom_recovery_count,
                    },
                ) from error
            oom_recovery_count += 1
            retry_max_batch = next_max
            error.__traceback__ = None
            warnings.append(
                f"首轮训练发生 CUDA OOM（batch_size={batch_resolution.batch_size}），"
                f"已自动降批上限至 {next_max} 并重新执行（第 {oom_recovery_count} 次恢复）。"
            )
        finally:
            # 释放训练后驻留的 CUDA 缓存块，避免连续训练或小显存设备发生显存溢出至共享内存。
            if device.type == "cuda" and torch.cuda.is_available():
                model.cpu()
            del model
            gc.collect()
            if device.type == "cuda" and torch.cuda.is_available():
                torch.cuda.empty_cache()

    assert batch_resolution is not None
    batch_resolution_payload = {
        "batch_size": int(batch_resolution.batch_size),
        "mode": batch_resolution.mode,
        "requested_mode": effective_batch_mode,
        "target_memory_fraction": float(batch_resolution.target_memory_fraction),
        "probed_batch_sizes": list(batch_resolution.probed_batch_sizes),
        "oom_recovery_count": oom_recovery_count,
    }
    fit_metrics = {
        **fit_metrics,
        "batch_size": int(batch_resolution.batch_size),
        "batch_resolution_mode": batch_resolution.mode,
        "batch_target_memory_fraction": float(batch_resolution.target_memory_fraction),
        "oom_recovery_count": oom_recovery_count,
    }

    duration_seconds = monotonic() - started
    metrics_payload: dict[str, Any] = {
        "model_type": config.model_type,
        "model_scale": asset.model_scale,
        "training_mode": config.training_mode,
        "device": str(device),
        "duration_seconds": round(duration_seconds, 4),
        "preflight": preflight.summary,
        "batch_resolution": batch_resolution_payload,
        "fit_metrics": fit_metrics,
        "raw_calibration": raw_calibration.model_dump(mode="json"),
        "active_thresholds": artifact_metadata.active_thresholds.model_dump(mode="json"),
        "tiling": config.tiling.model_dump(mode="json") if config.tiling is not None else None,
        "warnings": warnings,
    }
    metrics_path = output_dir / "training_metrics.json"
    metrics_path.write_text(
        json.dumps(metrics_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if progress_cb:
        progress_cb("completed", 100.0, {"duration_seconds": round(duration_seconds, 4)})

    return AnomalyTrainingOutcome(
        checkpoint_path=checkpoint_path,
        metadata_path=metadata_path,
        metrics_path=metrics_path,
        metadata=artifact_metadata,
        metrics=metrics_payload,
        preflight=preflight,
        duration_seconds=duration_seconds,
        warnings=tuple(warnings),
    )
