"""编辑器关键帧到连续视频帧的 SAM3 跨帧掩膜传播服务。"""

from __future__ import annotations

from copy import deepcopy
from math import isfinite
from time import perf_counter
from uuid import uuid4

from backend.contracts.annotations import AnnotationObject, Draft, Rules
from backend.contracts.auto_annotations import VideoPropagateRequest
from backend.service.application.annotations import digest
from backend.service.application.annotations_rle import uncompress_rle
from backend.service.application.auto_annotation_workflows import (
    AutoAnnotationWorkflows,
    _guess_media_type,
    _materialize_workflow_outputs,
    _normalize_polygons,
    _polygon_bounds,
    summarize_runtime_model_sessions,
)
from backend.service.application.auto_annotations import (
    published_input_source,
    response,
)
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
from backend.service.domain.annotations import resolve_sample_status, validate_draft
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationApplicationRecord as Application,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationRunRecord as Run,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationSampleRecord as Result,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
    now,
)
from backend.service.infrastructure.persistence.auto_annotation_repository import (
    AutoAnnotationRepository,
)
from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity

PROPAGATION_SUPPORTED_TYPES = {"detection", "segmentation"}
FRAME_WINDOW_PAYLOAD_TYPES = {"frame-window.v1"}
PROMPT_REGIONS_PAYLOAD_TYPES = {"prompt-regions.v1"}
TRACKS_PAYLOAD_TYPES = {"tracks.v1"}
MAX_PROPAGATED_TRACKS = 400


def _clamp_bbox_xywh(
    bbox: tuple[float, float, float, float], width: int, height: int
) -> tuple[float, float, float, float]:
    """裁剪边界框坐标至目标帧图像尺寸内。"""
    x, y, w, h = bbox
    x1 = max(0.0, min(float(width), float(x)))
    y1 = max(0.0, min(float(height), float(y)))
    x2 = max(0.0, min(float(width), float(x) + float(w)))
    y2 = max(0.0, min(float(height), float(y) + float(h)))
    if x2 <= x1 or y2 <= y1:
        raise InvalidRequestError("跨帧传播生成的边界框面积无效")
    return (x1, y1, x2 - x1, y2 - y1)


class AnnotationVideoPropagationService:
    """将当前帧已标注目标作为提示，调用本地 SAM3 视频传播应用生成后续帧候选。"""

    def __init__(self, factory, storage: LocalDatasetStorage) -> None:
        self.factory = factory
        self.storage = storage
        self.workflows = AutoAnnotationWorkflows(factory, storage)

    def _summarize_runtime(
        self, unit: SqlAlchemyUnitOfWork, runtime
    ) -> dict[str, object] | None:
        """抽取支持 frame-window.v1 + prompt-regions.v1 + tracks.v1 的视频传播应用摘要。"""
        revision = (
            unit.workflow_runtime.get_workflow_runtime_revision(
                runtime.active_revision_id
            )
            if runtime.active_revision_id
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

        frame_inputs: list[dict[str, object]] = []
        prompt_inputs: list[dict[str, object]] = []
        for item in raw_inputs:
            if not isinstance(item, dict):
                continue
            binding_id = str(item.get("binding_id") or "")
            if not binding_id:
                continue
            payload_type = str(item.get("payload_type_id") or "")
            entry = {
                "binding_id": binding_id,
                "label": str(item.get("display_name") or item.get("label") or binding_id),
                "payload_type_id": payload_type,
                "required": bool(item.get("required", True)),
            }
            if payload_type in FRAME_WINDOW_PAYLOAD_TYPES:
                frame_inputs.append(entry)
            elif payload_type in PROMPT_REGIONS_PAYLOAD_TYPES:
                prompt_inputs.append(entry)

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
            if isinstance(item, dict)
            and item.get("binding_id")
            and str(item.get("payload_type_id") or "") in TRACKS_PAYLOAD_TYPES
        ]
        if not (frame_inputs and prompt_inputs and outputs):
            return None

        worker_epoch = getattr(runtime, "worker_instance_id", None)
        ready = (
            runtime.desired_state == "running"
            and runtime.observed_state == "running"
            and version is not None
            and bool(worker_epoch)
        )
        return {
            "kind": "workflow-app",
            "workflow_runtime_id": runtime.workflow_runtime_id,
            "application_id": runtime.application_id,
            "name": runtime.display_name,
            "workflow_app_version_id": (
                version.workflow_app_version_id if version is not None else None
            ),
            "display_version": version.display_version if version is not None else None,
            "revision_id": runtime.active_revision_id,
            "generation": runtime.revision_generation,
            "worker_epoch": worker_epoch,
            "runtime_state": runtime.observed_state,
            "model_sessions": summarize_runtime_model_sessions(runtime) if ready else [],
            "frame_inputs": frame_inputs,
            "prompt_inputs": prompt_inputs,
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
                    "contract_fingerprint": (
                        version.contract_fingerprint if version is not None else None
                    ),
                }
            ),
        }

    def propagation_sources(
        self, job: dict, *, offset: int = 0, limit: int = 20
    ) -> list[dict[str, object]]:
        """发现本项目支持视频帧传播（tracks.v1）的本地 Workflow 应用。"""
        if job["task_type"] not in PROPAGATION_SUPPORTED_TYPES:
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
                summary = self._summarize_runtime(unit, runtime)
                if summary is not None:
                    items.append(summary)
            return items[offset : offset + limit]
        finally:
            unit.close()

    def _resolve_runtime(
        self, job: dict, workflow_runtime_id: str
    ) -> dict[str, object]:
        """按严格运行时归属解析目标视频传播应用。"""
        unit = SqlAlchemyUnitOfWork(self.factory.create_session())
        try:
            runtime = unit.workflow_runtime.get_visible_workflow_app_runtime(
                workflow_runtime_id,
                visible_project_ids=(job["project_id"],),
            )
            if runtime is None:
                raise ResourceNotFoundError("找不到指定的本地视频传播应用实例")
            summary = self._summarize_runtime(unit, runtime)
            if summary is None:
                raise InvalidRequestError(
                    "所选应用不满足视频传播接口要求（需要 frame-window.v1、prompt-regions.v1 与 tracks.v1）"
                )
            return summary
        finally:
            unit.close()

    def _build_seed_prompts(
        self,
        *,
        keyframe: dict,
        rules: Rules,
        selected_object_ids: list[str],
    ) -> tuple[list[dict[str, object]], dict[str, int]]:
        """将当前关键帧已标注对象编码为 prompt-regions.v1 与 prompt_id -> category_id 映射。"""
        raw_objects = list((keyframe.get("draft") or {}).get("objects") or [])
        if selected_object_ids:
            wanted = set(selected_object_ids)
            raw_objects = [obj for obj in raw_objects if str(obj.get("id") or "") in wanted]

        categories = {cat.id: cat.name for cat in rules.categories}
        prompt_items: list[dict[str, object]] = []
        prompt_to_category: dict[str, int] = {}
        for idx, obj in enumerate(raw_objects):
            obj_id = str(obj.get("id") or f"seed-{idx + 1}")
            cid = int(obj.get("category_id", 0))
            class_name = categories.get(cid, f"#{cid}")
            polygons = obj.get("polygons") or []
            bbox = obj.get("bbox")
            if isinstance(polygons, list) and polygons and len(polygons[0]) >= 6:
                ring = polygons[0]
                pts = [
                    [float(ring[i]), float(ring[i + 1])]
                    for i in range(0, len(ring) - 1, 2)
                ]
                prompt_items.append(
                    {
                        "prompt_id": obj_id,
                        "prompt_kind": "polygon",
                        "class_id": cid,
                        "display_name": class_name,
                        "polygon_xy": pts,
                    }
                )
                prompt_to_category[obj_id] = cid
            elif isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                x, y, w, h = (float(v) for v in bbox)
                if w > 0 and h > 0:
                    prompt_items.append(
                        {
                            "prompt_id": obj_id,
                            "prompt_kind": "box",
                            "class_id": cid,
                            "display_name": class_name,
                            "bbox_xyxy": [x, y, x + w, y + h],
                        }
                    )
                    prompt_to_category[obj_id] = cid
        if not prompt_items:
            raise InvalidRequestError(
                "当前关键帧至少需要 1 个带多边形或边框的标注对象，才能发起跨帧传播"
            )
        return prompt_items, prompt_to_category

    def _normalize_tracks_by_frame(
        self,
        *,
        outputs: dict[str, object],
        output_binding: str,
        target_samples: list[dict],
        prompt_to_category: dict[str, int],
        fallback_category_id: int,
        task_type: str,
        score_threshold: float | None,
    ) -> tuple[dict[str, list[dict]], int, list[str]]:
        """把 tracks.v1 结果按帧归并并转换为待审 AnnotationCandidate 列表。"""
        if output_binding not in outputs:
            raise InvalidRequestError("视频传播应用未返回指定的 tracks 输出")
        payload = outputs[output_binding]
        if not isinstance(payload, dict):
            raise InvalidRequestError("视频传播输出格式无效")
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise InvalidRequestError("视频传播输出缺少 tracks.items 数组")

        warnings: list[str] = []
        if len(raw_items) > MAX_PROPAGATED_TRACKS:
            warnings.append(
                f"传播追踪结果超过单次上限 {MAX_PROPAGATED_TRACKS} 条，已截断超限部分"
            )
            raw_items = raw_items[:MAX_PROPAGATED_TRACKS]

        frame_sample_map = {
            idx + 1: sample for idx, sample in enumerate(target_samples)
        }
        per_sample: dict[str, list[dict]] = {sample["id"]: [] for sample in target_samples}
        total_candidates = 0

        for row in raw_items:
            if not isinstance(row, dict):
                continue
            frame_idx = row.get("frame_index")
            if isinstance(frame_idx, bool) or not isinstance(frame_idx, int):
                continue
            target_sample = frame_sample_map.get(frame_idx)
            if target_sample is None:
                # 忽略 frame_index=0 关键帧自身或越界帧
                continue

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
                    continue
                score = float(raw_score)
            if score_threshold is not None and (score is None or score < score_threshold):
                continue

            prompt_key = str(row.get("prompt_id") or row.get("track_id") or "")
            category_id = prompt_to_category.get(prompt_key, fallback_category_id)
            width = int(target_sample["width"])
            height = int(target_sample["height"])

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
                polygons = _normalize_polygons(
                    row.get("polygon_xy") or row.get("polygons")
                )
                if rle is None and not polygons:
                    continue

            bbox = None
            raw_bbox_xyxy = row.get("bbox_xyxy")
            if (
                isinstance(raw_bbox_xyxy, (list, tuple))
                and len(raw_bbox_xyxy) == 4
                and all(isinstance(v, (int, float)) and isfinite(v) for v in raw_bbox_xyxy)
            ):
                left, top, right, bottom = (float(v) for v in raw_bbox_xyxy)
                bbox = _clamp_bbox_xywh(
                    (left, top, right - left, bottom - top), width, height
                )
            elif polygons:
                bbox = _clamp_bbox_xywh(_polygon_bounds(polygons), width, height)
            elif task_type == "detection":
                continue

            obj = AnnotationObject(
                id=f"prop-{uuid4().hex[:10]}",
                category_id=category_id,
                bbox=list(bbox) if bbox is not None else None,
                polygons=polygons if task_type == "segmentation" else [],
                rle=rle if task_type == "segmentation" else None,
                keypoints=[],
                rotation=0.0,
            )
            per_sample[target_sample["id"]].append(
                {
                    "id": f"cand-{uuid4().hex[:12]}",
                    "object": obj.model_dump(mode="json"),
                    "model_label": str(row.get("class_name") or prompt_key or f"#{category_id}"),
                    "score": score,
                    "score_kind": "confidence" if score is not None else None,
                    "state": "pending",
                }
            )
            total_candidates += 1

        return per_sample, total_candidates, warnings

    def propagate_from_keyframe(
        self,
        job: dict,
        sample_id: str,
        body: VideoPropagateRequest,
        *,
        actor: str,
        runtime_service: object,
    ) -> dict[str, object]:
        """根据关键帧已标注目标向邻近有序帧传播生成待审候选并记录独立运行。"""
        if job["task_type"] not in PROPAGATION_SUPPORTED_TYPES:
            raise InvalidRequestError("视频跨帧传播仅支持实例分割与目标检测作业")

        with annotation_transaction(self.factory) as domain:
            current_job = domain.job(job["id"])
            if current_job["rules_revision"] != body.expected_rules_revision:
                raise ResourceConflictError(
                    "作业标注规则已变更，请刷新后重试跨帧传播",
                    details={"reason": "rules_revision_conflict"},
                )
            keyframe = domain.sample(job["id"], sample_id)
            all_samples = domain.all_samples(job["id"])

        rules = Rules.model_validate(current_job["rules"])
        prompt_items, prompt_to_category = self._build_seed_prompts(
            keyframe=keyframe,
            rules=rules,
            selected_object_ids=body.object_ids,
        )
        fallback_cid = next(iter(prompt_to_category.values()))

        source = self._resolve_runtime(current_job, body.workflow_runtime_id)
        if not source["ready"]:
            raise ResourceConflictError(
                "视频传播应用未启动，请先在应用页面手动启动（阶段 6D 不自动拉起应用）",
                details={"reason": "propagation_source_not_ready"},
            )
        if source["revision"] != body.expected_source_revision:
            raise ResourceConflictError(
                "视频传播应用版本或配置已变更，请刷新后重试",
                details={"reason": "propagation_source_changed"},
            )
        if (
            body.expected_worker_epoch is not None
            and source.get("worker_epoch") != body.expected_worker_epoch
        ):
            raise ResourceConflictError(
                "视频传播应用已重启，请刷新后重试",
                details={"reason": "propagation_worker_restarted"},
            )
        if body.frame_input not in {item["binding_id"] for item in source["frame_inputs"]}:
            raise InvalidRequestError("所选帧窗口输入不在当前应用契约中")
        if body.prompt_input not in {item["binding_id"] for item in source["prompt_inputs"]}:
            raise InvalidRequestError("所选关键帧提示输入不在当前应用契约中")
        if body.output_binding not in {item["binding_id"] for item in source["outputs"]}:
            raise InvalidRequestError("所选 tracks 输出不在当前应用契约中")

        if body.direction == "forward":
            ordered_window = [
                item for item in all_samples if item["ordinal"] >= keyframe["ordinal"]
            ][: body.window_size]
        else:
            ordered_window = list(
                reversed(
                    [
                        item
                        for item in all_samples
                        if item["ordinal"] <= keyframe["ordinal"]
                    ][-body.window_size :]
                )
            )
        if len(ordered_window) < 2:
            raise InvalidRequestError("该方向上没有足够的后续帧可供传播（至少需要 2 帧）")

        key_width, key_height = int(keyframe["width"]), int(keyframe["height"])
        for frame_sample in ordered_window:
            if (int(frame_sample["width"]), int(frame_sample["height"])) != (
                key_width,
                key_height,
            ):
                raise InvalidRequestError(
                    "SAM3 视频跨帧传播要求窗内所有帧分辨率与关键帧一致"
                )

        upload_root = (
            f"workflows/runtime-inputs/{current_job['project_id']}/"
            f"{body.workflow_runtime_id}/propagate-{uuid4().hex}"
        )
        frame_items: list[dict[str, object]] = []
        keyframe_ref: dict[str, object] | None = None
        for idx, frame_sample in enumerate(ordered_window):
            path = self.storage.resolve(frame_sample["image_key"])
            if not path.is_file():
                raise ResourceNotFoundError(
                    f"找不到帧文件：{frame_sample['file_name']}"
                )
            media_type = _guess_media_type(path)
            receipt = self.storage.write_immutable_object(
                object_prefix=f"{upload_root}/frame-{idx:03d}",
                content=path.read_bytes(),
                media_type=media_type,
                extension=path.suffix.lstrip(".") or None,
            )
            image_ref = {
                "transport_kind": "storage",
                "object_key": receipt.metadata.object_key,
                "media_type": media_type,
                "width": key_width,
                "height": key_height,
            }
            if idx == 0:
                keyframe_ref = image_ref
            frame_items.append(
                {
                    "frame_index": idx,
                    "timestamp_ms": float(idx * 100.0),
                    "image": image_ref,
                }
            )

        assert keyframe_ref is not None
        input_bindings = {
            body.frame_input: {
                "frame_count": len(frame_items),
                "items": frame_items,
            },
            body.prompt_input: {
                "source_image": {
                    "object_key": keyframe_ref["object_key"],
                    "width": key_width,
                    "height": key_height,
                },
                "items": prompt_items,
            },
        }
        invoke_request = WorkflowRuntimeInvokeRequest(
            input_bindings=input_bindings,
            execution_metadata={
                "created_by": actor,
                "propagation_job_id": current_job["id"],
                "propagation_keyframe_sample_id": sample_id,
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

        target_samples = ordered_window[1:]
        outputs = _materialize_workflow_outputs(
            invoke_result.raw_outputs,
            expected_size=(key_width, key_height),
            dataset_storage=self.storage,
        )
        per_sample, _total_candidates, warnings = self._normalize_tracks_by_frame(
            outputs=outputs,
            output_binding=body.output_binding,
            target_samples=target_samples,
            prompt_to_category=prompt_to_category,
            fallback_category_id=fallback_cid,
            task_type=current_job["task_type"],
            score_threshold=body.score_threshold,
        )

        # 直接将传播结果写入非跳过目标帧（annotation_source="interactive"）并记录整批可撤销快照
        ts = now()
        run_id = f"auto-{uuid4().hex[:28]}"
        task_id = f"auto-prop-{uuid4().hex[:24]}"
        config_snapshot = {
            "source": source,
            "input_source": published_input_source(current_job),
            "write_strategy": "overwrite",
            "score_threshold": body.score_threshold,
            "mapping": {k: v for k, v in prompt_to_category.items()},
            "rules_revision": current_job["rules_revision"],
            "frame_input": body.frame_input,
            "prompt_input": body.prompt_input,
            "output_binding": body.output_binding,
            "propagation": {
                "keyframe_sample_id": sample_id,
                "direction": body.direction,
                "window_size": len(ordered_window),
            },
            "grant": {"kind": "user", "id": actor},
        }
        applied_frames = 0
        written_objects = 0
        with annotation_transaction(self.factory) as domain:
            latest_job = domain.job(current_job["id"])
            task = TaskRecordEntity(
                task_id=task_id,
                task_kind="annotation-video-propagate",
                display_name=f"SAM3 视频传播 · {keyframe['file_name']}",
                project_id=current_job["project_id"],
                created_by=actor,
                created_at=ts,
                state="succeeded",
                started_at=ts,
                finished_at=ts,
                progress_json={"percent": 100, "stage": "succeeded"},
                result_json={"run_id": run_id, "propagated_frames": len(target_samples)},
            )
            domain.session.add(task)
            domain.session.flush()
            run_record = Run(
                id=run_id,
                job_id=current_job["id"],
                task_id=task_id,
                mode="batch",
                parent_id=None,
                request_digest=digest([current_job["id"], sample_id, body.request_id]),
                config_digest=digest(config_snapshot),
                config=config_snapshot,
                created_by=actor,
                created_at=ts,
            )
            domain.session.add(run_record)
            domain.session.flush()
            domain.cas_job(current_job["id"], latest_job["revision"])
            for target_sample in target_samples:
                cands = per_sample[target_sample["id"]]
                applied_rev = None
                fresh_sample = domain.sample(current_job["id"], target_sample["id"])
                if cands and fresh_sample["status"] != "skipped":
                    new_objects = [
                        AnnotationObject.model_validate(c["object"]) for c in cands
                    ]
                    next_draft = Draft(
                        objects=new_objects,
                        disposition="normal",
                        reason="",
                        is_anomalous=None,
                    )
                    validate_draft(
                        next_draft,
                        current_job["task_type"],
                        rules,
                        int(fresh_sample["width"]),
                        int(fresh_sample["height"]),
                    )
                    before_rev = int(fresh_sample["revision"])
                    before_draft = deepcopy(fresh_sample["draft"])
                    before_status = str(fresh_sample["status"])
                    next_status = resolve_sample_status(next_draft, current_job["task_type"])
                    domain.update_sample(
                        current_job["id"],
                        target_sample["id"],
                        before_rev,
                        draft=next_draft.model_dump(mode="json"),
                        status=next_status,
                        annotation_source="interactive" if next_status == "annotated" else "none",
                    )
                    applied_rev = before_rev + 1
                    applied_frames += 1
                    written_objects += len(new_objects)
                    domain.session.add(
                        Application(
                            id=uuid4().hex,
                            job_id=current_job["id"],
                            run_id=run_id,
                            sample_id=target_sample["id"],
                            mode="auto_write",
                            candidate_ids=[str(c["id"]) for c in cands],
                            object_ids=[obj.id for obj in new_objects],
                            before_revision=before_rev,
                            after_revision=applied_rev,
                            before_draft=before_draft,
                            before_status=before_status,
                            before_annotation_source=fresh_sample["annotation_source"],
                            reverted_by_application_id=None,
                            actor=actor,
                            created_at=ts,
                        )
                    )
                    cands = [{**c, "state": "accepted"} for c in cands]
                domain.session.add(
                    Result(
                        run_id=run_id,
                        sample_id=target_sample["id"],
                        ordinal=int(target_sample["ordinal"]),
                        image_digest=target_sample["image_digest"],
                        draft_revision=int(target_sample["revision"]),
                        applied_revision=applied_rev,
                        state="succeeded",
                        attempts=1,
                        elapsed_ms=elapsed_ms,
                        error_code=None,
                        error=None,
                        result_run_id=None,
                        candidates=cands,
                    )
                )
            domain.session.flush()
            repo = AutoAnnotationRepository(domain.session)
            run_summary = response(
                run_record,
                task,
                repo.counts(run_id),
                extra={
                    "zero_candidates": sum(1 for cands in per_sample.values() if not cands),
                    "applied_samples": applied_frames,
                    "applied_objects": written_objects,
                    "reverted": False,
                },
            )

        return {
            "run_id": run_id,
            "task_id": task_id,
            "keyframe_sample_id": sample_id,
            "direction": body.direction,
            "window_size": len(ordered_window),
            "propagated_frames": len(target_samples),
            "applied_frames": applied_frames,
            "object_count": written_objects,
            "elapsed_ms": elapsed_ms,
            "warnings": warnings,
            "run": run_summary,
        }
