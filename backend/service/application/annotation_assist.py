"""编辑器内嵌 AI 候选与单次无状态交互式辅助应用服务。"""

from __future__ import annotations

import base64
from math import isfinite
from time import perf_counter
from uuid import uuid4

from pycocotools import mask as coco_mask

from backend.contracts.annotations import AnnotationObject, Draft, Rules
from backend.contracts.auto_annotations import (
    InteractiveAssistPredictRequest,
    SampleQuickPredictRequest,
)
from backend.service.application.annotations import digest
from backend.service.application.annotations_rle import uncompress_rle
from backend.service.application.auto_annotation_workflows import (
    AutoAnnotationWorkflows,
    _guess_media_type,
    materialize_annotation_workflow_result,
    _normalize_polygons,
    _polygon_bounds,
    encode_workflow_text_input_binding,
    summarize_runtime_model_sessions,
)
from backend.service.application.auto_annotations import AutoAnnotationService
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ResourceNotFoundError,
)
from backend.service.application.workflows.execution_cleanup import (
    WORKFLOW_EXECUTION_CLEANUP_ITEMS_KEY,
    WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_TREE,
)
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
)
from backend.service.domain.annotations import validate_draft
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
)

INTERACTIVE_ASSIST_TYPES = {"detection", "segmentation"}
PROMPT_REGIONS_PAYLOAD_TYPES = {"prompt-regions.v1"}
MAX_ASSIST_PREVIEW_OBJECTS = 200


def _clamp_bbox_to_image(
    bbox: tuple[float, float, float, float], width: int, height: int
) -> tuple[float, float, float, float]:
    """将归一化或边界贴边造成的微小浮点溢出裁剪到原图尺寸内。"""
    x, y, w, h = bbox
    x1 = max(0.0, min(float(width), float(x)))
    y1 = max(0.0, min(float(height), float(y)))
    x2 = max(0.0, min(float(width), float(x) + float(w)))
    y2 = max(0.0, min(float(height), float(y) + float(h)))
    if x2 <= x1 or y2 <= y1:
        raise InvalidRequestError("辅助预测生成的边界框面积无效")
    return (x1, y1, x2 - x1, y2 - y1)


class AnnotationAssistService:
    """在严格版本与 worker 代次校验下执行单次交互式 AI 辅助与单图预标。"""

    def __init__(self, factory, storage: LocalDatasetStorage) -> None:
        self.factory = factory
        self.storage = storage
        self.workflows = AutoAnnotationWorkflows(factory, storage)

    def _summarize_assist_runtime(
        self, unit: SqlAlchemyUnitOfWork, runtime
    ) -> dict[str, object] | None:
        """抽取同时具备图像、prompt-regions.v1 与输出结果绑定的交互式 Workflow 应用摘要。"""
        revision_id = runtime.active_revision_id or runtime.desired_revision_id
        revision = (
            unit.workflow_runtime.get_workflow_runtime_revision(revision_id)
            if revision_id
            else None
        )
        version = (
            unit.workflow_runtime.get_workflow_app_version(
                revision.workflow_app_version_id
            )
            if revision is not None
            else None
        )
        contract: dict[str, object] = {}
        if version is not None and version.contract_snapshot_object_key:
            contract = self.workflows._load_contract(
                version.contract_snapshot_object_key
            )
        raw_inputs = (
            contract.get("inputs")
            if isinstance(contract.get("inputs"), list)
            else []
        )
        raw_outputs = (
            contract.get("outputs")
            if isinstance(contract.get("outputs"), list)
            else []
        )

        image_inputs: list[dict[str, object]] = []
        prompt_inputs: list[dict[str, object]] = []
        text_inputs: list[dict[str, object]] = []
        for item in raw_inputs:
            if not isinstance(item, dict):
                continue
            binding_id = str(item.get("binding_id") or "")
            if not binding_id:
                continue
            payload_type = str(item.get("payload_type_id") or "")
            binding_kind = str(item.get("binding_kind") or "")
            entry = {
                "binding_id": binding_id,
                "label": str(item.get("display_name") or item.get("label") or binding_id),
                "payload_type_id": payload_type,
                "required": bool(item.get("required", True)),
            }
            if binding_kind == "image" or payload_type.startswith("image"):
                image_inputs.append(entry)
            elif (
                payload_type in PROMPT_REGIONS_PAYLOAD_TYPES
                or binding_kind in {"prompt", "prompt_regions"}
            ):
                prompt_inputs.append(entry)
            else:
                text_inputs.append(entry)

        outputs = [
            {
                "binding_id": str(item.get("binding_id") or ""),
                "label": str(
                    item.get("display_name")
                    or item.get("label")
                    or item.get("binding_id")
                    or ""
                ),
                "payload_type_id": str(item.get("payload_type_id") or ""),
            }
            for item in raw_outputs
            if isinstance(item, dict) and item.get("binding_id")
        ]

        if not image_inputs or not prompt_inputs or not outputs:
            return None

        worker_epoch = getattr(runtime, "worker_instance_id", None)
        ready = (
            runtime.desired_state == "running"
            and runtime.observed_state == "running"
            and bool(runtime.active_revision_id)
            and version is not None
            and bool(worker_epoch)
        )
        return {
            "kind": "workflow-app",
            "workflow_runtime_id": runtime.workflow_runtime_id,
            "application_id": runtime.application_id,
            "name": runtime.display_name,
            "workflow_app_version_id": (
                version.workflow_app_version_id if version else None
            ),
            "display_version": version.display_version if version else None,
            "revision_id": runtime.active_revision_id,
            "generation": runtime.revision_generation,
            "worker_epoch": worker_epoch,
            "runtime_state": runtime.observed_state,
            "model_sessions": summarize_runtime_model_sessions(runtime),
            "image_inputs": image_inputs,
            "prompt_inputs": prompt_inputs,
            "text_inputs": text_inputs,
            "outputs": outputs,
            "ready": ready,
            "revision": digest(
                {
                    "workflow_runtime_id": runtime.workflow_runtime_id,
                    "active_revision_id": runtime.active_revision_id,
                    "generation": runtime.revision_generation,
                    "worker_epoch": worker_epoch,
                    "snapshot_fingerprint": runtime.loaded_snapshot_fingerprint
                    or (revision.expected_snapshot_fingerprint if revision else None),
                    "contract_fingerprint": version.contract_fingerprint
                    if version
                    else None,
                }
            ),
        }

    def assist_sources(
        self, job: dict, *, offset: int = 0, limit: int = 20
    ) -> list[dict[str, object]]:
        """发现当前项目下支持交互式视觉提示的 Workflow 应用（绝不代为启停）。"""
        if job["task_type"] not in INTERACTIVE_ASSIST_TYPES:
            return []
        unit = SqlAlchemyUnitOfWork(self.factory.create_session())
        try:
            runtimes = unit.workflow_runtime.list_workflow_app_runtimes(
                job["project_id"]
            )
            sorted_runtimes = sorted(
                runtimes,
                key=lambda item: (item.display_name, item.workflow_runtime_id),
            )
            items: list[dict[str, object]] = []
            for runtime in sorted_runtimes:
                summary = self._summarize_assist_runtime(unit, runtime)
                if summary is not None:
                    items.append(summary)
            return items[offset : offset + limit]
        finally:
            unit.close()

    def _resolve_assist_runtime(
        self, job: dict, workflow_runtime_id: str
    ) -> dict[str, object]:
        """校验项目可见性并返回支持交互提示的 Workflow 应用摘要。"""
        unit = SqlAlchemyUnitOfWork(self.factory.create_session())
        try:
            runtime = unit.workflow_runtime.get_visible_workflow_app_runtime(
                workflow_runtime_id,
                visible_project_ids=(job["project_id"],),
            )
            if runtime is None:
                raise ResourceNotFoundError("找不到指定的交互式辅助 Workflow 应用")
            summary = self._summarize_assist_runtime(unit, runtime)
            if summary is None:
                raise InvalidRequestError("所选 Workflow 应用未声明交互式提示输入接口")
            return summary
        finally:
            unit.close()

    def predict(
        self,
        job: dict,
        sample_id: str,
        body: InteractiveAssistPredictRequest,
        *,
        actor: str,
        runtime_service: object,
    ) -> dict[str, object]:
        """在严格版本、worker 代次及草稿修订校验下执行一次无状态交互式预测。"""
        if job["task_type"] not in INTERACTIVE_ASSIST_TYPES:
            raise InvalidRequestError("当前标注类型暂不支持交互式点选/框选 AI 辅助")

        with annotation_transaction(self.factory) as domain:
            current_job = domain.job(job["id"])
            sample = domain.sample(job["id"], sample_id)

        if sample["revision"] != body.expected_draft_revision:
            raise ResourceConflictError(
                "当前样本草稿已被保存或更新，请刷新后继续交互辅助",
                details={"reason": "draft_revision_conflict"},
            )
        if current_job["rules_revision"] != body.expected_rules_revision:
            raise ResourceConflictError(
                "作业标注规则已变更，请刷新后继续交互辅助",
                details={"reason": "rules_revision_conflict"},
            )

        rules = Rules.model_validate(current_job["rules"])
        enabled_categories = {
            category.id: category for category in rules.categories if category.enabled
        }
        target_category = enabled_categories.get(body.category_id)
        if target_category is None:
            raise InvalidRequestError("所选目标类别不存在或已禁用")

        width = int(sample["width"])
        height = int(sample["height"])
        self._validate_prompt_geometry(body, width=width, height=height)

        source = self._resolve_assist_runtime(current_job, body.workflow_runtime_id)
        if not source["ready"]:
            raise ResourceConflictError(
                "交互式辅助应用未启动，请先在应用页手动启动",
                details={"reason": "assist_source_not_ready"},
            )
        if source["revision"] != body.expected_source_revision:
            raise ResourceConflictError(
                "交互式辅助应用版本或运行配置已变化，请刷新后重试",
                details={"reason": "assist_source_changed"},
            )
        if (
            body.expected_worker_epoch is not None
            and source.get("worker_epoch") != body.expected_worker_epoch
        ):
            raise ResourceConflictError(
                "交互式辅助应用已重启，请刷新状态后重试",
                details={"reason": "assist_worker_restarted"},
            )

        if body.image_input not in {
            item["binding_id"] for item in source["image_inputs"]
        }:
            raise InvalidRequestError("所选图像输入不在当前辅助应用接口中")
        if body.prompt_input not in {
            item["binding_id"] for item in source["prompt_inputs"]
        }:
            raise InvalidRequestError("所选交互提示输入不在当前辅助应用接口中")
        if body.output_binding not in {
            item["binding_id"] for item in source["outputs"]
        }:
            raise InvalidRequestError("所选输出结果不在当前辅助应用接口中")
        declared_text = {item["binding_id"] for item in source["text_inputs"]}
        if not set(body.text_inputs) <= declared_text:
            raise InvalidRequestError("包含未声明的辅助应用额外文本输入")

        image_path = self.storage.resolve(sample["image_key"])
        if not image_path.is_file():
            raise ResourceNotFoundError("找不到标注样本原图文件")
        media_type = _guess_media_type(image_path)
        upload_root = (
            f"workflows/runtime-inputs/{current_job['project_id']}/"
            f"{body.workflow_runtime_id}/assist-{uuid4().hex}"
        )
        image_receipt = self.storage.write_immutable_object(
            object_prefix=upload_root,
            content=image_path.read_bytes(),
            media_type=media_type,
            extension=image_path.suffix.lstrip(".") or None,
        )
        source_image_ref = {
            "transport_kind": "storage",
            "object_key": image_receipt.metadata.object_key,
            "media_type": media_type,
            "width": width,
            "height": height,
        }

        prompt_items = self._build_prompt_items(
            body=body,
            category_name=target_category.name,
            upload_root=upload_root,
        )
        text_payload_types = {
            str(item["binding_id"]): str(item.get("payload_type_id") or "")
            for item in source.get("text_inputs", [])
            if isinstance(item, dict) and item.get("binding_id")
        }
        input_bindings: dict[str, object] = {
            **{
                key: encode_workflow_text_input_binding(
                    value, text_payload_types.get(key)
                )
                for key, value in body.text_inputs.items()
            },
            body.image_input: source_image_ref,
            body.prompt_input: {
                "source_image": {
                    "object_key": image_receipt.metadata.object_key,
                    "width": width,
                    "height": height,
                },
                "items": prompt_items,
            },
        }
        invoke_request = WorkflowRuntimeInvokeRequest(
            input_bindings=input_bindings,
            execution_metadata={
                "created_by": actor,
                "assist_job_id": current_job["id"],
                "assist_sample_id": sample_id,
                WORKFLOW_EXECUTION_CLEANUP_ITEMS_KEY: [
                    {
                        "resource_kind": WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_TREE,
                        "resource_id": upload_root,
                        "metadata": {},
                    }
                ],
            },
            expected_app_version_id=source["workflow_app_version_id"],
            expected_runtime_generation=source["generation"],
            expected_worker_instance_id=source["worker_epoch"],
        )

        started = perf_counter()
        invoke_result = runtime_service.invoke_workflow_app_runtime_with_response(
            body.workflow_runtime_id,
            invoke_request,
            created_by=actor,
            execution_acquisition_mode="reject",
        )
        elapsed_ms = round((perf_counter() - started) * 1000)

        outputs = materialize_annotation_workflow_result(
            invoke_result,
            expected_size=(width, height),
            dataset_storage=self.storage,
        )
        objects, scores, warnings = self._normalize_assist_outputs(
            outputs=outputs,
            output_binding=body.output_binding,
            task_type=current_job["task_type"],
            rules=rules,
            category_id=body.category_id,
            width=width,
            height=height,
        )
        return {
            "sample_id": sample_id,
            "draft_revision": sample["revision"],
            "rules_revision": current_job["rules_revision"],
            "source_revision": source["revision"],
            "worker_epoch": source["worker_epoch"],
            "elapsed_ms": elapsed_ms,
            "objects": [obj.model_dump(mode="json") for obj in objects],
            "scores": scores,
            "warnings": warnings,
        }

    def quick_predict(
        self,
        job: dict,
        sample_id: str,
        body: SampleQuickPredictRequest,
        *,
        actor: str,
        published_gateway,
        workflow_runtime_service,
    ) -> dict:
        """在编辑器内同步执行单图智能预标，直接返回对象列表供画布写入与微调。"""
        with annotation_transaction(self.factory) as domain:
            current_job = domain.job(job["id"])
            sample = domain.sample(job["id"], sample_id)

        if sample["revision"] != body.expected_draft_revision:
            raise ResourceConflictError(
                "当前样本草稿已更新，请先保存或刷新后再发起单图预标",
                details={"reason": "draft_revision_conflict"},
            )
        if current_job["rules_revision"] != body.expected_rules_revision:
            raise ResourceConflictError(
                "作业规则已变更，请刷新后重试单图预标",
                details={"reason": "rules_revision_conflict"},
            )

        auto_svc = AutoAnnotationService(self.factory, self.storage)
        config, _ = auto_svc._validate_run_config(
            current_job,
            source_kind=body.source_kind,
            deployment_instance_id=body.deployment_instance_id,
            workflow_runtime_id=body.workflow_runtime_id,
            source_revision=body.source_revision,
            image_input=body.image_input,
            text_inputs=dict(body.text_inputs),
            output_binding=body.output_binding,
            category_field=body.category_field,
            category_mapping=body.category_mapping,
            score_threshold=body.score_threshold,
            write_strategy="overwrite",
            rules_revision=body.expected_rules_revision,
            owner_id=None,
            grant={"kind": "user", "id": actor},
            workflow_owner_id=None,
            require_async_owner=False,
        )
        candidates, elapsed_ms = auto_svc.infer_single_sample_sync(
            job=current_job,
            sample=sample,
            config=config,
            actor=actor,
            published_gateway=published_gateway,
            workflow_runtime_service=workflow_runtime_service,
        )
        object_candidates = [c for c in candidates if c.get("object") is not None]
        payload: dict[str, object] = {
            "sample_id": sample_id,
            "draft_revision": sample["revision"],
            "rules_revision": current_job["rules_revision"],
            "objects": [c["object"] for c in object_candidates],
            "scores": [c.get("score") for c in object_candidates],
            "elapsed_ms": elapsed_ms,
            "warnings": [],
        }
        if current_job["task_type"] == "anomaly" and candidates:
            first = candidates[0]
            payload["is_anomalous"] = bool(first.get("is_anomalous"))
            payload["verdict"] = str(
                first.get("verdict")
                or ("anomaly" if first.get("is_anomalous") else "normal")
            )
            payload["anomaly_score"] = first.get("anomaly_score")
            payload["decision_threshold"] = first.get("decision_threshold")
        return payload

    def _validate_prompt_geometry(
        self,
        body: InteractiveAssistPredictRequest,
        *,
        width: int,
        height: int,
    ) -> None:
        """确保交互式提示坐标均为有限数值且处于原图像素范围内。"""
        if body.prompt_kind == "point":
            for pt in body.points:
                if (
                    not isfinite(pt.x)
                    or not isfinite(pt.y)
                    or not (0.0 <= pt.x <= width and 0.0 <= pt.y <= height)
                ):
                    raise InvalidRequestError("点提示坐标超出原图范围")
        elif body.prompt_kind == "box" and body.bbox_xyxy is not None:
            x1, y1, x2, y2 = body.bbox_xyxy
            if (
                not all(isfinite(value) for value in body.bbox_xyxy)
                or x1 < 0.0
                or y1 < 0.0
                or x2 > width
                or y2 > height
            ):
                raise InvalidRequestError("框提示坐标超出原图范围")
        elif body.prompt_kind == "polygon" and body.polygon_xy is not None:
            for pt in body.polygon_xy:
                if (
                    not isfinite(pt[0])
                    or not isfinite(pt[1])
                    or not (0.0 <= pt[0] <= width and 0.0 <= pt[1] <= height)
                ):
                    raise InvalidRequestError("多边形提示顶点超出原图范围")

    def _build_prompt_items(
        self,
        *,
        body: InteractiveAssistPredictRequest,
        category_name: str,
        upload_root: str,
    ) -> list[dict[str, object]]:
        """把交互请求转换为标准 prompt-regions.v1 items 数组。"""
        if body.prompt_kind == "point":
            return [
                {
                    "prompt_id": "assist-1",
                    "prompt_kind": "point",
                    "display_name": category_name,
                    "point_xy": [float(pt.x), float(pt.y)],
                    "point_label": pt.label,
                }
                for pt in body.points
            ]
        if body.prompt_kind == "box" and body.bbox_xyxy is not None:
            return [
                {
                    "prompt_id": "assist-1",
                    "prompt_kind": "box",
                    "display_name": category_name,
                    "bbox_xyxy": [float(value) for value in body.bbox_xyxy],
                }
            ]
        if body.prompt_kind == "polygon" and body.polygon_xy is not None:
            return [
                {
                    "prompt_id": "assist-1",
                    "prompt_kind": "polygon",
                    "display_name": category_name,
                    "polygon_xy": [
                        [float(pt[0]), float(pt[1])] for pt in body.polygon_xy
                    ],
                }
            ]
        if body.prompt_kind == "mask" and body.mask_base64:
            raw_b64 = body.mask_base64
            if "," in raw_b64 and raw_b64.startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            try:
                mask_bytes = base64.b64decode(raw_b64, validate=True)
            except Exception as exc:
                raise InvalidRequestError("掩膜提示 Base64 格式无效") from exc
            receipt = self.storage.write_immutable_object(
                object_prefix=f"{upload_root}/mask",
                content=mask_bytes,
                media_type="image/png",
                extension="png",
            )
            return [
                {
                    "prompt_id": "assist-1",
                    "prompt_kind": "mask",
                    "display_name": category_name,
                    "mask_image": {
                        "transport_kind": "storage",
                        "object_key": receipt.metadata.object_key,
                        "media_type": "image/png",
                    },
                }
            ]
        raise InvalidRequestError("不支持的交互提示类型")

    def _normalize_assist_outputs(
        self,
        *,
        outputs: dict[str, object],
        output_binding: str,
        task_type: str,
        rules: Rules,
        category_id: int,
        width: int,
        height: int,
    ) -> tuple[list[AnnotationObject], list[float | None], list[str]]:
        """把辅助应用输出规范化为编辑器预览 AnnotationObject 列表。"""
        if output_binding not in outputs:
            raise InvalidRequestError("辅助应用未返回指定的输出结果")
        payload = outputs[output_binding]
        if not isinstance(payload, dict):
            raise InvalidRequestError("辅助应用输出格式无效")
        raw_items = payload.get("items")
        if raw_items is None:
            raw_items = payload.get("detections")
        if not isinstance(raw_items, list):
            raise InvalidRequestError("辅助应用输出缺少有效结果数组")

        warnings: list[str] = []
        if len(raw_items) > MAX_ASSIST_PREVIEW_OBJECTS:
            warnings.append(
                f"返回对象数超过单次预览上限 {MAX_ASSIST_PREVIEW_OBJECTS}，已截断显示"
            )
            raw_items = raw_items[:MAX_ASSIST_PREVIEW_OBJECTS]

        objects: list[AnnotationObject] = []
        scores: list[float | None] = []
        for row in raw_items:
            if not isinstance(row, dict):
                raise InvalidRequestError("辅助应用输出项必须是对象")
            raw_score = row["score"] if "score" in row else row.get("probability")
            score: float | None
            if raw_score is None:
                score = None
            else:
                if (
                    type(raw_score) not in (int, float)
                    or not isfinite(raw_score)
                    or not (0.0 <= float(raw_score) <= 1.0)
                ):
                    raise InvalidRequestError("辅助应用输出分数无效")
                score = float(raw_score)

            rle = None
            polygons: list[list[float]] = []
            if task_type == "segmentation":
                raw_rle = row.get("mask_rle")
                if (
                    isinstance(raw_rle, dict)
                    and isinstance(raw_rle.get("size"), list)
                    and len(raw_rle["size"]) == 2
                ):
                    raw_counts = raw_rle.get("counts")
                    if isinstance(raw_counts, str):
                        rle = uncompress_rle(
                            {
                                "size": [int(v) for v in raw_rle["size"]],
                                "counts": raw_counts,
                            }
                        )
                    elif isinstance(raw_counts, list):
                        rle = {
                            "size": [int(v) for v in raw_rle["size"]],
                            "counts": [int(v) for v in raw_counts],
                        }
                polygons = _normalize_polygons(row.get("polygons") or row.get("polygon_xy"))
                holes = _normalize_polygons(row.get("holes"))
                if polygons and "holes" in row:
                    # 完整可编辑轮廓取代像素底图，移动顶点后可以缩小前景。
                    rle = None
                if rle is None and not polygons:
                    raise InvalidRequestError("实例分割交互辅助要求返回掩膜或轮廓")

            bbox = None
            raw_bbox_xyxy = row.get("bbox_xyxy")
            raw_bbox_xywh = row.get("bbox")
            if (
                isinstance(raw_bbox_xyxy, (list, tuple))
                and len(raw_bbox_xyxy) == 4
                and all(isinstance(v, (int, float)) and isfinite(v) for v in raw_bbox_xyxy)
            ):
                left, top, right, bottom = [float(v) for v in raw_bbox_xyxy]
                bbox = _clamp_bbox_to_image(
                    (left, top, right - left, bottom - top), width, height
                )
            elif (
                isinstance(raw_bbox_xywh, (list, tuple))
                and len(raw_bbox_xywh) == 4
                and all(isinstance(v, (int, float)) and isfinite(v) for v in raw_bbox_xywh)
            ):
                bbox = _clamp_bbox_to_image(
                    tuple(float(v) for v in raw_bbox_xywh), width, height
                )
            else:
                # 若应用本身输出了 mask_rle/polygons（如 SAM3），检测任务也自动推导外接水平框。
                derived_rle = rle
                if derived_rle is None and isinstance(row.get("mask_rle"), dict):
                    raw_rle = row["mask_rle"]
                    if (
                        isinstance(raw_rle.get("size"), list)
                        and len(raw_rle["size"]) == 2
                    ):
                        raw_counts = raw_rle.get("counts")
                        if isinstance(raw_counts, str):
                            derived_rle = uncompress_rle(
                                {
                                    "size": [int(v) for v in raw_rle["size"]],
                                    "counts": raw_counts,
                                }
                            )
                        elif isinstance(raw_counts, list):
                            derived_rle = {
                                "size": [int(v) for v in raw_rle["size"]],
                                "counts": [int(v) for v in raw_counts],
                            }
                derived_polygons = (
                    polygons
                    if polygons
                    else _normalize_polygons(row.get("polygon_xy") or row.get("polygons"))
                )
                if derived_rle is not None:
                    fr_obj = coco_mask.frPyObjects(derived_rle, height, width)
                    bbox = _clamp_bbox_to_image(
                        tuple(float(v) for v in coco_mask.toBbox(fr_obj)),
                        width,
                        height,
                    )
                elif derived_polygons:
                    bbox = _clamp_bbox_to_image(
                        _polygon_bounds(derived_polygons), width, height
                    )
            if task_type == "detection" and bbox is None:
                raise InvalidRequestError("目标检测辅助结果需要边界框")

            objects.append(
                AnnotationObject(
                    id=f"assist-{uuid4().hex[:12]}",
                    category_id=category_id,
                    bbox=bbox,
                    polygons=polygons if task_type == "segmentation" else [],
                    holes=holes if task_type == "segmentation" else [],
                    rle=rle if task_type == "segmentation" else None,
                )
            )
            scores.append(score)

        validate_draft(
            Draft(objects=objects),
            task_type,
            rules,
            width,
            height,
        )
        return objects, scores, warnings
