"""自动标注使用项目内已启动的异步模型部署。"""

from math import degrees, isfinite
from uuid import NAMESPACE_URL, uuid5

from pycocotools import mask as coco_mask
from sqlalchemy import select

from backend.contracts.annotations import AnnotationObject, Draft, Rules
from backend.service.application.annotations import digest
from backend.service.application.annotations_rle import uncompress_rle
from backend.service.application.deployments.deployment_instance_service import (
    SqlAlchemyDeploymentInstanceService,
)
from backend.service.application.deployments.published_inference_gateway import (
    PublishedInferenceRequest,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ServiceError,
)
from backend.service.application.runtime.targets.runtime_target import (
    serialize_runtime_target_snapshot,
)
from backend.service.application.runtime.tasks.task_prediction_runtime import (
    build_prediction_request_from_payload,
)
from backend.service.domain.annotations import validate_draft
from backend.service.domain.deployments.deployment_runtime_configuration import (
    serialize_deployment_runtime_configuration,
)
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentInstanceRecord as Deployment,
)
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentRuntimeStateRecord as Runtime,
)
from backend.service.infrastructure.persistence.model_orm import (
    ModelRecord,
)

DEPLOYMENT_TASK_TYPES = {
    "classification",
    "detection",
    "segmentation",
    "obb",
    "pose",
    "anomaly",
}


class AutoAnnotationDeployments:
    """发现匹配作业的来源，并在派发前重新解析部署快照。"""

    def __init__(self, factory, storage):
        """为固定数据库与对象存储创建来源适配器。"""
        self.factory = factory
        self.service = SqlAlchemyDeploymentInstanceService(
            session_factory=factory, dataset_storage=storage
        )

    def sources(self, job, offset, limit):
        """查询本项目内所有匹配任务类型的活跃模型部署，运行中实例优先排列。"""
        if job["task_type"] not in DEPLOYMENT_TASK_TYPES:
            return []
        query = (
            select(Deployment.deployment_instance_id)
            .join(ModelRecord, ModelRecord.model_id == Deployment.model_id)
            .where(
                Deployment.project_id == job["project_id"],
                ModelRecord.task_type == job["task_type"],
                Deployment.status == "active",
            )
            .order_by(Deployment.display_name, Deployment.deployment_instance_id)
        )
        with self.factory.create_session() as session:
            ids = list(session.scalars(query))
        result = []
        for deployment_id in ids:
            try:
                source, _ = self.resolve(job, deployment_id)
            except ServiceError:
                continue
            result.append(source)
        result.sort(
            key=lambda item: (
                0 if item.get("ready") else 1,
                str(item.get("name") or ""),
                str(item.get("deployment_instance_id") or ""),
            )
        )
        return result[offset : offset + limit]

    def resolve(self, job, deployment_id):
        """返回公开版本摘要和单次内部执行配置，同步或异步通道运行中均视为就绪。"""
        deployment, process = self.service.resolve_visible_process_context(
            deployment_id, visible_project_ids=(job["project_id"],)
        )
        target = process.runtime_target
        if (
            deployment.status != "active"
            or target.task_type != job["task_type"]
            or target.task_type not in DEPLOYMENT_TASK_TYPES
        ):
            raise InvalidRequestError("当前部署与标注作业类型不兼容")
        with self.factory.create_session() as session:
            async_state = session.get(Runtime, (deployment_id, "async"))
            sync_state = session.get(Runtime, (deployment_id, "sync"))
            async_running = bool(
                async_state
                and async_state.desired_state == async_state.observed_state == "running"
            )
            sync_running = bool(
                sync_state
                and sync_state.desired_state == sync_state.observed_state == "running"
            )
        has_labels = bool(target.labels)
        available_modes = [
            mode
            for mode, is_running in (("sync", sync_running), ("async", async_running))
            if is_running
        ]
        ready = (async_running or sync_running) and has_labels
        if async_running or sync_running:
            runtime_state = "running"
        elif sync_state and sync_state.observed_state != "stopped":
            runtime_state = sync_state.observed_state
        elif async_state:
            runtime_state = async_state.observed_state
        else:
            runtime_state = "stopped"
        summary = {
            "kind": "deployment",
            "deployment_instance_id": deployment_id,
            "name": deployment.display_name,
            "model_version_id": target.model_version_id,
            "model_build_id": target.model_build_id,
            "task_type": target.task_type,
            "device": target.device_name,
            "backend": target.runtime_backend,
            "labels": list(target.labels),
            "ready": ready,
            "sync_ready": sync_running and has_labels,
            "async_ready": async_running and has_labels,
            "available_modes": available_modes,
            "runtime_state": runtime_state,
            "revision": digest(
                {
                    "target": serialize_runtime_target_snapshot(target),
                    "configuration": serialize_deployment_runtime_configuration(
                        process.runtime_configuration
                    ),
                }
            ),
        }
        if target.task_type == "anomaly":
            thresholds = (target.model_config or {}).get("anomaly_thresholds")
            if isinstance(thresholds, dict):
                if thresholds.get("image_threshold") is not None:
                    summary["decision_threshold"] = float(thresholds["image_threshold"])
                if thresholds.get("pixel_threshold") is not None:
                    summary["pixel_threshold"] = float(thresholds["pixel_threshold"])
        return summary, process

    def verified_runtime(self, job, source):
        """同时取得已校验的部署配置和当前通道状态，供每张图片派发时选择。"""
        current, process = self.resolve(job, source["deployment_instance_id"])
        if current["revision"] != source["revision"]:
            raise ResourceConflictError("模型部署版本或运行配置已变化")
        if not current["ready"]:
            raise ResourceConflictError("模型部署已停止或不可用，请先启动同步或异步推理通道")
        return current, process

    def verify(self, job, source):
        """拒绝已修改版本或已停止的部署。"""
        _, process = self.verified_runtime(job, source)
        return process

    @staticmethod
    def predict(client, process, *, task_type, config, image_key):
        """由已有异步网关执行部署，不启动或停止共享部署。"""
        payload: dict[str, object] = {
            "input_uri": image_key,
            "save_result_image": False,
        }
        if task_type == "classification":
            payload["top_k"] = 1
        elif task_type == "anomaly":
            payload["gray_zone_margin"] = 0.0
        else:
            payload["score_threshold"] = config["score_threshold"]
            if task_type == "segmentation":
                payload["mask_threshold"] = 0.5
            elif task_type == "pose":
                # 传入 0.0 保留低分点以便按规则划分可见/遮挡/未标注状态。
                payload["keypoint_confidence_threshold"] = 0.0
        request = build_prediction_request_from_payload(
            task_type=task_type,
            payload=payload,
        )
        result = client.execute_inference(
            process_config=process, request=request, owner_id=config["owner_id"]
        )
        return result.get("execution_result")


def _clamp_bbox_xyxy(points: object, width: int, height: int) -> tuple[float, float, float, float]:
    """校验并把 xyxy 框坐标裁剪到图像边界内，返回 xywh 元组。"""
    if (
        not isinstance(points, (list, tuple))
        or len(points) != 4
        or any(
            type(point) not in (int, float) or not isfinite(point)
            for point in points
        )
    ):
        raise InvalidRequestError("模型检测框格式无效")
    left = max(0.0, min(float(width), float(points[0])))
    top = max(0.0, min(float(height), float(points[1])))
    right = max(0.0, min(float(width), float(points[2])))
    bottom = max(0.0, min(float(height), float(points[3])))
    if right <= left or bottom <= top:
        raise InvalidRequestError("模型检测框宽或高无效")
    return (left, top, right - left, bottom - top)


def _extract_segments(raw_segments: object, width: int, height: int) -> list[list[float]]:
    """规范化分割轮廓点序列并过滤退化多边形。"""
    if not isinstance(raw_segments, (list, tuple)):
        return []
    polygons: list[list[float]] = []
    for ring in raw_segments:
        if not isinstance(ring, (list, tuple)) or len(ring) < 3:
            continue
        flat: list[float] = []
        valid_ring = True
        for pt in ring:
            if (
                not isinstance(pt, (list, tuple))
                or len(pt) != 2
                or any(type(v) not in (int, float) or not isfinite(v) for v in pt)
            ):
                valid_ring = False
                break
            flat.append(max(0.0, min(float(width), float(pt[0]))))
            flat.append(max(0.0, min(float(height), float(pt[1]))))
        if not valid_ring or len(flat) < 6:
            continue
        area = sum(
            flat[i] * flat[(i + 3) % len(flat)] - flat[(i + 2) % len(flat)] * flat[i + 1]
            for i in range(0, len(flat), 2)
        )
        if abs(area) > 0.001:
            polygons.append(flat)
    return polygons


def _extract_rle(raw_rle: object, width: int, height: int) -> dict[str, object] | None:
    """将部署可能返回的 COCO RLE 统一为非负整数列表形式。"""
    if not isinstance(raw_rle, dict):
        return None
    size = raw_rle.get("size")
    counts = raw_rle.get("counts")
    if not isinstance(size, (list, tuple)) or len(size) != 2:
        raise InvalidRequestError("模型掩膜尺寸无效")
    if [int(size[0]), int(size[1])] != [height, width]:
        raise InvalidRequestError("模型掩膜尺寸与原图不一致")
    if isinstance(counts, str):
        return uncompress_rle({"size": [height, width], "counts": counts})
    if isinstance(counts, list) and all(type(n) is int and n >= 0 for n in counts):
        return {"size": [height, width], "counts": list(counts)}
    raise InvalidRequestError("模型掩膜 RLE 格式无效")


def _extract_keypoints(
    raw_keypoints: object,
    expected_count: int,
    width: int,
    height: int,
) -> list[tuple[float, float, int]]:
    """按作业骨架点序转换模型关键点坐标与可见性标记（0/1/2）。"""
    if not isinstance(raw_keypoints, (list, tuple)) or len(raw_keypoints) != expected_count:
        raise InvalidRequestError("模型输出关键点数量与作业骨架规则不一致")
    points: list[tuple[float, float, int]] = []
    for kp in raw_keypoints:
        if not isinstance(kp, dict):
            raise InvalidRequestError("模型关键点格式无效")
        x, y = kp.get("x"), kp.get("y")
        conf = kp.get("confidence")
        if (
            type(x) not in (int, float)
            or not isfinite(x)
            or type(y) not in (int, float)
            or not isfinite(y)
        ):
            raise InvalidRequestError("模型关键点坐标无效")
        conf_val = float(conf) if type(conf) in (int, float) and isfinite(conf) else None
        if (float(x) == 0.0 and float(y) == 0.0 and (conf_val is None or conf_val < 0.05)) or (
            conf_val is not None and conf_val <= 0.0
        ):
            points.append((0.0, 0.0, 0))
        else:
            cx = max(0.0, min(float(width), float(x)))
            cy = max(0.0, min(float(height), float(y)))
            vis = 2 if (conf_val is None or conf_val >= 0.5) else 1
            points.append((cx, cy, vis))
    return points


def predict_published_sample(gateway, *, task_type, deployment_id, image_key, score_threshold, runtime_mode):
    """单图预览与批量任务共用已启动部署、受管图片输入和各任务的推理参数。"""
    request = PublishedInferenceRequest(
        task_type=task_type,
        deployment_instance_id=deployment_id,
        image_payload={"transport_kind": "storage", "object_key": image_key},
        score_threshold=None if task_type == "anomaly" else score_threshold,
        top_k=1 if task_type == "classification" else None,
        mask_threshold=0.5 if task_type == "segmentation" else None,
        keypoint_confidence_threshold=0.0 if task_type == "pose" else None,
        gray_zone_margin=0.0 if task_type == "anomaly" else None,
        runtime_mode=runtime_mode,
        auto_start_process=False,
        save_result_image=False,
    )
    return published_result_to_raw(gateway.infer(request))


def published_result_to_raw(result) -> dict[str, object]:
    """将 PublishedInferenceResult 转换为 normalize_candidates 消费的标准字典。"""
    if isinstance(result, dict):
        return result
    return {
        "image_width": getattr(result, "image_width", 0),
        "image_height": getattr(result, "image_height", 0),
        "detections": list(getattr(result, "detections", ()) or ()),
        "top_category": getattr(result, "top_category", None),
        "instances": list(getattr(result, "instances", ()) or ()),
        "anomaly": getattr(result, "anomaly", None),
    }


def _normalize_anomaly_candidates(
    result: dict[str, object],
    *,
    run_id: str,
    sample: dict[str, object],
    config: dict[str, object],
    rules: Rules,
    width: int,
    height: int,
) -> list[dict[str, object]]:
    """将异常检测推理结果转换为符合 anomaly 草稿规则的候选列表。"""
    anomaly_data = result.get("anomaly") if isinstance(result.get("anomaly"), dict) else result
    raw_score = anomaly_data.get("anomaly_score")
    if (
        type(raw_score) not in (int, float)
        or not isfinite(raw_score)
        or not (0.0 <= float(raw_score) <= 1.0)
    ):
        raise InvalidRequestError("异常检测模型输出的 anomaly_score 无效")
    anomaly_score = float(raw_score)
    is_anomalous = bool(anomaly_data.get("is_anomalous"))
    verdict = str(anomaly_data.get("verdict") or ("anomaly" if is_anomalous else "normal"))
    decision_threshold = float(anomaly_data.get("decision_threshold", 0.5))
    pixel_threshold = float(anomaly_data.get("pixel_threshold", 0.5))

    mapping = config["mapping"]
    defect_category_id = mapping.get("1")
    if defect_category_id is None:
        defect_category_id = next(
            (val for val in mapping.values() if val is not None),
            None,
        )

    if not is_anomalous:
        identifier = "pred-" + uuid5(NAMESPACE_URL, f"{run_id}:{sample['id']}:verdict").hex
        return [
            {
                "id": identifier,
                "kind": "anomaly_verdict",
                "is_anomalous": False,
                "verdict": "normal",
                "anomaly_score": anomaly_score,
                "decision_threshold": decision_threshold,
                "pixel_threshold": pixel_threshold,
                "object": None,
                "model_category_id": 0,
                "model_label": "normal",
                "score": anomaly_score,
                "score_kind": "anomaly_score",
                "state": "pending",
            }
        ]

    raw_regions = anomaly_data.get("defect_regions")
    if raw_regions is None:
        raw_regions = []
    if not isinstance(raw_regions, list) or len(raw_regions) > 500:
        raise InvalidRequestError("异常检测模型 defect_regions 格式无效或超过 500 个")

    candidates: list[dict[str, object]] = []
    if defect_category_id is not None:
        for index, region in enumerate(raw_regions):
            if not isinstance(region, dict):
                continue
            polygons: list[list[float]] = []
            raw_poly = region.get("polygon")
            if isinstance(raw_poly, (list, tuple)) and len(raw_poly) >= 3:
                polygons = _extract_segments([raw_poly], width, height)
            if not polygons and region.get("bbox_xyxy") is not None:
                try:
                    left, top, bw, bh = _clamp_bbox_xyxy(
                        region.get("bbox_xyxy"), width, height
                    )
                    right = left + bw
                    bottom = top + bh
                    polygons = [[left, top, right, top, right, bottom, left, bottom]]
                except InvalidRequestError:
                    polygons = []
            if not polygons:
                continue
            region_score = region.get("max_score", anomaly_score)
            score_val = (
                float(region_score)
                if type(region_score) in (int, float)
                and isfinite(region_score)
                and 0.0 <= float(region_score) <= 1.0
                else anomaly_score
            )
            identifier = (
                "pred-" + uuid5(NAMESPACE_URL, f"{run_id}:{sample['id']}:{index}").hex
            )
            obj = AnnotationObject(
                id=identifier,
                category_id=int(defect_category_id),
                bbox=None,
                polygons=polygons,
                rle=None,
                keypoints=[],
                rotation=0.0,
            )
            candidates.append(
                {
                    "id": identifier,
                    "kind": "anomaly_region",
                    "is_anomalous": True,
                    "verdict": verdict,
                    "anomaly_score": anomaly_score,
                    "decision_threshold": decision_threshold,
                    "pixel_threshold": pixel_threshold,
                    "object": obj.model_dump(mode="json"),
                    "model_category_id": 1,
                    "model_label": "anomaly",
                    "score": score_val,
                    "score_kind": "anomaly_score",
                    "state": "pending",
                }
            )

    if not candidates:
        identifier = "pred-" + uuid5(NAMESPACE_URL, f"{run_id}:{sample['id']}:verdict").hex
        candidates.append(
            {
                "id": identifier,
                "kind": "anomaly_verdict",
                "is_anomalous": True,
                "verdict": verdict,
                "anomaly_score": anomaly_score,
                "decision_threshold": decision_threshold,
                "pixel_threshold": pixel_threshold,
                "object": None,
                "model_category_id": 1,
                "model_label": "anomaly",
                "score": anomaly_score,
                "score_kind": "anomaly_score",
                "state": "pending",
            }
        )

    validate_draft(
        Draft(
            objects=[
                AnnotationObject.model_validate(item["object"])
                for item in candidates
                if item.get("object") is not None
            ],
            is_anomalous=True,
        ),
        "anomaly",
        rules,
        width,
        height,
    )
    return candidates


def normalize_candidates(result, *, run_id, sample, config, job):
    """保留模型类别与分数，按任务契约校验原图几何。"""
    if not isinstance(result, dict) or (
        result.get("image_width"),
        result.get("image_height"),
    ) != (sample["width"], sample["height"]):
        raise InvalidRequestError("模型结果尺寸与固定样本不一致")
    task_type = job["task_type"]
    width, height = int(sample["width"]), int(sample["height"])
    rules = Rules.model_validate(job["rules"])
    if task_type == "anomaly":
        return _normalize_anomaly_candidates(
            result,
            run_id=run_id,
            sample=sample,
            config=config,
            rules=rules,
            width=width,
            height=height,
        )
    classification = task_type == "classification"
    if classification:
        output = result.get("top_category")
        if not isinstance(output, dict):
            raise InvalidRequestError("分类模型未返回有效类别")
        predictions = [output]
    elif task_type == "detection":
        predictions = result.get("detections")
        if not isinstance(predictions, list) or len(predictions) > 500:
            raise InvalidRequestError("检测输出格式无效或候选超过 500 个")
    else:
        predictions = result.get("instances")
        if not isinstance(predictions, list) or len(predictions) > 500:
            raise InvalidRequestError("模型实例输出格式无效或候选超过 500 个")
    candidates = []
    mapping, labels = config["mapping"], config["source"]["labels"]
    for index, row in enumerate(predictions):
        if not isinstance(row, dict):
            raise InvalidRequestError("模型候选格式无效")
        model_category = row.get("class_id")
        score = row.get("probability" if classification else "score")
        if type(model_category) is not int or str(model_category) not in mapping:
            raise InvalidRequestError("模型返回未配置的类别")
        if (
            type(score) not in (float, int)
            or not isfinite(score)
            or not 0 <= score <= 1
        ):
            raise InvalidRequestError("模型分数无效")
        category_id = mapping[str(model_category)]
        raw_thresh = config.get("score_threshold")
        thresh = 0.0 if raw_thresh is None else float(raw_thresh)
        if category_id is None or score < thresh:
            continue

        bbox = None
        polygons: list[list[float]] = []
        rle = None
        keypoints: list[tuple[float, float, int]] = []
        rotation = 0.0

        if task_type == "detection":
            bbox = _clamp_bbox_xyxy(row.get("bbox_xyxy"), width, height)
        elif task_type == "segmentation":
            polygons = _extract_segments(row.get("segments"), width, height)
            rle = _extract_rle(row.get("mask_rle"), width, height)
            if not polygons and rle is None:
                raise InvalidRequestError("实例分割模型未返回有效轮廓或掩膜")
            if row.get("bbox_xyxy") is not None:
                bbox = _clamp_bbox_xyxy(row.get("bbox_xyxy"), width, height)
            elif rle is not None:
                fr_obj = coco_mask.frPyObjects(rle, height, width)
                bbox = tuple(float(v) for v in coco_mask.toBbox(fr_obj))
        elif task_type == "obb":
            xywhr = row.get("bbox_xywhr")
            if (
                not isinstance(xywhr, (list, tuple))
                or len(xywhr) != 5
                or any(type(v) not in (int, float) or not isfinite(v) for v in xywhr)
            ):
                raise InvalidRequestError("旋转框模型输出格式无效")
            cx, cy, w, h, angle_rad = [float(v) for v in xywhr]
            if w <= 0 or h <= 0:
                raise InvalidRequestError("旋转框宽高必须大于零")
            bbox = (cx - w / 2.0, cy - h / 2.0, w, h)
            rotation = degrees(angle_rad)
        elif task_type == "pose":
            bbox = _clamp_bbox_xyxy(row.get("bbox_xyxy"), width, height)
            keypoints = _extract_keypoints(
                row.get("keypoints"), len(rules.keypoint_names), width, height
            )

        identifier = (
            "pred-" + uuid5(NAMESPACE_URL, f"{run_id}:{sample['id']}:{index}").hex
        )
        obj = AnnotationObject(
            id=identifier,
            category_id=category_id,
            bbox=bbox,
            polygons=polygons,
            rle=rle,
            keypoints=keypoints,
            rotation=rotation,
        )
        candidates.append(
            {
                "id": identifier,
                "object": obj.model_dump(mode="json"),
                "model_category_id": model_category,
                "model_label": labels[model_category]
                if 0 <= model_category < len(labels)
                else str(model_category),
                "score": float(score),
                "score_kind": "probability" if classification else "confidence",
                "state": "pending",
            }
        )
    validate_draft(
        Draft(
            objects=[
                AnnotationObject.model_validate(item["object"]) for item in candidates
            ]
        ),
        task_type,
        rules,
        width,
        height,
    )
    return candidates
