"""ORB Keypoints 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.values import build_value_payload
from amvar_node_sdk.vision_geometry import build_roi_mask, require_roi_payload
from amvar_node_sdk.vision_geometry import (
    build_bbox_overlay,
    build_circle_overlay,
    build_debug_panel_interaction,
    build_interaction_tool,
    build_numeric_control,
    build_polygon_overlay,
)
from amvar_node_sdk.vision_geometry import is_empty_parameter
from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.search_roi import (
    ResolvedSearchRoi,
    build_search_roi_overlay,
    build_search_roi_summary,
    clip_bbox_xyxy,
    read_optional_bbox_xyxy,
)
from .....shared.backend.runtime.features import build_local_features_payload
from .....shared.backend.runtime.images import load_image_matrix
from .....shared.backend.runtime.validators import (
    require_non_negative_int,
    require_non_negative_float,
    require_positive_int,
)
from .....shared.backend.runtime.imports import require_opencv_imports


NODE_TYPE_ID = "custom.opencv.orb-keypoints"


def _read_scale_factor(raw_value: object) -> float:
    """读取 ORB scale_factor。"""

    if is_empty_parameter(raw_value):
        return 1.2
    normalized_value = require_non_negative_float(raw_value, field_name="scale_factor")
    if normalized_value <= 1.0:
        raise NodeError("scale_factor 必须大于 1.0")
    return float(normalized_value)


def _read_positive_int(
    raw_value: object, *, field_name: str, default_value: int
) -> int:
    """读取正整数参数。"""

    if is_empty_parameter(raw_value):
        return int(default_value)
    return require_positive_int(raw_value, field_name=field_name)


def _read_non_negative_int_parameter(
    raw_value: object,
    *,
    field_name: str,
    default_value: int,
) -> int:
    """读取非负整数参数。"""

    if is_empty_parameter(raw_value):
        return int(default_value)
    return require_non_negative_int(raw_value, field_name=field_name)


def _read_wta_k(raw_value: object) -> int:
    """读取 ORB WTA_K。"""

    if is_empty_parameter(raw_value):
        return 2
    normalized_value = require_positive_int(raw_value, field_name="wta_k")
    if normalized_value not in {2, 3, 4}:
        raise NodeError("wta_k 仅支持 2、3 或 4")
    return int(normalized_value)


def _read_score_type(raw_value: object) -> str:
    """读取 ORB score_type。"""

    if is_empty_parameter(raw_value):
        return "harris"
    if not isinstance(raw_value, str):
        raise NodeError("score_type 必须是字符串")
    normalized_value = raw_value.strip().lower()
    if normalized_value not in {"harris", "fast"}:
        raise NodeError("score_type 仅支持 harris 或 fast")
    return normalized_value


def _read_bool(raw_value: object, *, field_name: str, default_value: bool) -> bool:
    """读取布尔参数。"""

    if raw_value is None:
        return bool(default_value)
    if not isinstance(raw_value, bool):
        raise NodeError(f"{field_name} 必须是布尔值")
    return raw_value


def _read_feature_id_prefix(raw_value: object) -> str:
    """读取 feature_id 前缀。"""

    if raw_value is None:
        return "orb"
    normalized_value = str(raw_value).strip()
    return normalized_value or "orb"


def handle_node(request: Invocation) -> dict[str, object]:
    """对输入图片提取 ORB 局部特征与二进制描述子。"""

    cv2_module, np_module = require_opencv_imports()
    image_payload, source_object_key, image_matrix = load_image_matrix(
        request,
        imdecode_flags=cv2_module.IMREAD_GRAYSCALE,
    )
    max_features = _read_positive_int(
        request.vision.parameters.get("max_features"),
        field_name="max_features",
        default_value=500,
    )
    scale_factor = _read_scale_factor(request.vision.parameters.get("scale_factor"))
    level_count = _read_positive_int(
        request.vision.parameters.get("level_count"),
        field_name="level_count",
        default_value=8,
    )
    edge_threshold = _read_positive_int(
        request.vision.parameters.get("edge_threshold"),
        field_name="edge_threshold",
        default_value=31,
    )
    first_level = _read_non_negative_int_parameter(
        request.vision.parameters.get("first_level"),
        field_name="first_level",
        default_value=0,
    )
    wta_k = _read_wta_k(request.vision.parameters.get("wta_k"))
    score_type = _read_score_type(request.vision.parameters.get("score_type"))
    patch_size = _read_positive_int(
        request.vision.parameters.get("patch_size"),
        field_name="patch_size",
        default_value=31,
    )
    fast_threshold = _read_non_negative_int_parameter(
        request.vision.parameters.get("fast_threshold"),
        field_name="fast_threshold",
        default_value=20,
    )
    use_roi_mask = _read_bool(
        request.vision.parameters.get("use_roi_mask"),
        field_name="use_roi_mask",
        default_value=True,
    )
    feature_id_prefix = _read_feature_id_prefix(
        request.vision.parameters.get("feature_id_prefix")
    )

    raw_roi_payload = request.vision.inputs.get("roi")
    roi_payload = (
        require_roi_payload(raw_roi_payload, node_id=request.node_id)
        if raw_roi_payload is not None
        else None
    )
    mask_matrix = None
    search_roi: ResolvedSearchRoi | None = None
    if roi_payload is not None and use_roi_mask:
        mask_matrix = build_roi_mask(
            roi_payload=roi_payload,
            image_width=int(image_matrix.shape[1]),
            image_height=int(image_matrix.shape[0]),
        ).astype(np_module.uint8)
        mask_matrix *= 255
        search_roi = ResolvedSearchRoi(
            image_matrix=image_matrix,
            bbox_xyxy=[int(value) for value in roi_payload["bbox_xyxy"]],
            offset_x=0,
            offset_y=0,
            source="roi-input",
            roi_id=str(roi_payload["roi_id"]),
            roi_kind=str(roi_payload["roi_kind"]),
            polygon_bbox_only=roi_payload["roi_kind"] == "polygon",
        )
    elif use_roi_mask:
        raw_search_bbox = read_optional_bbox_xyxy(
            request.vision.parameters.get("search_bbox_xyxy")
        )
        if raw_search_bbox is not None:
            image_height, image_width = image_matrix.shape[:2]
            clipped_search_bbox = clip_bbox_xyxy(
                raw_search_bbox,
                image_width=int(image_width),
                image_height=int(image_height),
                field_name="search_bbox_xyxy",
            )
            x1_value, y1_value, x2_value, y2_value = clipped_search_bbox
            mask_matrix = np_module.zeros(
                (int(image_height), int(image_width)), dtype=np_module.uint8
            )
            mask_matrix[y1_value:y2_value, x1_value:x2_value] = 255
            search_roi = ResolvedSearchRoi(
                image_matrix=image_matrix[y1_value:y2_value, x1_value:x2_value],
                bbox_xyxy=clipped_search_bbox,
                offset_x=x1_value,
                offset_y=y1_value,
                source="parameter",
            )

    orb_detector = cv2_module.ORB_create(
        nfeatures=max_features,
        scaleFactor=scale_factor,
        nlevels=level_count,
        edgeThreshold=edge_threshold,
        firstLevel=first_level,
        WTA_K=wta_k,
        scoreType=cv2_module.ORB_HARRIS_SCORE
        if score_type == "harris"
        else cv2_module.ORB_FAST_SCORE,
        patchSize=patch_size,
        fastThreshold=fast_threshold,
    )
    keypoints, descriptors = orb_detector.detectAndCompute(image_matrix, mask_matrix)
    descriptor_length = int(orb_detector.descriptorSize())
    feature_items: list[dict[str, object]] = []
    descriptor_rows: list[list[int]] = []
    for feature_index, keypoint in enumerate(keypoints or []):
        point_x = round(float(keypoint.pt[0]), 4)
        point_y = round(float(keypoint.pt[1]), 4)
        feature_items.append(
            {
                "feature_id": f"{feature_id_prefix}-{feature_index + 1}",
                "feature_index": int(feature_index),
                "x": point_x,
                "y": point_y,
                "point_xy": [point_x, point_y],
                "size": round(float(keypoint.size), 4),
                "angle_deg": round(float(keypoint.angle), 4),
                "response": round(float(keypoint.response), 6),
                "octave": int(keypoint.octave),
                "class_id": int(keypoint.class_id),
            }
        )
    if descriptors is not None:
        descriptor_rows = descriptors.astype(np_module.uint8).tolist()
    descriptor_norm = "hamming2" if wta_k in {3, 4} else "hamming"
    features_payload = build_local_features_payload(
        items=feature_items,
        descriptors=descriptor_rows,
        source_image=image_payload,
        source_object_key=source_object_key,
        descriptor_length=descriptor_length,
        descriptor_norm=descriptor_norm,
        wta_k=wta_k,
        roi_payload=roi_payload,
    )
    response_values = [float(item["response"]) for item in feature_items]
    search_roi_summary = (
        build_search_roi_summary(search_roi)
        if search_roi is not None
        else {"search_roi_source": "full-image"}
    )
    outputs: dict[str, object] = {
        "features": features_payload,
        "summary": build_value_payload(
            {
                "count": len(feature_items),
                "max_features": max_features,
                "scale_factor": scale_factor,
                "level_count": level_count,
                "edge_threshold": edge_threshold,
                "first_level": first_level,
                "wta_k": wta_k,
                "score_type": score_type,
                "patch_size": patch_size,
                "fast_threshold": fast_threshold,
                "descriptor_length": descriptor_length,
                "descriptor_norm": descriptor_norm,
                "use_roi_mask": use_roi_mask,
                "feature_id_prefix": feature_id_prefix,
                "mean_response": round(sum(response_values) / len(response_values), 6)
                if response_values
                else None,
                "max_response": round(max(response_values), 6)
                if response_values
                else None,
                "min_response": round(min(response_values), 6)
                if response_values
                else None,
                "roi_id": roi_payload["roi_id"] if roi_payload is not None else None,
                "roi_kind": roi_payload["roi_kind"]
                if roi_payload is not None
                else None,
                **search_roi_summary,
            }
        ),
    }
    outputs.update(
        request.vision.panel(
            image_payload=image_payload,
            title="ORB Keypoints",
            artifact_name="orb-keypoints-debug-preview",
            overlays=_build_keypoint_overlays(
                feature_items, roi_payload=roi_payload, search_roi=search_roi
            ),
            interaction=_build_orb_keypoints_interaction(
                max_features=max_features,
                scale_factor=scale_factor,
                level_count=level_count,
                edge_threshold=edge_threshold,
                patch_size=patch_size,
                fast_threshold=fast_threshold,
            ),
        )
    )
    return outputs


def _build_orb_keypoints_interaction(
    *,
    max_features: int,
    scale_factor: float,
    level_count: int,
    edge_threshold: int,
    patch_size: int,
    fast_threshold: int,
) -> dict[str, object]:
    """声明 ORB Keypoints 在图片面板中的调参能力。"""

    return build_debug_panel_interaction(
        tools=[
            build_interaction_tool("rect", "参考区域", ["search_bbox_xyxy"]),
        ],
        controls=[
            build_numeric_control(
                "max_features",
                "Max Features",
                max_features,
                min_value=10.0,
                max_value=5000.0,
                step=10.0,
            ),
            build_numeric_control(
                "scale_factor",
                "Scale Factor",
                scale_factor,
                min_value=1.01,
                max_value=2.5,
                step=0.01,
            ),
            build_numeric_control(
                "level_count",
                "Level Count",
                level_count,
                min_value=1.0,
                max_value=16.0,
                step=1.0,
            ),
            build_numeric_control(
                "edge_threshold",
                "Edge Threshold",
                edge_threshold,
                min_value=0.0,
                max_value=128.0,
                step=1.0,
            ),
            build_numeric_control(
                "patch_size",
                "Patch Size",
                patch_size,
                min_value=2.0,
                max_value=128.0,
                step=1.0,
            ),
            build_numeric_control(
                "fast_threshold",
                "FAST Threshold",
                fast_threshold,
                min_value=0.0,
                max_value=255.0,
                step=1.0,
            ),
        ],
    )


def _build_keypoint_overlays(
    feature_items: list[dict[str, object]],
    *,
    roi_payload: dict[str, object] | None,
    search_roi: ResolvedSearchRoi | None,
) -> list[dict[str, object]]:
    """把 ORB 关键点和可选 ROI 转换为图片面板 overlay。"""

    overlays: list[dict[str, object]] = []
    if search_roi is not None and roi_payload is None:
        search_roi_overlay = build_search_roi_overlay(search_roi)
        if search_roi_overlay is not None:
            overlays.append(search_roi_overlay)
    if roi_payload is not None:
        polygon_xy = roi_payload.get("polygon_xy")
        if isinstance(polygon_xy, list) and len(polygon_xy) >= 3:
            overlays.append(
                build_polygon_overlay(
                    overlay_id=str(roi_payload.get("roi_id") or "roi-mask"),
                    label=str(roi_payload.get("display_name") or "ROI mask"),
                    polygon_xy=polygon_xy,
                )
            )
        else:
            overlays.append(
                build_bbox_overlay(
                    overlay_id=str(roi_payload.get("roi_id") or "roi-mask"),
                    label=str(roi_payload.get("display_name") or "ROI mask"),
                    bbox_xyxy=[float(value) for value in roi_payload["bbox_xyxy"]],
                )
            )
    for feature_item in feature_items[:500]:
        point_xy = feature_item.get("point_xy")
        if not isinstance(point_xy, list) or len(point_xy) < 2:
            continue
        feature_index = int(feature_item.get("feature_index", len(overlays) + 1))
        radius = max(2.0, float(feature_item.get("size", 4.0)) / 2.0)
        overlays.append(
            build_circle_overlay(
                overlay_id=str(
                    feature_item.get("feature_id") or f"feature-{feature_index}"
                ),
                label=str(feature_item.get("feature_id") or f"feature {feature_index}"),
                center_x=float(point_xy[0]),
                center_y=float(point_xy[1]),
                radius=radius,
            )
        )
    return overlays
