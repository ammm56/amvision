"""厚度每窗 A/B 支持联合拟面一次；两侧完整残差沿已有统计和限值计算。"""

from hashlib import sha256
from math import hypot
from dataclasses import dataclass

import numpy as np

from backend.contracts.workflows.bilateral_thickness3d import BilateralThicknessWindow
from backend.contracts.workflows.geometry3d import CropCloudParameters, UnionRoi
from backend.contracts.workflows.geometry3d_observations import PlaneFeature
from backend.contracts.workflows.geometry3d_quality import GeometryQuality
from backend.contracts.workflows.point_cloud_runtime import CloudReference
from backend.contracts.workflows.measurement3d_parameters import StatisticalStep
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.fit_plane import fit_plane
from custom_nodes.metrology3d_nodes.shared.geometry_quality import geometry_quality
from custom_nodes.metrology3d_nodes.shared.measurement_statistics import (
    projection_statistics,
)


@dataclass(frozen=True)
class WindowPlane:
    """同次拟面与两侧完整支持，供有限证据复用，不重新裁剪或拟合。"""

    feature: PlaneFeature
    quality: GeometryQuality
    side_a: CloudReference
    side_b: CloudReference

    @property
    def plane_features(self):
        """联合方法仍只输出一个平面。"""
        return (self.feature,)


@dataclass(frozen=True)
class WindowBilateral:
    """双侧各自拟面，不用一个虚构 PlaneFeature 代替插值曲面。"""

    feature_a: PlaneFeature
    feature_b: PlaneFeature
    quality: GeometryQuality
    side_a: CloudReference
    side_b: CloudReference

    @property
    def plane_features(self):
        """同次 A/B 平面供证据复用。"""
        return (self.feature_a, self.feature_b)


def fit_window_plane(runtime, cloud, window, parameters, *, cancel):
    """原点字段和原始行号不改写；联合支持去重，A/B 分别保留质量。"""
    selected, supports = _window_supports(runtime, cloud, window, parameters, cancel)
    if isinstance(window, BilateralThicknessWindow):
        features = tuple(
            fit_plane(runtime, support, settings, cancel=cancel).items[0]
            for support, settings in zip(
                supports, (window.plane_fit_a, window.plane_fit_b)
            )
        )
        quality = _side_quality(runtime, cloud, supports, features, parameters, cancel)
        return WindowBilateral(*features, quality, *supports)
    feature = fit_plane(runtime, selected, window.plane_fit, cancel=cancel).items[0]
    quality = _side_quality(
        runtime, cloud, supports, (feature, feature), parameters, cancel
    )
    return WindowPlane(feature, quality, *supports)


def _window_supports(runtime, cloud, window, parameters, cancel):
    """只扫一次原输入并集，再分两侧；两种方法共享同一来源选择。"""
    rois = {r.roi_id: r for r in (*window.side_a.rois, *window.side_b.rois)}
    name = "thickness-union-" + sha256(window.window_id.encode()).hexdigest()[:16]
    if name in rois:
        raise InvalidRequestError("厚度支持 ROI 与内部联合标识冲突")
    roots = tuple(dict.fromkeys((window.side_a.roi_id, window.side_b.roi_id)))
    joint = UnionRoi(
        roi_id=name,
        frame_id=parameters.frame_id,
        length_unit=parameters.length_unit,
        kind="union",
        geometry=dict(roi_ids=roots),
    )
    selected, _ = crop_roi(
        runtime,
        cloud,
        CropCloudParameters(roi_id=name, rois=(*rois.values(), joint)),
        cancel=cancel,
    )
    supports = []
    for selection in (window.side_a, window.side_b):
        cancel()
        # 联合支持已经包含 A/B 的全部实测点；在其内分侧，避免两次重扫完整栅格。
        support, _ = crop_roi(runtime, selected, selection, cancel=cancel)
        supports.append(support)
    return selected, supports


def _side_quality(runtime, cloud, supports, features, parameters, cancel):
    """完整逐侧残差沿原投影统计与质量比较器，不删除不利点。"""
    values = {}
    for side, support, feature in zip(("a", "b"), supports, features):
        cancel()
        count = support.point_count if support.state == "ready" else 0
        statistic = None
        if feature.valid and count:
            normal = np.asarray(feature.geometry.normal)
            settings = StatisticalStep(
                kind="roi-statistic",
                origin=tuple(-feature.geometry.offset * normal),
                direction=feature.geometry.normal,
                statistic=dict(kind="mean"),
                quality_policy=parameters.side_quality_policy,
            )
            statistic = projection_statistics(runtime, support, settings, cancel=cancel)
        values.update(
            {
                f"{side}_count": (count, "1"),
                f"{side}_rms": (
                    hypot(statistic.mean, statistic.std) if statistic else None,
                    parameters.length_unit,
                ),
                f"{side}_max_residual": (
                    max(abs(statistic.min), abs(statistic.max)) if statistic else None,
                    parameters.length_unit,
                ),
            }
        )
    return geometry_quality(
        cloud.observation_id,
        values,
        parameters.side_quality_policy,
        reason="reference_unavailable",
    )
