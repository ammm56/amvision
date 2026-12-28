"""异常检测训练 AutoBatch 显存占用探测与批次解析器。

与 YOLO / RF-DETR 共享 ``backend.service.application.models.training.batch_policy`` 的
``target_memory_fraction``、倍增/二分探测策略及 ``TrainingEngine`` 运行时记录语义：
- ``efficient-ad``：算法强约束单图蒸馏（``batch_size = 1``），固定返回 ``fixed-model-constraint``；
- ``supersimplenet`` / ``dinomaly``：含可训练解码器/适配层与冻结骨干，复用
  ``resolve_training_batch_size`` 并注入模型专属真实 loss 探针（含 SuperSimpleNet
  内部 ``B -> 2B`` 异常合成显存峰值）；
- ``patchcore`` / ``mh-patchcore``：仅执行冻结特征提取（无反向与优化器状态），使用
  ``select_largest_safe_batch_size`` 执行无梯度 CUDA 峰值显存探测。
"""

from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import nn

from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.training.batch_policy import (
    TrainingBatchResolution,
    resolve_training_batch_size,
    select_largest_safe_batch_size,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALYVFM_MODEL_TYPE,
    DINOMALY_MODEL_TYPE,
    EFFICIENT_AD_MODEL_TYPE,
    FOUNDAD_MODEL_TYPE,
    FRE_MODEL_TYPE,
    GLASS_MODEL_TYPE,
    INP_FORMER_MODEL_TYPE,
    MH_PATCHCORE_MODEL_TYPE,
    PATCHCORE_MODEL_TYPE,
    SUPERSIMPLENET_MODEL_TYPE,
)

_DEFAULT_FALLBACK_BATCH_BY_MODEL: dict[str, int] = {
    PATCHCORE_MODEL_TYPE: 8,
    MH_PATCHCORE_MODEL_TYPE: 8,
    EFFICIENT_AD_MODEL_TYPE: 1,
    SUPERSIMPLENET_MODEL_TYPE: 4,
    DINOMALY_MODEL_TYPE: 4,
    INP_FORMER_MODEL_TYPE: 4,
    FRE_MODEL_TYPE: 16,
    FOUNDAD_MODEL_TYPE: 4,
    ANOMALYVFM_MODEL_TYPE: 2,
    GLASS_MODEL_TYPE: 4,
}

_DEFAULT_AUTO_MAX_BATCH_BY_MODEL: dict[str, int] = {
    PATCHCORE_MODEL_TYPE: 64,
    MH_PATCHCORE_MODEL_TYPE: 32,
    EFFICIENT_AD_MODEL_TYPE: 1,
    SUPERSIMPLENET_MODEL_TYPE: 32,
    DINOMALY_MODEL_TYPE: 32,
    INP_FORMER_MODEL_TYPE: 32,
    FRE_MODEL_TYPE: 64,
    FOUNDAD_MODEL_TYPE: 32,
    ANOMALYVFM_MODEL_TYPE: 16,
    GLASS_MODEL_TYPE: 32,
}


def _record_resolution(
    *,
    resolution: TrainingBatchResolution,
    device_name: str,
) -> TrainingBatchResolution:
    """同步登记到共享 TrainingEngine 运行时上下文。"""

    from backend.service.application.models.training.training_engine import (
        record_active_training_batch_resolution,
    )

    record_active_training_batch_resolution(
        batch_size=resolution.batch_size,
        mode=resolution.mode,
        device_name=device_name,
        target_memory_fraction=resolution.target_memory_fraction,
    )
    return resolution


def _is_cuda_oom(error: Exception) -> bool:
    """判断异常是否为 CUDA 显存不足错误。"""

    oom_cls = getattr(getattr(torch, "cuda", None), "OutOfMemoryError", ())
    return bool((oom_cls and isinstance(error, oom_cls)) or "out of memory" in str(error).lower())


def _profile_no_grad_cuda_batch(
    *,
    model: nn.Module,
    device: torch.device,
    input_size_hw: tuple[int, int],
    batch_size: int,
    eval_mode: bool = False,
) -> int | None:
    """测量记忆库类模型（PatchCore / MH-PatchCore）与零样本模型（AnomalyVFM）无梯度前向 CUDA 显存峰值。"""

    module_states = [(module, bool(module.training)) for module in model.modules()]
    images: torch.Tensor | None = None
    try:
        if eval_mode:
            model.eval()
        else:
            model.train()
            feature_extractor = getattr(model, "feature_extractor", None)
            if isinstance(feature_extractor, nn.Module):
                feature_extractor.eval()
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats(device)
        height, width = int(input_size_hw[0]), int(input_size_hw[1])
        images = torch.zeros((int(batch_size), 3, height, width), device=device, dtype=torch.float32)
        with torch.no_grad():
            _ = model(images)
        torch.cuda.synchronize(device)
        return int(torch.cuda.max_memory_allocated(device))
    except Exception as error:
        if _is_cuda_oom(error):
            return None
        raise
    finally:
        embedding_store = getattr(model, "embedding_store", None)
        if isinstance(embedding_store, list):
            embedding_store.clear()
        for module, was_training in module_states:
            module.training = was_training
        del images
        torch.cuda.empty_cache()


def _build_anomaly_loss_probe(
    *,
    model_type: str,
    training_mode: str,
    model: nn.Module,
):
    """为含反向传播的异常模型构造真实训练 loss 探针，精确覆盖中间激活与合成特征显存。"""

    if model_type == SUPERSIMPLENET_MODEL_TYPE:
        from backend.service.application.models.anomalib_core.models.image.supersimplenet.loss import (
            SSNLoss,
        )

        criterion = SSNLoss()
        supervised = training_mode == "supervised"

        def _supersimplenet_probe(images: torch.Tensor) -> torch.Tensor:
            feature_extractor = getattr(model, "feature_extractor", None)
            if isinstance(feature_extractor, nn.Module):
                feature_extractor.eval()
            batch_n, _, img_h, img_w = images.shape
            labels = torch.zeros((batch_n,), device=images.device, dtype=torch.float32)
            masks = (
                torch.zeros((batch_n, img_h, img_w), device=images.device, dtype=torch.float32)
                if supervised
                else None
            )
            pred_map, pred_score, target_mask, target_label = model(
                images=images,
                masks=masks,
                labels=labels,
            )
            return criterion(
                pred_map=pred_map,
                pred_score=pred_score,
                target_mask=target_mask,
                target_label=target_label,
            )

        return _supersimplenet_probe

    if model_type == DINOMALY_MODEL_TYPE:
        def _dinomaly_probe(images: torch.Tensor) -> torch.Tensor:
            encoder = getattr(model, "encoder", None)
            if isinstance(encoder, nn.Module):
                encoder.eval()
            return model(images, global_step=0)

        return _dinomaly_probe

    if model_type == INP_FORMER_MODEL_TYPE:
        def _inp_former_probe(images: torch.Tensor) -> torch.Tensor:
            encoder = getattr(model, "encoder", None)
            if isinstance(encoder, nn.Module):
                encoder.eval()
            return model(images)

        return _inp_former_probe

    if model_type == FRE_MODEL_TYPE:
        def _fre_probe(images: torch.Tensor) -> torch.Tensor:
            feature_extractor = getattr(model, "feature_extractor", None)
            if isinstance(feature_extractor, nn.Module):
                feature_extractor.eval()
            features_in, features_out, _ = model.get_features(images)
            return F.mse_loss(features_in, features_out)

        return _fre_probe

    if model_type == FOUNDAD_MODEL_TYPE:
        def _foundad_probe(images: torch.Tensor) -> torch.Tensor:
            encoder = getattr(model, "encoder", None)
            if isinstance(encoder, nn.Module):
                encoder.eval()
            return model(images, augmented_images=images)

        return _foundad_probe

    if model_type == GLASS_MODEL_TYPE:
        def _glass_probe(images: torch.Tensor) -> torch.Tensor:
            previous_center = getattr(model, "center", None)
            try:
                model.forward_modules.eval()
                with torch.no_grad():
                    emb = model.generate_embeddings(images[:1], evaluation=True)[0]
                    if getattr(model, "pre_projection", 0) > 0:
                        emb = model.projection(emb)
                        emb = emb[0] if isinstance(emb, (tuple, list)) else emb
                    model.center = emb.reshape(1, -1, emb.shape[-1])[0].detach()
                _t, _g, _b, _f, total_loss = model(images)
                return total_loss
            finally:
                model.center = previous_center

        return _glass_probe

    return None


def resolve_anomaly_training_batch_size(
    *,
    model_type: str,
    training_mode: str,
    model: nn.Module,
    device: torch.device,
    input_size_hw: tuple[int, int],
    dataset_size: int,
    batch_mode: str,
    requested_batch_size: int | None,
    runtime_precision: str = "fp32",
    target_memory_fraction: float = 0.6,
    minimum_size: int = 1,
    maximum_size: int | None = None,
) -> TrainingBatchResolution:
    """按模型架构、目标显存占用比例与当前设备容量解析异常训练实际批大小。

    参数：
    - model_type：异常检测模型类型（patchcore / mh-patchcore / efficient-ad / supersimplenet / dinomaly）。
    - training_mode：训练模式（unsupervised / supervised）。
    - model：已移至目标设备的异常模型实例。
    - device：当前训练设备（如 ``cuda:0`` 或 ``cpu``）。
    - input_size_hw：模型输入高宽 ``(height, width)``。
    - dataset_size：训练集样本总数（用于限制探测上界）。
    - batch_mode：批大小模式（``auto`` 或 ``fixed``）。
    - requested_batch_size：``fixed`` 模式下的显式批大小。
    - runtime_precision：训练器按目标设备解析后的实际前向精度。
    - target_memory_fraction：``auto`` 模式下目标空闲显存占比（0.10–0.95）。
    - minimum_size：自动探测允许的最小批大小。
    - maximum_size：自动探测允许的最大批大小；为空时按模型默认上限收敛。
    """

    normalized_model = str(model_type).strip().lower()
    normalized_mode = str(batch_mode).strip().lower()
    fraction = float(target_memory_fraction)
    if not 0.1 <= fraction <= 0.95:
        raise InvalidRequestError(
            "batch_target_memory_fraction 必须在 0.1 到 0.95 之间",
            details={"batch_target_memory_fraction": fraction},
        )
    device_name = str(device)

    # EfficientAD 算法层强约束单图蒸馏（batch_size = 1）
    if normalized_model == EFFICIENT_AD_MODEL_TYPE:
        if normalized_mode == "fixed" and requested_batch_size is not None and int(requested_batch_size) != 1:
            raise InvalidRequestError(
                "efficient-ad 算法要求固定批大小 batch_size = 1",
                details={"batch_size": int(requested_batch_size)},
            )
        return _record_resolution(
            resolution=TrainingBatchResolution(
                batch_size=1,
                mode="fixed-model-constraint",
                target_memory_fraction=fraction,
            ),
            device_name=device_name,
        )

    default_fallback = _DEFAULT_FALLBACK_BATCH_BY_MODEL.get(normalized_model, 4)
    default_auto_cap = _DEFAULT_AUTO_MAX_BATCH_BY_MODEL.get(normalized_model, 32)
    effective_max_opt = (
        int(maximum_size)
        if maximum_size is not None
        else (default_auto_cap if normalized_mode == "auto" else None)
    )
    extra_options: dict[str, object] = {
        "batch_mode": normalized_mode,
        "batch_target_memory_fraction": fraction,
        "batch_minimum_size": max(1, int(minimum_size)),
        "batch_maximum_size": effective_max_opt,
    }

    # 1. 可训练模型（SuperSimpleNet / Dinomaly / INP-Former / FRE / FoundAD / GLASS）复用共享 batch_policy + 专属 loss 探针
    if normalized_model in {
        SUPERSIMPLENET_MODEL_TYPE,
        DINOMALY_MODEL_TYPE,
        INP_FORMER_MODEL_TYPE,
        FRE_MODEL_TYPE,
        FOUNDAD_MODEL_TYPE,
        GLASS_MODEL_TYPE,
    }:
        loss_probe = _build_anomaly_loss_probe(
            model_type=normalized_model,
            training_mode=training_mode,
            model=model,
        )
        # 探针中的 Dropout 会消耗随机数，探测次数不应改变正式训练序列。
        devices = [device] if device.type == "cuda" else []
        with torch.random.fork_rng(devices=devices, enabled=normalized_mode == "auto"):
            return resolve_training_batch_size(
                torch_module=torch,
                model=model,
                device_name=device_name,
                input_size=(int(input_size_hw[0]), int(input_size_hw[1])),
                dataset_size=max(1, int(dataset_size)),
                requested_batch_size=requested_batch_size,
                default_batch_size=default_fallback,
                runtime_precision=runtime_precision,
                extra_options=extra_options,
                training_loss_probe=loss_probe,
            )

    # 2. 记忆库类模型（PatchCore / MH-PatchCore）：无反向与优化器，执行无梯度 CUDA 显存探测
    if normalized_mode not in {"auto", "fixed"}:
        raise InvalidRequestError(
            "batch_mode 必须是 auto 或 fixed",
            details={"batch_mode": normalized_mode},
        )
    minimum = max(1, int(minimum_size))
    dataset_limit = max(1, int(dataset_size))
    maximum = max(min(dataset_limit, effective_max_opt or default_auto_cap), minimum)

    if normalized_mode == "fixed":
        if requested_batch_size is None:
            raise InvalidRequestError("batch_mode=fixed 时缺少 batch_size")
        fixed = max(1, int(requested_batch_size))
        return _record_resolution(
            resolution=TrainingBatchResolution(fixed, "fixed", fraction),
            device_name=device_name,
        )

    fallback = min(maximum, max(minimum, default_fallback))
    if device.type != "cuda" or not torch.cuda.is_available():
        return _record_resolution(
            resolution=TrainingBatchResolution(fallback, "auto-cpu-fallback", fraction),
            device_name=device_name,
        )

    free_bytes, _total_bytes = torch.cuda.mem_get_info(device)
    allocated_bytes = int(torch.cuda.memory_allocated(device))
    target_peak_bytes = int(allocated_bytes + int(free_bytes) * fraction)
    if target_peak_bytes <= allocated_bytes:
        return _record_resolution(
            resolution=TrainingBatchResolution(fallback, "auto-memory-fallback", fraction),
            device_name=device_name,
        )

    probed: list[int] = []

    def _probe(candidate_batch: int) -> int | None:
        probed.append(int(candidate_batch))
        return _profile_no_grad_cuda_batch(
            model=model,
            device=device,
            input_size_hw=input_size_hw,
            batch_size=candidate_batch,
            eval_mode=(normalized_model == ANOMALYVFM_MODEL_TYPE),
        )

    selected = select_largest_safe_batch_size(
        minimum_size=minimum,
        maximum_size=maximum,
        target_peak_bytes=target_peak_bytes,
        probe=_probe,
    )
    if selected is None:
        raise InvalidRequestError(
            "AutoBatch 在最小 batch 下仍超出目标显存",
            details={
                "minimum_size": minimum,
                "target_memory_fraction": fraction,
                "probed_batch_sizes": probed,
            },
        )
    return _record_resolution(
        resolution=TrainingBatchResolution(
            batch_size=selected,
            mode="auto-cuda-profile",
            target_memory_fraction=fraction,
            probed_batch_sizes=tuple(probed),
        ),
        device_name=device_name,
    )


__all__ = ["resolve_anomaly_training_batch_size"]
