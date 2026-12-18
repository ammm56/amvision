# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""PyTorch model for the AnomalyVFM model implementation.

See Also:
    :class:`anomalib.models.image.anomalyvfm.lightning_model.AnomalyVFM`:
        AnomalyVFM Lightning model.
"""

from contextlib import nullcontext
from pathlib import Path

import torch
from safetensors.torch import load_file
from torch import nn
from torch.nn import functional

from backend.service.application.models.anomalib_core import PrecisionType
from backend.service.application.models.anomalib_core.data import InferenceBatch

from .components.decoder import SimpleDecoder, SimplePredictor
from .components.dora import add_peft
from .components.radio import RADIOModel


class AnomalyVFMModel(
    nn.Module,
):
    """AnomalyVFM PyTorch model（纯离线 safetensors 加载，无 huggingface_hub 依赖）。"""

    def __init__(
        self,
        *,
        weights_path: str | Path | None = None,
        load_weights: bool = True,
        precision: str | PrecisionType = PrecisionType.FLOAT32,
    ) -> None:
        super().__init__()
        if isinstance(precision, str):
            self.precision: PrecisionType = PrecisionType(precision.lower())
        else:
            self.precision = precision

        self.model = BaseModel()
        self.model.add_peft()
        feat_dim = self.model.feature_dim
        self.decoder = SimpleDecoder(feat_dim, 1, 1)
        self.predictor = SimplePredictor(feat_dim * 3)
        self.mean_kernel = nn.AvgPool2d((5, 5), 1, 5 // 2)

        if load_weights:
            if weights_path is None:
                raise ValueError("离线模式下 AnomalyVFMModel(load_weights=True) 必须提供本地 weights_path")
            resolved_path = Path(weights_path)
            if not resolved_path.is_file():
                raise ValueError(f"找不到 AnomalyVFM 本地权重文件: {resolved_path}")
            safe_state_dict = load_file(str(resolved_path), device="cpu")
            self.load_state_dict(safe_state_dict, strict=True)

    def forward(self, img: torch.Tensor) -> InferenceBatch:
        """执行零样本前向推理并返回统一 ``InferenceBatch(pred_score, anomaly_map)``。"""

        b = img.shape[0]
        h, w = img.shape[2], img.shape[3]
        if h % self.model.patch_size != 0 or w % self.model.patch_size != 0:
            raise ValueError(
                f"AnomalyVFM 输入尺寸必须为 {self.model.patch_size} 的倍数，当前为 {(h, w)}"
            )

        use_cuda_fp16 = img.device.type == "cuda" and self.precision == PrecisionType.FLOAT16
        autocast_ctx = (
            torch.autocast(device_type="cuda", dtype=torch.float16)
            if use_cuda_fp16
            else nullcontext()
        )

        with autocast_ctx, torch.no_grad():
            summary, ftrs = self.model(img)
            feat_h = h // self.model.patch_size
            feat_w = w // self.model.patch_size
            ftrs = ftrs.permute(0, 2, 1)
            ftrs = ftrs.reshape(b, -1, feat_h, feat_w)

            anomaly_score = self.predictor(summary).sigmoid()
            anomaly_maps, _ = self.decoder(ftrs)
            anomaly_maps = anomaly_maps.sigmoid()
            anomaly_maps = self.mean_kernel(anomaly_maps)
            anomaly_maps = functional.interpolate(
                anomaly_maps,
                size=(h, w),
                mode="bilinear",
                align_corners=False,
            )

        return InferenceBatch(
            pred_score=anomaly_score.reshape(-1).float(),
            anomaly_map=anomaly_maps.float(),
        )


class BaseModel(nn.Module):
    """Base model wrapper for the RADIO vision foundation model.

    Initializes the RADIO model backbone and defines default image dimensions
    and patch sizes used for spatial feature extraction.
    """

    def __init__(self) -> None:
        super().__init__()
        self.net = RADIOModel()
        self.feature_dim = 1024
        self.patch_size = 16

    def add_peft(self, r: int = 64) -> None:
        """Add Parameter-Efficient Fine-Tuning (PEFT) adaptors to the network.

        Args:
            r (int): The rank for the DoRA/LoRA adapter layers. Default is 64.
        """
        add_peft(self.net, r=r)

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """Forward pass through the base network.

        Args:
            x (torch.Tensor): Input image tensor.

        Returns:
            (tuple[torch.Tensor, torch.Tensor]): A tuple containing:
                - summary (torch.Tensor): Extracted summary features.
                - spatial_features (torch.Tensor): Extracted spatial patch features.
        """
        output = self.net(x)
        return output[0], output[1]
