# Copyright (C) 2022-2025 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""指标绘图占位模块。

amvar 前端使用 ECharts 与原生组件渲染评估曲线，后端不引入 matplotlib 依赖。
"""

from typing import Any

import torch


def plot_score_histogram(
    scores: torch.Tensor,
    labels: torch.Tensor,
    **kwargs: Any,
) -> tuple[Any, Any]:
    """后端精简模式不支持 matplotlib 绘图。"""

    del scores, labels, kwargs
    raise NotImplementedError("anomalib_core 已移除 matplotlib 绘图依赖，请使用结构化评估指标数据")


def plot_metric_curve(
    x_vals: torch.Tensor,
    y_vals: torch.Tensor,
    auc: torch.Tensor,
    **kwargs: Any,
) -> tuple[Any, Any]:
    """后端精简模式不支持 matplotlib 绘图。"""

    del x_vals, y_vals, auc, kwargs
    raise NotImplementedError("anomalib_core 已移除 matplotlib 绘图依赖，请使用结构化评估指标数据")
