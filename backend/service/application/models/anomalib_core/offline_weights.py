"""Anomalib core 离线权重加载与键名适配模块。

严格禁止隐式联网下载，统一支持本地 ``.pth`` / ``.pt`` / ``.bin`` 与
``.safetensors`` 权重加载，兼容 Meta DINOv2 与 timm ViT 键名差异及
``pos_embed`` 空间网格重采样。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import torch
from safetensors.torch import load_file as load_safetensors_file
from torch import nn

_IGNORED_OPTIONAL_KEY_PREFIXES = (
    "fc.",
    "head.",
    "classifier.",
    "head_dist.",
)
_IGNORED_OPTIONAL_KEY_NAMES = frozenset({"mask_token"})


def load_local_state_dict(weights_path: str | Path) -> dict[str, torch.Tensor]:
    """从本地权重文件读取标准化 ``state_dict``，不触发任何网络访问。

    参数：
    - weights_path：本地 ``.safetensors`` / ``.pth`` / ``.pt`` / ``.bin`` 文件路径。

    返回：
    - 扁平化后的张量参数字典。
    """

    resolved_path = Path(weights_path)
    if not resolved_path.is_file():
        raise ValueError(f"找不到本地权重文件: {resolved_path}")

    suffix = resolved_path.suffix.lower()
    if suffix == ".safetensors":
        raw_state = load_safetensors_file(str(resolved_path), device="cpu")
    else:
        try:
            raw_obj: Any = torch.load(
                resolved_path,
                map_location="cpu",
                weights_only=True,
            )
        except Exception as exc:
            raise ValueError(f"无法以安全模式加载本地权重文件: {resolved_path}") from exc
        raw_state = _unwrap_state_dict(raw_obj, resolved_path)

    if not isinstance(raw_state, dict) or not raw_state:
        raise ValueError(f"本地权重文件不包含有效张量字典: {resolved_path}")

    cleaned: dict[str, torch.Tensor] = {}
    for key, value in raw_state.items():
        if not isinstance(key, str) or not isinstance(value, torch.Tensor):
            continue
        cleaned[_strip_common_prefix(key)] = value
    if not cleaned:
        raise ValueError(f"本地权重文件中没有可用的模型张量: {resolved_path}")
    return cleaned


def load_local_backbone_weights(
    model: nn.Module,
    weights_path: str | Path,
    *,
    strict_backbone: bool = True,
) -> dict[str, object]:
    """将本地预训练权重加载到目标骨干或特征提取模块。

    参数：
    - model：目标 ``nn.Module``（如 ``timm`` CNN/ViT 或 ``EfficientAd`` teacher）。
    - weights_path：本地权重文件路径。
    - strict_backbone：为 ``True`` 时，要求 ``model.state_dict()`` 中所有核心键均被匹配。

    返回：
    - 包含加载键数量与已忽略键统计的字典。
    """

    source_state = load_local_state_dict(weights_path)
    target_state = model.state_dict()
    target_keys = set(target_state.keys())

    adapted_state = _adapt_state_dict_keys(
        source_state=source_state,
        target_state=target_state,
        model=model,
    )

    matched_state: dict[str, torch.Tensor] = {}
    ignored_keys: list[str] = []
    shape_mismatches: list[str] = []

    for key, tensor in adapted_state.items():
        if key not in target_keys:
            ignored_keys.append(key)
            continue
        target_tensor = target_state[key]
        if tuple(tensor.shape) != tuple(target_tensor.shape):
            shape_mismatches.append(
                f"{key}: checkpoint={tuple(tensor.shape)} != model={tuple(target_tensor.shape)}"
            )
            continue
        matched_state[key] = tensor.to(dtype=target_tensor.dtype)

    if shape_mismatches:
        raise ValueError(
            "本地权重形状与目标模型不匹配: " + "; ".join(shape_mismatches[:8])
        )

    missing_keys = [
        key
        for key in target_state
        if key not in matched_state and not _is_optional_target_key(key)
    ]
    if strict_backbone and missing_keys:
        preview = ", ".join(missing_keys[:10])
        raise ValueError(
            f"本地权重缺少核心骨干参数（共 {len(missing_keys)} 项），拒绝静默跳过: {preview}"
        )

    model.load_state_dict(matched_state, strict=False)
    return {
        "weights_path": str(Path(weights_path)),
        "loaded_key_count": len(matched_state),
        "ignored_key_count": len(ignored_keys),
        "missing_key_count": len(missing_keys),
    }


def _unwrap_state_dict(raw_obj: Any, weights_path: Path) -> dict[str, Any]:
    """剥离常见 checkpoint 外层字典包装。"""

    if isinstance(raw_obj, dict):
        for container_key in ("state_dict", "model", "teacher", "backbone"):
            nested = raw_obj.get(container_key)
            if isinstance(nested, dict) and nested:
                return nested
        return raw_obj
    raise ValueError(f"不支持的权重对象类型 {type(raw_obj).__name__}: {weights_path}")


def _strip_common_prefix(key: str) -> str:
    """移除 ``module.`` 或 ``model.`` 等常见封装前缀。"""

    for prefix in ("module.", "backbone.", "encoder."):
        if key.startswith(prefix):
            return key[len(prefix) :]
    return key


def _is_optional_target_key(key: str) -> bool:
    """判断目标模型中允许不在预训练权重出现的非核心参数或缓冲。"""

    if key in _IGNORED_OPTIONAL_KEY_NAMES:
        return True
    if key.endswith(".num_batches_tracked"):
        return True
    return key.startswith(_IGNORED_OPTIONAL_KEY_PREFIXES)


def _adapt_state_dict_keys(
    *,
    source_state: dict[str, torch.Tensor],
    target_state: dict[str, torch.Tensor],
    model: nn.Module,
) -> dict[str, torch.Tensor]:
    """适配 Meta DINOv2 与 timm 之间的键名及位置编码尺寸差异。"""

    adapted: dict[str, torch.Tensor] = {}
    target_keys = set(target_state.keys())

    for key, value in source_state.items():
        if key in _IGNORED_OPTIONAL_KEY_NAMES or key.startswith(_IGNORED_OPTIONAL_KEY_PREFIXES):
            continue
        mapped_key = key
        # Meta 原生 DINOv2 使用 register_tokens，timm ViT 使用 reg_token。
        if key == "register_tokens" and "reg_token" in target_keys:
            mapped_key = "reg_token"
        elif key == "reg_token" and "register_tokens" in target_keys:
            mapped_key = "register_tokens"
        elif key.startswith("model.") and key[6:] in target_keys:
            mapped_key = key[6:]
        adapted[mapped_key] = value

    # 兼容 features_only timm 模型使用 `feature_info` / 顶层无前缀或有前缀差异。
    if "pos_embed" in adapted and "pos_embed" in target_state:
        adapted["pos_embed"] = _resample_pos_embed_if_needed(
            source_pos_embed=adapted["pos_embed"],
            target_pos_embed=target_state["pos_embed"],
            model=model,
        )

    return adapted


def _resample_pos_embed_if_needed(
    *,
    source_pos_embed: torch.Tensor,
    target_pos_embed: torch.Tensor,
    model: nn.Module,
) -> torch.Tensor:
    """当 ViT 位置编码空间网格与当前模型尺寸不同时执行确定性重采样。"""

    if tuple(source_pos_embed.shape) == tuple(target_pos_embed.shape):
        return source_pos_embed

    from timm.layers.pos_embed import resample_abs_pos_embed

    grid_size = getattr(getattr(model, "patch_embed", None), "grid_size", None)
    if not isinstance(grid_size, tuple) or len(grid_size) != 2:
        return source_pos_embed

    num_target_patches = int(grid_size[0]) * int(grid_size[1])
    target_prefix_tokens = int(target_pos_embed.shape[1]) - num_target_patches
    if target_prefix_tokens < 0:
        return source_pos_embed

    source_tokens = int(source_pos_embed.shape[1])
    # Meta DINOv2 pos_embed 通常仅含 [CLS + patches]，不含 register tokens。
    source_prefix_tokens = 1 if int((source_tokens - 1) ** 0.5) ** 2 == (source_tokens - 1) else target_prefix_tokens
    source_grid_side = int((source_tokens - source_prefix_tokens) ** 0.5)
    if source_grid_side * source_grid_side != (source_tokens - source_prefix_tokens):
        return source_pos_embed

    resampled = resample_abs_pos_embed(
        source_pos_embed.float(),
        new_size=(int(grid_size[0]), int(grid_size[1])),
        old_size=(source_grid_side, source_grid_side),
        num_prefix_tokens=source_prefix_tokens,
        antialias=False,
    )
    if target_prefix_tokens != source_prefix_tokens and target_prefix_tokens == 0:
        resampled = resampled[:, source_prefix_tokens:, :]
    return resampled.to(dtype=target_pos_embed.dtype)
