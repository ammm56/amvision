# Copyright (C) 2022-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""异常检测模型惰性导出入口。

避免在导入顶层模块时加载重量级模型定义或依赖。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AnomalibModule": (
        "backend.service.application.models.anomalib_core.models.components.base",
        "AnomalibModule",
    ),
    "Patchcore": (
        "backend.service.application.models.anomalib_core.models.image.patchcore",
        "Patchcore",
    ),
    "PatchcoreModel": (
        "backend.service.application.models.anomalib_core.models.image.patchcore.torch_model",
        "PatchcoreModel",
    ),
    "MHPatchcore": (
        "backend.service.application.models.anomalib_core.models.image.mh_patchcore",
        "MHPatchcore",
    ),
    "MHPatchcoreModel": (
        "backend.service.application.models.anomalib_core.models.image.mh_patchcore.torch_model",
        "MHPatchcoreModel",
    ),
    "EfficientAd": (
        "backend.service.application.models.anomalib_core.models.image.efficient_ad",
        "EfficientAd",
    ),
    "EfficientAdModel": (
        "backend.service.application.models.anomalib_core.models.image.efficient_ad.torch_model",
        "EfficientAdModel",
    ),
    "Supersimplenet": (
        "backend.service.application.models.anomalib_core.models.image.supersimplenet",
        "Supersimplenet",
    ),
    "SupersimplenetModel": (
        "backend.service.application.models.anomalib_core.models.image.supersimplenet.torch_model",
        "SupersimplenetModel",
    ),
    "Dinomaly": (
        "backend.service.application.models.anomalib_core.models.image.dinomaly",
        "Dinomaly",
    ),
    "DinomalyModel": (
        "backend.service.application.models.anomalib_core.models.image.dinomaly.torch_model",
        "DinomalyModel",
    ),
    "InpFormer": (
        "backend.service.application.models.anomalib_core.models.image.inp_former",
        "InpFormer",
    ),
    "InpFormerModel": (
        "backend.service.application.models.anomalib_core.models.image.inp_former.torch_model",
        "InpFormerModel",
    ),
    "Fre": (
        "backend.service.application.models.anomalib_core.models.image.fre",
        "Fre",
    ),
    "FREModel": (
        "backend.service.application.models.anomalib_core.models.image.fre.torch_model",
        "FREModel",
    ),
    "FoundAD": (
        "backend.service.application.models.anomalib_core.models.image.foundad",
        "FoundAD",
    ),
    "FoundADModel": (
        "backend.service.application.models.anomalib_core.models.image.foundad.torch_model",
        "FoundADModel",
    ),
    "AnomalyVFM": (
        "backend.service.application.models.anomalib_core.models.image.anomalyvfm",
        "AnomalyVFM",
    ),
    "AnomalyVFMModel": (
        "backend.service.application.models.anomalib_core.models.image.anomalyvfm.torch_model",
        "AnomalyVFMModel",
    ),
    "Glass": (
        "backend.service.application.models.anomalib_core.models.image.glass",
        "Glass",
    ),
    "GlassModel": (
        "backend.service.application.models.anomalib_core.models.image.glass.torch_model",
        "GlassModel",
    ),
}

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    """按需惰性导入已选型的异常检测模型类。"""

    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = import_module(module_name)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
