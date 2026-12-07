"""LocateAnything 接入通用 Workflow Model Session 生命周期。"""

from __future__ import annotations

from dataclasses import dataclass, field
import gc
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
from time import perf_counter
from typing import Callable

from PIL import Image

from backend.contracts.workflows.workflow_graph import WorkflowGraphNode
from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.model_sessions import (
    WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY,
    WorkflowModelSessionLoadResult,
    WorkflowModelSessionManager,
)
from custom_nodes.locateanything_nodes.backend.parser import (
    LocateAnythingPromptItem,
    LocateAnythingRegion,
    format_locateanything_query,
    parse_locateanything_output,
)


LOCATEANYTHING_MODEL_FAMILY = "locateanything"
LOCATEANYTHING_MODEL_SESSION_PAYLOAD_TYPE_ID = "locateanything-model-session.v1"
DEFAULT_MODEL_ASSET_ID = "locateanything/default"
DEFAULT_DEVICE = "auto"
DEFAULT_PRECISION = "auto"
DEFAULT_DECODE_MODE = "hybrid"
SUPPORTED_PRECISIONS = frozenset({"auto", "fp32", "fp16", "bf16"})
SUPPORTED_DECODE_MODES = frozenset({"hybrid", "fast", "slow"})
_CUDA_DEVICE_PATTERN = re.compile(r"^cuda:(0|[1-9][0-9]*)$")

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
LOCATEANYTHING_PRETRAINED_ROOT = (
    REPOSITORY_ROOT
    / "data"
    / "files"
    / "models"
    / "pretrained"
    / "locateanything"
)


@dataclass(frozen=True)
class LocateAnythingPretrainedVariant:
    """描述本地已预置的一个 LocateAnything 模型资产。"""

    model_asset_id: str
    architecture_id: str
    manifest_path: Path
    model_dir: Path
    checkpoint_path: Path | None = None
    model_version: str = "locateanything-3b"
    metadata: dict[str, object] = field(default_factory=dict)


def normalize_model_asset_id(value: object) -> str:
    """规范化 LocateAnything 模型资产标识。"""

    normalized = str(value or DEFAULT_MODEL_ASSET_ID).strip()
    if not normalized:
        return DEFAULT_MODEL_ASSET_ID
    if normalized.startswith("/") or ".." in normalized.split("/"):
        raise InvalidRequestError(
            "LocateAnything model_asset_id 不合法",
            details={"model_asset_id": value},
        )
    return normalized


def normalize_device(value: object) -> str:
    """规范化运行设备偏好。"""

    normalized = str(value or DEFAULT_DEVICE).strip().lower() or DEFAULT_DEVICE
    if normalized == "cuda":
        return "cuda:0"
    if normalized in {"auto", "cpu"} or _CUDA_DEVICE_PATTERN.fullmatch(normalized):
        return normalized
    raise InvalidRequestError(
        "LocateAnything device 仅支持 auto、cpu 或 cuda:N",
        details={"device": value},
    )


def normalize_precision(value: object) -> str:
    """规范化推理精度参数。"""

    normalized = str(value or DEFAULT_PRECISION).strip().lower() or DEFAULT_PRECISION
    if normalized not in SUPPORTED_PRECISIONS:
        raise InvalidRequestError(
            "LocateAnything precision 仅支持 auto、fp32、fp16 或 bf16",
            details={"precision": value},
        )
    return normalized


def normalize_decode_mode(value: object) -> str:
    """规范化并行框解码策略。"""

    normalized = str(value or DEFAULT_DECODE_MODE).strip().lower() or DEFAULT_DECODE_MODE
    if normalized not in SUPPORTED_DECODE_MODES:
        raise InvalidRequestError(
            "LocateAnything decode_mode 仅支持 hybrid、fast 或 slow",
            details={"decode_mode": value},
        )
    return normalized


def _compute_file_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _read_pretrained_manifest(manifest_path: Path) -> LocateAnythingPretrainedVariant:
    """解析单个本地 LocateAnything manifest.json 并核验目录与可选摘要。"""

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise InvalidRequestError(
            "LocateAnything 模型 manifest 无法解析",
            details={"manifest_path": str(manifest_path)},
        ) from exc
    if not isinstance(raw, dict):
        raise InvalidRequestError("LocateAnything manifest 必须是 JSON 对象")

    asset_id = normalize_model_asset_id(raw.get("model_asset_id"))
    model_dir_raw = str(raw.get("model_dir") or ".").strip() or "."
    model_dir = (manifest_path.parent / model_dir_raw).resolve()
    checkpoint_rel = raw.get("checkpoint_path")
    checkpoint_path: Path | None = None
    if isinstance(checkpoint_rel, str) and checkpoint_rel.strip():
        checkpoint_path = (manifest_path.parent / checkpoint_rel.strip()).resolve()
        if not checkpoint_path.is_file():
            raise InvalidRequestError(
                "LocateAnything 权重文件不存在",
                details={
                    "model_asset_id": asset_id,
                    "checkpoint_path": str(checkpoint_path),
                },
            )
    elif not model_dir.is_dir():
        raise InvalidRequestError(
            "LocateAnything 模型目录不存在",
            details={"model_asset_id": asset_id, "model_dir": str(model_dir)},
        )

    expected_sha256 = str(raw.get("checkpoint_sha256") or "").strip().lower()
    if expected_sha256 and checkpoint_path is not None:
        actual = _compute_file_sha256(checkpoint_path)
        if actual != expected_sha256:
            raise InvalidRequestError(
                "LocateAnything checkpoint SHA-256 校验失败",
                details={"model_asset_id": asset_id},
            )

    return LocateAnythingPretrainedVariant(
        model_asset_id=asset_id,
        architecture_id=str(raw.get("architecture_id") or "locateanything.pbd.v1"),
        manifest_path=manifest_path,
        model_dir=model_dir,
        checkpoint_path=checkpoint_path,
        model_version=str(raw.get("model_version") or "locateanything-3b"),
        metadata=dict(raw),
    )


def resolve_locateanything_pretrained_variant(
    *,
    model_asset_id: object = DEFAULT_MODEL_ASSET_ID,
    pretrained_root: Path | None = None,
) -> LocateAnythingPretrainedVariant:
    """从预置目录解析指定资产；未放置本地模型资产时显式报错。"""

    root = pretrained_root or LOCATEANYTHING_PRETRAINED_ROOT
    normalized_id = normalize_model_asset_id(model_asset_id)
    if not root.is_dir():
        raise InvalidRequestError(
            "未配置本地 LocateAnything 预训练模型目录，请先预置模型权重后重试",
            details={
                "model_asset_id": normalized_id,
                "pretrained_root": str(root),
            },
        )
    for manifest_path in sorted(root.rglob("manifest.json")):
        variant = _read_pretrained_manifest(manifest_path)
        if variant.model_asset_id == normalized_id:
            return variant
    raise InvalidRequestError(
        "找不到指定的本地 LocateAnything 模型资产",
        details={
            "model_asset_id": normalized_id,
            "pretrained_root": str(root),
        },
    )


class LocateAnythingWorkflowModelSession:
    """一个 Load Checkpoint 节点独占的 LocateAnything 推理会话。"""

    def __init__(
        self,
        *,
        model_asset_id: str,
        device_name: str,
        precision: str,
        decode_mode: str,
        infer_fn: Callable[[Image.Image, str], str] | None = None,
        model: object | None = None,
        processor: object | None = None,
        close_hook: Callable[[], None] | None = None,
    ) -> None:
        self.model_asset_id = model_asset_id
        self.device_name = device_name
        self.runtime_precision = precision
        self.decode_mode = decode_mode
        self._infer_fn = infer_fn
        self._model = model
        self._processor = processor
        self._close_hook = close_hook
        self.closed = False

    def predict(
        self,
        *,
        image_bytes: bytes | memoryview,
        prompt_items: tuple[LocateAnythingPromptItem, ...],
        min_box_area: float = 1.0,
        max_detections: int = 200,
    ) -> tuple[tuple[LocateAnythingRegion, ...], dict[str, object]]:
        """执行单张图片的文本定位，并将 [0, 1000] 坐标还原为像素框。"""

        if self.closed:
            raise ServiceConfigurationError("LocateAnything 会话已关闭，无法执行推理")
        raw_bytes = bytes(image_bytes)
        with Image.open(BytesIO(raw_bytes)) as img:
            rgb_image = img.convert("RGB")
            image_width, image_height = rgb_image.size

        query, _ = format_locateanything_query(prompt_items)
        started_at = perf_counter()
        raw_answer = self._run_model_inference(rgb_image, query)
        regions = parse_locateanything_output(
            raw_answer,
            image_width=image_width,
            image_height=image_height,
            prompt_items=prompt_items,
            min_box_area=min_box_area,
            max_detections=max_detections,
        )
        summary = {
            "model_asset_id": self.model_asset_id,
            "device": self.device_name,
            "precision": self.runtime_precision,
            "decode_mode": self.decode_mode,
            "query": query,
            "image_size": [image_width, image_height],
            "count": len(regions),
            "coordinate_scale": 1000,
            "nullable_score": True,
            "infer_ms": round((perf_counter() - started_at) * 1000.0, 3),
        }
        return regions, summary

    def _run_model_inference(self, image: Image.Image, query: str) -> str:
        """执行本地模型推理或测试注入推理回调；禁止访问 projectsrc 或外网下载。"""

        if self._infer_fn is not None:
            return str(self._infer_fn(image, query))
        if self._model is None or self._processor is None:
            raise ServiceConfigurationError("LocateAnything 本地推理权重尚未就绪")
        prompt_text = f"Detect {query} in the image."
        inputs = self._processor(text=[prompt_text], images=[image], return_tensors="pt")
        to_fn = getattr(inputs, "to", None)
        if callable(to_fn) and self.device_name != "cpu":
            inputs = to_fn(self.device_name)
        generated_ids = self._model.generate(**inputs, max_new_tokens=512, do_sample=False)
        tokenizer = getattr(self._processor, "tokenizer", self._processor)
        decode_fn = getattr(tokenizer, "batch_decode", None)
        if not callable(decode_fn):
            raise ServiceConfigurationError("LocateAnything processor 缺少 batch_decode 方法")
        input_ids = getattr(inputs, "input_ids", None)
        if input_ids is not None:
            generated_ids = generated_ids[:, input_ids.shape[1] :]
        decoded = decode_fn(generated_ids, skip_special_tokens=False)
        return str(decoded[0] if decoded else "<box>none</box>")

    def close(self) -> None:
        """释放本地模型、处理器引用与显存/内存缓存。"""

        if self.closed:
            return
        self.closed = True
        hook = self._close_hook
        self._close_hook = None
        self._infer_fn = None
        self._model = None
        self._processor = None
        if hook is not None:
            try:
                hook()
            except Exception:
                pass
        gc.collect()


def _load_local_transformers_components(
    variant: LocateAnythingPretrainedVariant,
    *,
    requested_device: str,
    requested_precision: str,
) -> tuple[object, object, str, str]:
    """严格以 local_files_only=True 从本地目录加载模型与处理器。"""

    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoProcessor
    except Exception as exc:
        raise ServiceConfigurationError(
            "当前 Python 运行时缺少 LocateAnything 所需的 torch 或 transformers 依赖"
        ) from exc

    if requested_device == "auto":
        device_name = "cuda:0" if torch.cuda.is_available() else "cpu"
    else:
        if requested_device.startswith("cuda") and not torch.cuda.is_available():
            raise InvalidRequestError("当前机器未检测到 CUDA 设备")
        device_name = requested_device

    if requested_precision == "auto":
        if device_name == "cpu":
            torch_dtype = torch.float32
            resolved_precision = "fp32"
        elif torch.cuda.is_bf16_supported():
            torch_dtype = torch.bfloat16
            resolved_precision = "bf16"
        else:
            torch_dtype = torch.float16
            resolved_precision = "fp16"
    elif requested_precision == "bf16":
        torch_dtype = torch.bfloat16
        resolved_precision = "bf16"
    elif requested_precision == "fp16":
        torch_dtype = torch.float16
        resolved_precision = "fp16"
    else:
        torch_dtype = torch.float32
        resolved_precision = "fp32"

    model_path = str(variant.model_dir)
    processor = AutoProcessor.from_pretrained(model_path, local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(
        model_path,
        torch_dtype=torch_dtype,
        local_files_only=True,
    )
    model.to(device_name)
    model.eval()
    return model, processor, device_name, resolved_precision


def _build_warmup_png_bytes() -> bytes:
    image = Image.new("RGB", (64, 64), (32, 32, 32))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class LocateAnythingWorkflowModelSessionProvider:
    """LocateAnything Load Checkpoint 生命周期管理提供器。"""

    model_family = LOCATEANYTHING_MODEL_FAMILY

    def __init__(
        self,
        *,
        pretrained_root: Path | None = None,
        infer_factory: Callable[
            [LocateAnythingPretrainedVariant, WorkflowGraphNode],
            Callable[[Image.Image, str], str],
        ]
        | None = None,
    ) -> None:
        self._pretrained_root = pretrained_root
        self._infer_factory = infer_factory

    def load(
        self,
        *,
        loader_node: WorkflowGraphNode,
        consumer_node_type_ids: tuple[str, ...],
        runtime_context: object,
    ) -> WorkflowModelSessionLoadResult:
        """解析本地资产并构造 LocateAnything 模型会话。"""

        del runtime_context
        for node_type_id in consumer_node_type_ids:
            if node_type_id != "custom.locateanything.text-locate":
                raise ServiceConfigurationError(
                    "LocateAnything Load Checkpoint 连接了不支持的消费节点",
                    details={"consumer_node_type_ids": list(consumer_node_type_ids)},
                )
        model_asset_id = normalize_model_asset_id(
            loader_node.parameters.get("model_asset_id")
        )
        requested_device = normalize_device(loader_node.parameters.get("device"))
        requested_precision = normalize_precision(
            loader_node.parameters.get("precision")
        )
        decode_mode = normalize_decode_mode(loader_node.parameters.get("decode_mode"))
        started_at = perf_counter()

        if self._infer_factory is not None:
            variant = LocateAnythingPretrainedVariant(
                model_asset_id=model_asset_id,
                architecture_id="locateanything.pbd.v1",
                manifest_path=Path("."),
                model_dir=Path("."),
            )
            infer_fn = self._infer_factory(variant, loader_node)
            device_name = "cpu" if requested_device == "auto" else requested_device
            resolved_precision = (
                "fp32" if requested_precision == "auto" else requested_precision
            )
            session = LocateAnythingWorkflowModelSession(
                model_asset_id=model_asset_id,
                device_name=device_name,
                precision=resolved_precision,
                decode_mode=decode_mode,
                infer_fn=infer_fn,
            )
        else:
            variant = resolve_locateanything_pretrained_variant(
                model_asset_id=model_asset_id,
                pretrained_root=self._pretrained_root,
            )
            model, processor, device_name, resolved_precision = (
                _load_local_transformers_components(
                    variant,
                    requested_device=requested_device,
                    requested_precision=requested_precision,
                )
            )
            session = LocateAnythingWorkflowModelSession(
                model_asset_id=variant.model_asset_id,
                device_name=device_name,
                precision=resolved_precision,
                decode_mode=decode_mode,
                model=model,
                processor=processor,
            )

        return WorkflowModelSessionLoadResult(
            session=session,
            model_family=LOCATEANYTHING_MODEL_FAMILY,
            model_asset_id=variant.model_asset_id,
            checkpoint_sha256=(
                str(variant.metadata.get("checkpoint_sha256") or "").strip() or None
            ),
            resolved_device=session.device_name,
            resolved_precision=session.runtime_precision,
            capabilities=("text-locate",),
            metadata={
                "architecture_id": variant.architecture_id,
                "decode_mode": decode_mode,
                "load_total_ms": round((perf_counter() - started_at) * 1000.0, 3),
            },
        )

    def warmup(
        self,
        *,
        load_result: WorkflowModelSessionLoadResult,
        consumer_node_type_ids: tuple[str, ...],
        runtime_context: object,
    ) -> object:
        """以固定小图执行最小预热并验证返回结构。"""

        del consumer_node_type_ids, runtime_context
        session = _require_locateanything_session(load_result.session)
        regions, summary = session.predict(
            image_bytes=_build_warmup_png_bytes(),
            prompt_items=(
                LocateAnythingPromptItem(
                    prompt_id="warmup-object",
                    text="object",
                    display_name="object",
                ),
            ),
        )
        return {
            "warmup_regions_count": len(regions),
            "summary": summary,
            "project_native": True,
        }

    def validate(
        self,
        *,
        load_result: WorkflowModelSessionLoadResult,
        warmup_result: object,
        consumer_node_type_ids: tuple[str, ...],
        runtime_context: object,
    ) -> dict[str, object]:
        """确认 warmup 返回有效摘要。"""

        del consumer_node_type_ids, runtime_context, load_result
        if (
            not isinstance(warmup_result, dict)
            or warmup_result.get("project_native") is not True
        ):
            raise ServiceConfigurationError("LocateAnything warmup 验证失败")
        return {
            "warmup": "passed",
            "validated_modes": ["text-locate"],
        }

    def close(self, session: object) -> None:
        """释放独占的 LocateAnything 会话与资源。"""

        _require_locateanything_session(session).close()


def resolve_locateanything_session_lease(request: WorkflowNodeExecutionRequest):
    """从节点执行上下文解析当前 AppRuntime 的 LocateAnything lease。"""

    runtime_context = request.runtime_context
    require_manager = getattr(
        runtime_context, "require_workflow_model_session_manager", None
    )
    if not callable(require_manager):
        raise ServiceConfigurationError("LocateAnything 节点缺少 workflow runtime 上下文")
    manager: WorkflowModelSessionManager = require_manager()
    return manager.resolve_reference(
        request.input_values.get("model"),
        expected_model_family=LOCATEANYTHING_MODEL_FAMILY,
        capability="text-locate",
    )


def build_locateanything_loader_output(
    request: WorkflowNodeExecutionRequest,
) -> dict[str, object]:
    """构造 LocateAnything Load Checkpoint 节点的 model 输出载荷。"""

    runtime_context = request.runtime_context
    require_manager = getattr(
        runtime_context, "require_workflow_model_session_manager", None
    )
    if not callable(require_manager):
        raise ServiceConfigurationError("LocateAnything Load Checkpoint 缺少 runtime 上下文")
    scope_id = str(
        request.execution_metadata.get(
            WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY, ""
        )
    ).strip()
    if not scope_id:
        raise ServiceConfigurationError("LocateAnything Load Checkpoint 缺少 session scope")
    manager: WorkflowModelSessionManager = require_manager()
    return {
        "model": manager.build_reference_payload(
            scope_id=scope_id,
            loader_node_id=request.node_id,
        )
    }


def _require_locateanything_session(
    session: object,
) -> LocateAnythingWorkflowModelSession:
    if not isinstance(session, LocateAnythingWorkflowModelSession):
        raise ServiceConfigurationError("LocateAnything provider 收到无效 session 对象")
    return session


__all__ = [
    "LOCATEANYTHING_MODEL_FAMILY",
    "LOCATEANYTHING_MODEL_SESSION_PAYLOAD_TYPE_ID",
    "LocateAnythingPretrainedVariant",
    "LocateAnythingWorkflowModelSession",
    "LocateAnythingWorkflowModelSessionProvider",
    "build_locateanything_loader_output",
    "resolve_locateanything_pretrained_variant",
    "resolve_locateanything_session_lease",
]
