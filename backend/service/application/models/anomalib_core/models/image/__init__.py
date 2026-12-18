# Copyright (C) 2022-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""图像异常检测模型惰性导出入口。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_IMAGE_MODEL_EXPORTS: dict[str, tuple[str, str]] = {
    "Patchcore": (".patchcore", "Patchcore"),
    "PatchcoreModel": (".patchcore.torch_model", "PatchcoreModel"),
    "MHPatchcore": (".mh_patchcore", "MHPatchcore"),
    "MHPatchcoreModel": (".mh_patchcore.torch_model", "MHPatchcoreModel"),
    "EfficientAd": (".efficient_ad", "EfficientAd"),
    "EfficientAdModel": (".efficient_ad.torch_model", "EfficientAdModel"),
    "Supersimplenet": (".supersimplenet", "Supersimplenet"),
    "SupersimplenetModel": (".supersimplenet.torch_model", "SupersimplenetModel"),
    "Dinomaly": (".dinomaly", "Dinomaly"),
    "DinomalyModel": (".dinomaly.torch_model", "DinomalyModel"),
    "InpFormer": (".inp_former", "InpFormer"),
    "InpFormerModel": (".inp_former.torch_model", "InpFormerModel"),
    "Fre": (".fre", "Fre"),
    "FREModel": (".fre.torch_model", "FREModel"),
    "FoundAD": (".foundad", "FoundAD"),
    "FoundADModel": (".foundad.torch_model", "FoundADModel"),
    "AnomalyVFM": (".anomalyvfm", "AnomalyVFM"),
    "AnomalyVFMModel": (".anomalyvfm.torch_model", "AnomalyVFMModel"),
    "Glass": (".glass", "Glass"),
    "GlassModel": (".glass.torch_model", "GlassModel"),
}

__all__ = list(_IMAGE_MODEL_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    """按需惰性导入选型图像模型。"""

    target = _IMAGE_MODEL_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = import_module(module_name, package=__name__)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
