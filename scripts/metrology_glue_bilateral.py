"""双侧工程候选的显式配置；复用原四胶条图，不包含新的测量算法。"""

from copy import deepcopy

from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from amvar_node_sdk.cloud.contracts.boundary3d import ExtractBoundaryParameters
from scripts.metrology_glue_candidate import (
    DATUM_SUPPORT_Y,
    FRAME,
    IDENTITY,
    OBJECTS,
    boundary_parameters,
    thickness_parameters,
)


def bilateral_parameters(name):
    """保留完整核心和十窗；支持区增加已验证的 0.1 上下文且不越纸外平台。"""
    old = thickness_parameters(name)
    data = old.model_dump(mode="json")
    for key in (
        "axis_origin",
        "axis_direction",
        "support_radius",
        "reference_policy",
        "quality_policy",
    ):
        data.pop(key)
    data["kind"] = "bilateral-thickness"
    for window in data["windows"]:
        plane = window.pop("plane_fit")
        window["datum"] = dict(
            kind="bilateral-tangent",
            evaluation=dict(
                frame_id=FRAME,
                length_unit="mm",
                origin=[0, 0, 0],
                rotation=deepcopy(IDENTITY),
            ),
        )
        for side, span in zip(("a", "b"), OBJECTS[name][2:]):
            fit = deepcopy(plane)
            fit["feature_id"] = f"{window['window_id']}-{side}"
            window[f"plane_fit_{side}"] = fit
            window["datum"][f"side_{side}"] = dict(
                feature_id=fit["feature_id"],
                u=sum(span) / 2,
                support_radius=old.support_radius,
                reference_policy=dict(kind="measured-support"),
                quality_policy=old.quality_policy.model_dump(mode="json"),
            )
            lo = max(window["interval"][0] - 0.1, DATUM_SUPPORT_Y[0])
            hi = min(window["interval"][1] + 0.1, DATUM_SUPPORT_Y[1])
            geometry = window[f"side_{side}"]["rois"][0]["geometry"]
            geometry["center"][1] = (lo + hi) / 2
            geometry["size"][1] = hi - lo
    return BilateralThicknessParameters.model_validate(data)


def bilateral_boundary_parameters(name):
    """原半高区域与检查带不变；显式选择标量求交及原工程残差限。"""
    data = boundary_parameters(name).model_dump(mode="json")
    data["method"]["source"]["scalar"] = {"max_half_height_residual": 0.03}
    return ExtractBoundaryParameters.model_validate(data)
