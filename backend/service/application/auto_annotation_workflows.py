"""自动标注接入本地 Workflow 应用：发现来源、受控调用与结果规范化。"""

from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass
from io import BytesIO
from math import isfinite
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic, sleep
from typing import Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

import numpy as np
from PIL import Image
from pycocotools import mask as coco_mask

from backend.contracts.annotations import AnnotationObject, Draft, Rules
from backend.service.application.annotations_rle import uncompress_rle
from backend.service.application.error_serialization import serialize_error
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceError,
)
from backend.service.application.ports.queue import QueueBackend, QueueMessage
from backend.service.application.workflows.execution_cleanup import (
    WORKFLOW_EXECUTION_CLEANUP_ITEMS_KEY,
    WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_TREE,
)
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
    WorkflowRuntimeSyncInvokeResult,
)
from backend.service.domain.annotations import validate_draft
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)

WORKFLOW_AUTO_ANNOTATION_QUEUE_PREFIX = "workflow-auto-annotation-gateway"
WORKFLOW_AUTO_ANNOTATION_RESPONSE_QUEUE_PREFIX = "workflow-auto-annotation-response"
_LOGGER = logging.getLogger(__name__)
_TEXT_PROMPT_SPLIT_PATTERN = re.compile(r"</c>|[,;\r\n]+")
_TEXT_LOCALIZATION_NODE_TYPE = "custom.locateanything.text-locate"
_TEXT_LOCALIZATION_INPUT_TYPES = {"text.v1", "text-prompts.v1"}
_BATCH_TEXT_INPUT_TYPES = _TEXT_LOCALIZATION_INPUT_TYPES | {"value.v1"}
_BATCH_OUTPUT_TYPES = {
    "classification": {"categories.v1"},
    "detection": {"detections.v1", "regions.v1", "segments.v1"},
    "segmentation": {"regions.v1", "segments.v1"},
}


def encode_workflow_text_input_binding(
    value: object, payload_type_id: str | None = None
) -> object:
    """将表单文本输入按 Workflow 应用公开契约封装为对应 payload 结构。"""
    if not isinstance(value, str):
        return value
    payload_type = (payload_type_id or "text.v1").strip()
    if payload_type == "text.v1":
        return {"text": value, "media_type": "text/plain", "charset": "utf-8"}
    if payload_type == "value.v1":
        return {"value": value}
    if payload_type == "text-prompts.v1":
        terms = [
            term.strip()
            for term in _TEXT_PROMPT_SPLIT_PATTERN.split(value)
            if term and term.strip()
        ]
        if not terms and value.strip():
            terms = [value.strip()]
        return {
            "items": [
                {"prompt_id": f"prompt-{idx}", "text": term, "display_name": term}
                for idx, term in enumerate(terms, start=1)
            ]
        }
    if payload_type.startswith("text"):
        return {"text": value, "media_type": "text/plain", "charset": "utf-8"}
    return value


def _encode_mask_png_to_rle(png_bytes: bytes, *, expected_size: tuple[int, int]) -> dict[str, object]:
    """将二值 PNG 掩膜无损编码为 COCO RLE，保留孔洞与多连通区域。"""
    with Image.open(BytesIO(png_bytes)) as img:
        width, height = img.size
        if (width, height) != expected_size:
            raise InvalidRequestError(
                "应用输出掩膜尺寸与原图不一致",
                details={"mask_size": [width, height], "image_size": list(expected_size)},
            )
        array = np.asarray(img.convert("L")) > 0
    encoded = coco_mask.encode(np.asfortranarray(array, dtype=np.uint8))
    return uncompress_rle(
        {
            "size": [int(height), int(width)],
            "counts": encoded["counts"].decode("ascii"),
        }
    )


def _read_mask_image_bytes(
    mask_image: dict[str, object],
    *,
    dataset_storage: LocalDatasetStorage,
) -> bytes:
    """在执行期读取持久化掩膜字节，不依赖易失运行时内存句柄。"""
    kind = mask_image.get("transport_kind")
    if kind == "storage" and isinstance(mask_image.get("object_key"), str):
        return dataset_storage.resolve(str(mask_image["object_key"])).read_bytes()
    if kind == "local_path" and isinstance(mask_image.get("local_path"), str):
        path = Path(str(mask_image["local_path"]))
        if not path.is_file():
            raise InvalidRequestError("本地掩膜文件不存在")
        return path.read_bytes()
    if kind in {"inline", "inline-base64"}:
        encoded = mask_image.get("data_base64") or mask_image.get("content_base64")
        if isinstance(encoded, str) and encoded.strip():
            return base64.b64decode(encoded)
    raise InvalidRequestError(
        "应用输出掩膜未提供持久化或内联数据",
        details={"transport_kind": kind},
    )


def _materialize_workflow_outputs(
    outputs: object,
    *,
    expected_size: tuple[int, int],
    dataset_storage: LocalDatasetStorage,
) -> dict[str, object]:
    """在调用返回前将临时 mask_image 转为无损 COCO RLE，防止句柄失效。"""
    if not isinstance(outputs, dict):
        return {}
    materialized: dict[str, object] = {}
    for binding_id, payload in outputs.items():
        if not isinstance(payload, dict):
            materialized[binding_id] = payload
            continue
        next_payload = dict(payload)
        items = next_payload.get("items")
        if isinstance(items, list):
            next_items: list[object] = []
            for item in items:
                if not isinstance(item, dict):
                    next_items.append(item)
                    continue
                next_item = dict(item)
                mask_image = next_item.get("mask_image")
                if isinstance(mask_image, dict) and not next_item.get("mask_rle"):
                    try:
                        png_bytes = _read_mask_image_bytes(
                            mask_image, dataset_storage=dataset_storage
                        )
                        next_item["mask_rle"] = _encode_mask_png_to_rle(
                            png_bytes, expected_size=expected_size
                        )
                    except InvalidRequestError:
                        # 保留已有 polygon_xy；若无掩膜也无多边形将在规范化阶段拒绝。
                        pass
                next_items.append(next_item)
            next_payload["items"] = next_items
        materialized[binding_id] = next_payload
    return materialized


def materialize_annotation_workflow_result(
    result: WorkflowRuntimeSyncInvokeResult,
    *,
    expected_size: tuple[int, int],
    dataset_storage: LocalDatasetStorage,
) -> dict[str, object]:
    """先返回运行失败原因，再解析成功调用的标注输出。"""
    run = result.workflow_run
    if run.state != "succeeded":
        raise ServiceError(
            run.error_message or "Workflow 应用执行失败",
            code="annotation_workflow_execution_failed",
            status_code=502,
        )
    return _materialize_workflow_outputs(
        result.raw_outputs, expected_size=expected_size, dataset_storage=dataset_storage
    )


class WorkflowAutoAnnotationExecutor(Protocol):
    """定义自动标注 worker 调用 Workflow 应用的稳定边界。"""

    def execute_workflow(
        self,
        *,
        workflow_runtime_id: str,
        project_id: str,
        input_bindings: dict[str, object],
        image_input_binding: str,
        image_key: str,
        image_width: int,
        image_height: int,
        output_binding: str,
        expected_app_version_id: str | None,
        expected_runtime_generation: int | None,
        created_by: str,
        owner_id: str,
    ) -> dict[str, object]:
        """在独立网关上执行一次已启动的 Workflow 应用并返回物化输出。"""


class WorkflowAutoAnnotationGatewayDispatcher:
    """在拥有运行时连接的主服务中执行 Workflow 或同步部署的逐图请求。"""

    def __init__(
        self,
        *,
        queue_backend: QueueBackend,
        dataset_storage: LocalDatasetStorage,
        runtime_service: object,
        service_id: str,
        published_gateway=None,
        poll_interval_seconds: float = 0.05,
        shutdown_timeout_seconds: float = 5.0,
    ) -> None:
        self.queue_backend = queue_backend
        self.dataset_storage = dataset_storage
        self.runtime_service = runtime_service
        self.published_gateway = published_gateway
        self.service_id = str(service_id).strip()
        self.queue_name = f"{WORKFLOW_AUTO_ANNOTATION_QUEUE_PREFIX}-{self.service_id}"
        self.poll_interval_seconds = poll_interval_seconds
        self.shutdown_timeout_seconds = shutdown_timeout_seconds
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._lock = Lock()

    def start(self) -> None:
        """启动后台分发线程（幂等）。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = Thread(
                target=self._run_loop,
                name=f"wf-auto-label-{self.service_id}",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        """通知停止并等待退出。"""
        self._stop_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=self.shutdown_timeout_seconds)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                message = self.queue_backend.claim_next(
                    queue_name=self.queue_name,
                    worker_id=f"wf-auto-label-dispatcher-{self.service_id}",
                )
            except Exception:
                _LOGGER.exception("读取 Workflow 自动标注队列失败")
                sleep(self.poll_interval_seconds)
                continue
            if message is None:
                sleep(self.poll_interval_seconds)
                continue
            self._handle_message(message)

    def _handle_message(self, message: QueueMessage) -> None:
        payload = dict(message.payload)
        response_queue = str(payload["response_queue_name"])
        correlation_id = str(payload["request_id"])
        try:
            result = self._dispatch_payload(payload)
            self.queue_backend.enqueue(
                queue_name=response_queue,
                payload={
                    "request_id": correlation_id,
                    "ok": True,
                    "outputs": result,
                },
            )
            self.queue_backend.complete(message, metadata={"status": "ok"})
        except ServiceError as exc:
            self.queue_backend.enqueue(
                queue_name=response_queue,
                payload={
                    "request_id": correlation_id,
                    "ok": False,
                    "error": serialize_error(exc),
                },
            )
            self.queue_backend.complete(message, metadata={"status": "service_error"})
        except Exception as exc:
            err = ServiceError(
                str(exc) or "Workflow 自动标注执行异常",
                code="workflow_auto_annotation_error",
                status_code=500,
            )
            self.queue_backend.enqueue(
                queue_name=response_queue,
                payload={
                    "request_id": correlation_id,
                    "ok": False,
                    "error": serialize_error(err),
                },
            )
            self.queue_backend.complete(message, metadata={"status": "error"})

    def _dispatch_payload(self, payload: dict[str, object]) -> dict[str, object]:
        if payload.get("source_kind") == "deployment":
            from backend.service.application.auto_annotation_deployments import (
                predict_published_sample,
            )

            if self.published_gateway is None:
                raise ServiceError(
                    "同步模型推理网关尚未初始化",
                    code="published_inference_gateway_unavailable",
                    status_code=503,
                )
            return predict_published_sample(
                self.published_gateway,
                task_type=str(payload["task_type"]),
                deployment_id=str(payload["deployment_instance_id"]),
                image_key=str(payload["image_key"]),
                score_threshold=float(payload["score_threshold"]),
                runtime_mode="sync",
            )
        project_id = str(payload["project_id"])
        workflow_runtime_id = str(payload["workflow_runtime_id"])
        image_input_binding = str(payload["image_input_binding"])
        image_key = str(payload["image_key"])
        image_width = int(payload["image_width"])
        image_height = int(payload["image_height"])
        created_by = str(payload["created_by"])
        raw_input_bindings = dict(payload.get("input_bindings") or {})
        raw_input_types = dict(payload.get("input_payload_types") or {})
        input_bindings = {
            key: encode_workflow_text_input_binding(
                value,
                str(raw_input_types.get(key) or "text.v1")
                if isinstance(value, str)
                else None,
            )
            for key, value in raw_input_bindings.items()
        }

        # 将样本图打包为当前 Project 受管前缀下的不可变存储对象并附带清理项。
        path = self.dataset_storage.resolve(image_key)
        media_type = _guess_media_type(path)
        upload_root = f"workflows/runtime-inputs/{project_id}/{workflow_runtime_id}/auto-{uuid4().hex}"
        receipt = self.dataset_storage.write_immutable_object(
            object_prefix=upload_root,
            content=path.read_bytes(),
            media_type=media_type,
            extension=path.suffix.lstrip(".") or None,
        )
        input_bindings[image_input_binding] = {
            "transport_kind": "storage",
            "object_key": receipt.metadata.object_key,
            "media_type": media_type,
            "width": image_width,
            "height": image_height,
        }
        invoke_request = WorkflowRuntimeInvokeRequest(
            input_bindings=input_bindings,
            execution_metadata={
                "created_by": created_by,
                WORKFLOW_EXECUTION_CLEANUP_ITEMS_KEY: [
                    {
                        "resource_kind": WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_TREE,
                        "resource_id": upload_root,
                        "metadata": {},
                    }
                ],
            },
            expected_app_version_id=payload.get("expected_app_version_id"),
            expected_runtime_generation=payload.get("expected_runtime_generation"),
        )
        invoke_result = self.runtime_service.invoke_workflow_app_runtime_with_response(
            workflow_runtime_id,
            invoke_request,
            created_by=created_by,
            execution_acquisition_mode="reject",
        )
        return materialize_annotation_workflow_result(
            invoke_result,
            expected_size=(image_width, image_height),
            dataset_storage=self.dataset_storage,
        )


@dataclass
class QueueBackedWorkflowAutoAnnotationClient:
    """通过已有标注队列请求主服务调用已启动的 Workflow 应用或同步模型。"""

    queue_backend: QueueBackend
    dataset_storage: LocalDatasetStorage
    request_timeout_seconds: float = 300.0
    response_poll_interval_seconds: float = 0.05
    client_id: str = "workflow-auto-annotation-client"

    def predict_sync_deployment(self, *, owner_id, deployment_id, task_type, image_key, score_threshold):
        """只发送图片存储键，由持有主 LocalBuffer 的服务完成同步推理。"""
        return self._request(owner_id, {
            "source_kind": "deployment", "deployment_instance_id": deployment_id,
            "task_type": task_type, "image_key": image_key, "score_threshold": score_threshold,
        })

    def execute_workflow(
        self,
        *,
        workflow_runtime_id: str,
        project_id: str,
        input_bindings: dict[str, object],
        image_input_binding: str,
        image_key: str,
        image_width: int,
        image_height: int,
        output_binding: str,
        expected_app_version_id: str | None,
        expected_runtime_generation: int | None,
        created_by: str,
        owner_id: str,
    ) -> dict[str, object]:
        """发送单图执行请求并等待主服务响应。"""
        _ = output_binding
        return self._request(owner_id, {
            "workflow_runtime_id": workflow_runtime_id, "project_id": project_id,
            "input_bindings": input_bindings, "image_input_binding": image_input_binding,
            "image_key": image_key, "image_width": image_width, "image_height": image_height,
            "expected_app_version_id": expected_app_version_id,
            "expected_runtime_generation": expected_runtime_generation, "created_by": created_by,
        })

    def _request(self, owner_id: str, payload: dict[str, object]) -> dict[str, object]:
        """逐图收发标注队列消息；超时结果未知，交给任务记录，避免重复推理。"""
        request_id = f"wf-auto-{uuid4().hex}"
        response_queue_name = (
            f"{WORKFLOW_AUTO_ANNOTATION_RESPONSE_QUEUE_PREFIX}-{uuid4().hex[:12]}"
        )
        self.queue_backend.enqueue(
            queue_name=f"{WORKFLOW_AUTO_ANNOTATION_QUEUE_PREFIX}-{owner_id}",
            payload={
                **payload,
                "request_id": request_id,
                "response_queue_name": response_queue_name,
            },
        )
        deadline = monotonic() + self.request_timeout_seconds
        while monotonic() < deadline:
            response = self.queue_backend.claim_next(
                queue_name=response_queue_name,
                worker_id=self.client_id,
            )
            if response is None:
                sleep(self.response_poll_interval_seconds)
                continue
            self.queue_backend.complete(response, metadata={"request_id": request_id})
            data = dict(response.payload)
            if data.get("ok"):
                return dict(data.get("outputs") or {})
            err = dict(data.get("error") or {})
            code = str(err.get("error_code") or err.get("code") or "workflow_auto_annotation_error")
            message = str(err.get("error_message") or err.get("message") or "Workflow 应用执行失败")
            status_code = int(err.get("status_code") or 500)
            raise ServiceError(message, code=code, status_code=status_code)
        raise ServiceError(
            "同步部署自动标注调用超时" if payload.get("source_kind") == "deployment" else "Workflow 自动标注调用超时",
            code="deployment_auto_annotation_timeout" if payload.get("source_kind") == "deployment" else "workflow_auto_annotation_timeout",
            status_code=504,
        )


def _guess_media_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".webp":
        return "image/webp"
    if suffix == ".bmp":
        return "image/bmp"
    return "image/png"


def summarize_runtime_model_sessions(runtime) -> list[dict[str, object]]:
    """从 WorkflowAppRuntime 健康摘要提取脱敏的模型会话设备与精度列表。"""

    health_summary = getattr(runtime, "health_summary", None)
    if not isinstance(health_summary, dict):
        return []
    model_sessions = health_summary.get("model_sessions")
    if not isinstance(model_sessions, dict):
        return []
    raw_sessions = model_sessions.get("sessions")
    if not isinstance(raw_sessions, list):
        return []

    summarized: list[dict[str, object]] = []
    for item in raw_sessions:
        if not isinstance(item, dict):
            continue
        raw_qmode = item.get("quantization_mode")
        qmode = (
            raw_qmode.strip()
            if isinstance(raw_qmode, str) and raw_qmode.strip()
            else None
        )
        raw_caps = item.get("capabilities")
        device_selection = item.get("auto_device_selection")
        capabilities = (
            [str(cap) for cap in raw_caps if isinstance(cap, str) and cap.strip()]
            if isinstance(raw_caps, list)
            else []
        )
        summarized.append(
            {
                "loader_node_id": str(item.get("loader_node_id") or ""),
                "model_family": str(item.get("model_family") or ""),
                "model_asset_id": str(item.get("model_asset_id") or ""),
                "device": str(item.get("device") or ""),
                "precision": str(item.get("precision") or ""),
                "quantization_mode": qmode,
                "state": str(item.get("state") or "unknown"),
                "capabilities": capabilities,
                **({"auto_device_selection": device_selection} if isinstance(device_selection, dict) else {}),
            }
        )
    return summarized


class AutoAnnotationWorkflows:
    """发现本项目已配置的 Workflow 应用运行实例，并按固定版本摘要校验执行条件。"""

    def __init__(self, factory, storage: LocalDatasetStorage):
        self.factory = factory
        self.storage = storage

    def _load_contract(self, object_key: str) -> dict[str, object]:
        try:
            return json.loads(self.storage.resolve(object_key).read_text(encoding="utf-8"))
        except Exception as exc:
            raise InvalidRequestError("无法读取 Workflow 应用接口说明") from exc

    def _summarize(
        self, unit: SqlAlchemyUnitOfWork, runtime, *, task_type: str, text_localization: bool = False
    ) -> dict[str, object] | None:
        revision_id = runtime.active_revision_id or runtime.desired_revision_id
        revision = (
            unit.workflow_runtime.get_workflow_runtime_revision(revision_id)
            if revision_id
            else None
        )
        version = (
            unit.workflow_runtime.get_workflow_app_version(revision.workflow_app_version_id)
            if revision is not None
            else None
        )
        if version is None or not version.contract_snapshot_object_key:
            return None
        contract = self._load_contract(version.contract_snapshot_object_key)
        raw_inputs = contract.get("inputs") if isinstance(contract.get("inputs"), list) else []
        raw_outputs = contract.get("outputs") if isinstance(contract.get("outputs"), list) else []

        image_inputs: list[dict[str, object]] = []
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
            else:
                text_inputs.append(entry)

        outputs = [
            {
                "binding_id": str(item.get("binding_id") or ""),
                "label": str(item.get("display_name") or item.get("label") or item.get("binding_id") or ""),
                "payload_type_id": str(item.get("payload_type_id") or ""),
            }
            for item in raw_outputs
            if isinstance(item, dict) and item.get("binding_id")
        ]

        if text_localization:
            prompts = [
                item for item in text_inputs
                if item["payload_type_id"] in _TEXT_LOCALIZATION_INPUT_TYPES
            ]
            if len(image_inputs) != 1 or len(prompts) != 1 or any(
                item["required"] and item not in prompts for item in text_inputs
            ):
                return None
            output_id = self._text_assist_output(
                version.template_snapshot_object_key, raw_outputs, task_type
            )
            if output_id is None:
                return None
            text_inputs = prompts
            outputs = [item for item in outputs if item["binding_id"] == output_id]
        else:
            required_images = [item for item in image_inputs if item["required"]]
            if len(required_images) > 1 or any(
                item["payload_type_id"] != "image-ref.v1" for item in required_images
            ):
                return None
            image_inputs = required_images or [
                item for item in image_inputs if item["payload_type_id"] == "image-ref.v1"
            ]
            if any(
                item["payload_type_id"] == "prompt-regions.v1"
                or (item["required"] and item["payload_type_id"] not in _BATCH_TEXT_INPUT_TYPES)
                for item in text_inputs
            ):
                return None
            text_inputs = [item for item in text_inputs if item["payload_type_id"] in _BATCH_TEXT_INPUT_TYPES]
            output_ids = self._batch_output_ids(version.template_snapshot_object_key, raw_outputs, task_type)
            outputs = [item for item in outputs if item["binding_id"] in output_ids]
        if not image_inputs or not outputs:
            return None

        # 只在查询候选来源时生成摘要。后台网关注册不依赖标注和数据集导入服务。
        from backend.service.application.annotations import digest

        ready = (
            runtime.desired_state == "running"
            and runtime.observed_state == "running"
            and bool(runtime.active_revision_id)
            and (not text_localization or bool(runtime.worker_instance_id))
        )
        return {
            "kind": "workflow-app",
            "workflow_runtime_id": runtime.workflow_runtime_id,
            "application_id": runtime.application_id,
            "name": runtime.display_name,
            "workflow_app_version_id": version.workflow_app_version_id,
            "display_version": version.display_version,
            "revision_id": runtime.active_revision_id,
            "generation": runtime.revision_generation,
            "runtime_state": runtime.observed_state,
            "model_sessions": summarize_runtime_model_sessions(runtime),
            "image_inputs": image_inputs,
            "text_inputs": text_inputs,
            "outputs": outputs,
            "ready": ready,
            "revision": digest(
                {
                    "workflow_runtime_id": runtime.workflow_runtime_id,
                    "active_revision_id": runtime.active_revision_id,
                    "generation": runtime.revision_generation,
                    "snapshot_fingerprint": runtime.loaded_snapshot_fingerprint
                    or revision.expected_snapshot_fingerprint,
                    "contract_fingerprint": version.contract_fingerprint,
                }
            ),
        }

    def _batch_output_ids(self, template_key: str, outputs: list, task_type: str) -> set[str]:
        """筛选单图任务的结果端口，区分 LocateAnything 的定位框与分割轮廓。"""
        allowed = _BATCH_OUTPUT_TYPES.get(task_type, set())
        compatible = [
            item for item in outputs
            if isinstance(item, dict) and item.get("binding_id") and item.get("payload_type_id") in allowed
        ]
        box_ports: set[str] = set()
        if task_type == "segmentation" and any(
            item.get("payload_type_id") == "regions.v1" and item.get("template_port_id")
            for item in compatible
        ):
            template = self._load_contract(template_key)
            locate_nodes = {
                node["node_id"] for node in template.get("nodes", [])
                if node.get("node_type_id") == _TEXT_LOCALIZATION_NODE_TYPE
            }
            box_ports = {
                port["output_id"] for port in template.get("template_outputs", [])
                if port.get("source_node_id") in locate_nodes
            }
        return {str(item["binding_id"]) for item in compatible if item.get("template_port_id") not in box_ports}

    def _text_assist_output(
        self, template_key: str, public_outputs: list, task_type: str
    ) -> str | None:
        """按作业类型选择独立定位框或串联工作流的 SAM3 轮廓输出。"""
        template = self._load_contract(template_key)
        nodes = template.get("nodes", [])
        output_nodes = {
            node["node_id"] for node in nodes
            if node.get("node_type_id") == _TEXT_LOCALIZATION_NODE_TYPE
        }
        if task_type == "segmentation":
            node_types = {node["node_id"]: node["node_type_id"] for node in nodes}
            edges = template.get("edges", [])
            bridges = {
                edge["target_node_id"] for edge in edges
                if edge.get("source_node_id") in output_nodes
                and edge.get("source_port") == "regions"
                and edge.get("target_port") == "regions"
                and node_types.get(edge.get("target_node_id")) == "custom.locateanything.regions-to-prompts"
            }
            output_nodes = {
                edge["target_node_id"] for edge in edges
                if edge.get("source_node_id") in bridges
                and edge.get("source_port") == "prompts"
                and edge.get("target_port") == "prompts"
                and node_types.get(edge.get("target_node_id")) == "custom.sam3.interactive-segment"
            }
        elif any(str(node.get("node_type_id", "")).startswith("custom.sam3.") for node in nodes):
            return None
        output_ports = {
            output["output_id"] for output in template.get("template_outputs", [])
            if output.get("source_node_id") in output_nodes and output.get("source_port") == "regions"
        }
        for output in public_outputs:
            if (
                isinstance(output, dict)
                and output.get("binding_id")
                and output.get("payload_type_id") == "regions.v1"
                and output.get("template_port_id") in output_ports
            ):
                return str(output["binding_id"])
        return None

    def sources(
        self, job, offset: int, limit: int, *, text_localization: bool = False
    ) -> list[dict[str, object]]:
        """列出当前项目内的 Workflow 应用运行实例（包含未启动状态以便 UI 明确提示）。"""
        task_type = job["task_type"]
        supported = {"detection", "segmentation"} if text_localization else _BATCH_OUTPUT_TYPES
        if task_type not in supported:
            return []
        unit = SqlAlchemyUnitOfWork(self.factory.create_session())
        try:
            runtimes = unit.workflow_runtime.list_workflow_app_runtimes(job["project_id"])
            sorted_runtimes = sorted(
                runtimes, key=lambda item: (item.display_name, item.workflow_runtime_id)
            )
            result: list[dict[str, object]] = []
            for runtime in sorted_runtimes:
                try:
                    summary = self._summarize(unit, runtime, task_type=task_type, text_localization=text_localization)
                    if summary is not None:
                        result.append(summary)
                except ServiceError:
                    continue
            result.sort(key=lambda item: not item["ready"])
            return result[offset : offset + limit]
        finally:
            unit.close()

    def resolve(self, job, workflow_runtime_id: str) -> tuple[dict[str, object], object]:
        """校验项目可见性并返回来源摘要与运行实例。"""
        unit = SqlAlchemyUnitOfWork(self.factory.create_session())
        try:
            runtime = unit.workflow_runtime.get_visible_workflow_app_runtime(
                workflow_runtime_id,
                visible_project_ids=(job["project_id"],),
            )
            if runtime is None:
                raise ResourceNotFoundError("找不到指定的本地 Workflow 应用运行实例")
            summary = self._summarize(unit, runtime, task_type=job["task_type"])
            if summary is None:
                raise InvalidRequestError("Workflow 应用的输入或输出与当前标注任务不兼容")
            return summary, runtime
        finally:
            unit.close()

    @staticmethod
    def validate_bindings(source, image_input, output_binding, text_inputs) -> None:
        """校验预览、提交及历史重试使用的端口是否仍与标注任务兼容。"""
        if image_input not in {item["binding_id"] for item in source["image_inputs"]}:
            raise InvalidRequestError("所选图像输入与当前 Workflow 标注任务不兼容")
        if output_binding not in {item["binding_id"] for item in source["outputs"]}:
            raise InvalidRequestError("所选输出结果与当前 Workflow 标注任务不兼容")
        declared = {item["binding_id"]: item for item in source["text_inputs"]}
        if not text_inputs.keys() <= declared.keys():
            raise InvalidRequestError("包含未声明的 Workflow 文本或提示输入")
        if any(item["required"] and not text_inputs.get(key, "").strip() for key, item in declared.items()):
            raise InvalidRequestError("请填写 Workflow 必需的文本或提示输入")

    def verify(self, job, source: dict[str, object], *, config: dict[str, object] | None = None):
        """确保应用仍处于已启动状态且版本未发生变化；绝不代为启动应用。"""
        current, runtime = self.resolve(job, str(source["workflow_runtime_id"]))
        if current["revision"] != source.get("revision"):
            raise ResourceConflictError("Workflow 应用版本或运行配置已变化，请重新试跑")
        if not current["ready"]:
            raise ResourceConflictError("Workflow 应用未启动或不可用，请先在应用页手动启动")
        if config is not None:
            self.validate_bindings(current, config["image_input"], config["output_binding"], config["text_inputs"])
        return runtime


def _polygon_bounds(polygons: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [pt for ring in polygons for pt in ring[0::2]]
    ys = [pt for ring in polygons for pt in ring[1::2]]
    left, right = min(xs), max(xs)
    top, bottom = min(ys), max(ys)
    return (left, top, right - left, bottom - top)


def _normalize_polygons(raw: object) -> list[list[float]]:
    if not isinstance(raw, list) or not raw:
        return []
    # 情况 A：单条轮廓的点对列表 [[x, y], [x, y], ...]
    if all(isinstance(pt, (list, tuple)) and len(pt) == 2 and all(isinstance(v, (int, float)) for v in pt) for pt in raw):
        flat = [float(coord) for pt in raw for coord in pt]
        return [flat] if len(flat) >= 6 else []
    # 情况 B：多条扁平轮廓 [[x1, y1, x2, y2, ...], ...]
    rings: list[list[float]] = []
    for ring in raw:
        if isinstance(ring, (list, tuple)) and len(ring) >= 6 and len(ring) % 2 == 0 and all(isinstance(v, (int, float)) for v in ring):
            rings.append([float(v) for v in ring])
    return rings


def normalize_workflow_candidates(
    outputs: dict[str, object],
    *,
    run_id: str,
    sample: dict[str, object],
    config: dict[str, object],
    job: dict[str, object],
) -> list[dict[str, object]]:
    """把 Workflow 应用输出契约（含 regions.v1/bbox/分类）校验并规范化为待审阅候选。"""
    output_binding = str(config["output_binding"])
    if not isinstance(outputs, dict) or output_binding not in outputs:
        raise InvalidRequestError("Workflow 应用未返回指定的输出项")
    payload = outputs[output_binding]
    if not isinstance(payload, dict):
        raise InvalidRequestError("Workflow 应用输出结构无效")

    task_type = str(job["task_type"])
    classification = task_type == "classification"
    if classification:
        top = payload.get("top_item") or payload.get("top_category")
        if isinstance(top, dict):
            raw_items = [top]
        elif isinstance(payload.get("items"), list):
            raw_items = list(payload["items"])[:1]
        elif "class_name" in payload or "class_id" in payload:
            raw_items = [payload]
        else:
            raw_items = []
    else:
        raw_items = payload.get("items")
        if raw_items is None:
            raw_items = payload.get("detections")
        if not isinstance(raw_items, list) or len(raw_items) > 500:
            raise InvalidRequestError("应用输出格式无效或候选超过 500 个")

    category_field = str(config.get("category_field") or "class_name")
    mapping: dict[str, int | None] = dict(config["mapping"])
    score_threshold = config.get("score_threshold")
    candidates: list[dict[str, object]] = []

    for index, row in enumerate(raw_items):
        if not isinstance(row, dict):
            raise InvalidRequestError("应用候选格式无效")
        raw_key = row.get(category_field)
        if raw_key is None and category_field == "class_name":
            raw_key = row.get("label")
        if raw_key is None:
            raise InvalidRequestError(f"应用输出缺少类别字段 {category_field}")
        mapped_key = str(raw_key)
        if mapped_key not in mapping:
            raise InvalidRequestError(f"应用输出类别未配置映射：{mapped_key}")
        target_category_id = mapping[mapped_key]
        if target_category_id is None:
            continue

        raw_score = row["score"] if "score" in row else row.get("probability")
        score: float | None
        score_kind: str | None
        if raw_score is None:
            score = None
            score_kind = None
        else:
            if type(raw_score) not in (int, float) or not isfinite(raw_score) or not 0 <= float(raw_score) <= 1:
                raise InvalidRequestError("应用输出分数无效")
            score = float(raw_score)
            score_kind = "probability" if classification else "confidence"
            if score_threshold is not None and score < float(score_threshold):
                continue

        bbox = None
        polygons: list[list[float]] = []
        rle = None
        if not classification:
            if task_type == "segmentation":
                raw_rle = row.get("mask_rle")
                if isinstance(raw_rle, dict) and isinstance(raw_rle.get("size"), list) and len(raw_rle["size"]) == 2:
                    raw_counts = raw_rle.get("counts")
                    if isinstance(raw_counts, str):
                        rle = uncompress_rle(
                            {"size": [int(v) for v in raw_rle["size"]], "counts": raw_counts}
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
                    raise InvalidRequestError("实例分割作业要求应用输出有效的掩膜或轮廓")
            raw_bbox_xyxy = row.get("bbox_xyxy")
            raw_bbox_xywh = row.get("bbox")
            if isinstance(raw_bbox_xyxy, (list, tuple)) and len(raw_bbox_xyxy) == 4 and all(isinstance(v, (int, float)) and isfinite(v) for v in raw_bbox_xyxy):
                left, top, right, bottom = [float(v) for v in raw_bbox_xyxy]
                bbox = (left, top, right - left, bottom - top)
            elif isinstance(raw_bbox_xywh, (list, tuple)) and len(raw_bbox_xywh) == 4 and all(isinstance(v, (int, float)) and isfinite(v) for v in raw_bbox_xywh):
                bbox = tuple(float(v) for v in raw_bbox_xywh)
            elif rle is not None:
                fr_obj = coco_mask.frPyObjects(rle, int(sample["height"]), int(sample["width"]))
                bbox = tuple(float(v) for v in coco_mask.toBbox(fr_obj))
            elif polygons:
                bbox = _polygon_bounds(polygons)
            if task_type == "detection" and bbox is None:
                raise InvalidRequestError("目标检测作业要求应用输出边界框")

        identifier = "pred-" + uuid5(NAMESPACE_URL, f"{run_id}:{sample['id']}:{index}").hex
        obj = AnnotationObject(
            id=identifier,
            category_id=target_category_id,
            bbox=bbox,
            polygons=polygons,
            holes=holes if task_type == "segmentation" else [],
            rle=rle,
        )
        candidates.append(
            {
                "id": identifier,
                "object": obj.model_dump(mode="json"),
                "model_label": mapped_key,
                "score": score,
                "score_kind": score_kind,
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
        Rules.model_validate(job["rules"]),
        int(sample["width"]),
        int(sample["height"]),
    )
    return candidates
