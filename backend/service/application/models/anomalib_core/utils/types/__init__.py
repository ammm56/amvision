# Copyright (C) 2024 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""异常检测公共类型别名（已移除 omegaconf 依赖）。"""

from typing import Any, TypeAlias

from pytorch_lightning import Callback

from backend.service.application.models.anomalib_core.metrics.threshold import Threshold
from backend.service.application.models.anomalib_core.utils.normalization import NormalizationMethod

NORMALIZATION: TypeAlias = NormalizationMethod | dict[str, Any] | Callback | str
THRESHOLD: TypeAlias = (
    Threshold | tuple[Threshold, Threshold] | dict[str, Any] | list[dict[str, str | float]] | str
)
