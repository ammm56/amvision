"""LocateAnything 接入通用 Workflow Model Session 生命周期。"""

from __future__ import annotations

import gc
import hashlib
import importlib.machinery
import importlib.util
import json
import logging
import re
import sys
import types
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BytesIO
from math import isfinite
from pathlib import Path
from time import perf_counter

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

_LOGGER = logging.getLogger(__name__)

LOCATEANYTHING_MODEL_FAMILY = "locateanything"
LOCATEANYTHING_MODEL_SESSION_PAYLOAD_TYPE_ID = "locateanything-model-session.v1"
DEFAULT_MODEL_ASSET_ID = "locateanything/default"
DEFAULT_DEVICE = "auto"
DEFAULT_PRECISION = "auto"
DEFAULT_QUANTIZE_VISION = "auto"
DEFAULT_DECODE_MODE = "hybrid"
DEFAULT_MAX_NEW_TOKENS = 256
WARMUP_MAX_NEW_TOKENS = 32
_MIN_CUDA_FREE_BYTES_FOR_BF16_AUTO = int(8.5 * 1024**3)
_MIN_CUDA_FREE_BYTES_FOR_NF4_LLM_ONLY = int(4.5 * 1024**3)
_MIN_CUDA_FREE_BYTES_FOR_NF4_FULL = int(2.8 * 1024**3)
_SIBLING_GPU_LOADER_RESERVE_BYTES = int(2.0 * 1024**3)
_BYTES_PER_GIB = 1024**3
_AUTO_PRECISIONS = frozenset({"auto", "auto-nf4"})
SUPPORTED_PRECISIONS = _AUTO_PRECISIONS | {"fp32", "fp16", "bf16", "nf4"}
SUPPORTED_QUANTIZE_VISION_MODES = frozenset({"auto", "never", "always"})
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
            "LocateAnything precision 仅支持 auto、auto-nf4、fp32、fp16、bf16 或 nf4",
            details={"precision": value},
        )
    return normalized


def normalize_quantize_vision(value: object) -> str:
    """规范化 4-bit 量化时视觉编码器的量化策略。"""

    normalized = (
        str(value or DEFAULT_QUANTIZE_VISION).strip().lower()
        or DEFAULT_QUANTIZE_VISION
    )
    if normalized not in SUPPORTED_QUANTIZE_VISION_MODES:
        raise InvalidRequestError(
            "LocateAnything quantize_vision 仅支持 auto、never 或 always",
            details={"quantize_vision": value},
        )
    return normalized


@dataclass(frozen=True)
class _LocateAnythingRuntimeSelection:
    """描述经过设备与显存预算决策后的 LocateAnything 运行配置。"""

    device_name: str
    precision: str
    compute_dtype_name: str
    quantize_vision_layers: bool
    quantization_mode: str


def _is_bnb_4bit_runtime_available() -> tuple[bool, str | None]:
    """检测当前 Python 运行时是否完整安装 bitsandbytes 与 accelerate 4-bit 依赖。"""

    if (
        importlib.util.find_spec("accelerate") is None
        or importlib.util.find_spec("bitsandbytes") is None
    ):
        return False, "缺少 accelerate 或 bitsandbytes 包"
    try:
        from transformers.utils import (
            is_accelerate_available,
            is_bitsandbytes_available,
        )
    except (ImportError, AttributeError, RuntimeError, OSError) as exc:
        return False, f"无法检测 transformers 量化后端: {exc}"
    if not (is_accelerate_available() and is_bitsandbytes_available()):
        return (
            False,
            "transformers 要求安装 accelerate>=1.1.0 与 bitsandbytes>=0.46.1",
        )
    return True, None


def _resolve_device_and_precision(
    *,
    requested_device: str,
    requested_precision: str,
    quantize_vision: str,
    cuda_available: bool,
    cuda_free_bytes: int,
    bf16_supported: bool,
    bnb_available: bool,
    sibling_loader_count: int = 1,
    gpu_vram_reserve_bytes: int | None = None,
) -> _LocateAnythingRuntimeSelection:
    """按可用显存、可选量化依赖和同图并发 loader 数量决策运行设备与精度。"""

    gpu_compute_dtype = "bf16" if bf16_supported else "fp16"
    reserved_bytes = gpu_vram_reserve_bytes
    if reserved_bytes is None:
        reserved_bytes = max(0, int(sibling_loader_count) - 1) * _SIBLING_GPU_LOADER_RESERVE_BYTES
    effective_free = max(0, int(cuda_free_bytes) - reserved_bytes)

    if requested_device == "cpu":
        if requested_precision == "nf4":
            raise InvalidRequestError(
                "LocateAnything 4-bit (nf4) 量化需要 CUDA GPU",
                details={
                    "device": requested_device,
                    "precision": requested_precision,
                },
            )
        precision = "bf16" if requested_precision in _AUTO_PRECISIONS else requested_precision
        return _LocateAnythingRuntimeSelection(
            device_name="cpu",
            precision=precision,
            compute_dtype_name=precision,
            quantize_vision_layers=False,
            quantization_mode="none",
        )

    if requested_device.startswith("cuda"):
        if not cuda_available:
            raise InvalidRequestError("当前机器未检测到 CUDA 设备")
        device_name = requested_device
        if requested_precision in {"nf4", "auto-nf4"}:
            if not bnb_available:
                raise ServiceConfigurationError(
                    "LocateAnything 4-bit (nf4) 量化需要安装 accelerate>=1.1.0 与 bitsandbytes>=0.46.1"
                )
            quantize_vision_layers = (
                True
                if quantize_vision == "always"
                else (
                    False
                    if quantize_vision == "never"
                    else effective_free < _MIN_CUDA_FREE_BYTES_FOR_NF4_LLM_ONLY
                )
            )
            return _LocateAnythingRuntimeSelection(
                device_name=device_name,
                precision="nf4",
                compute_dtype_name=gpu_compute_dtype,
                quantize_vision_layers=quantize_vision_layers,
                quantization_mode=(
                    "nf4-full" if quantize_vision_layers else "nf4-llm-only"
                ),
            )
        if requested_precision == "auto":
            if effective_free >= _MIN_CUDA_FREE_BYTES_FOR_BF16_AUTO:
                return _LocateAnythingRuntimeSelection(
                    device_name=device_name,
                    precision=gpu_compute_dtype,
                    compute_dtype_name=gpu_compute_dtype,
                    quantize_vision_layers=False,
                    quantization_mode="none",
                )
            if bnb_available:
                quantize_vision_layers = (
                    quantize_vision == "always"
                    if effective_free >= _MIN_CUDA_FREE_BYTES_FOR_NF4_LLM_ONLY
                    else quantize_vision != "never"
                )
                return _LocateAnythingRuntimeSelection(
                    device_name=device_name,
                    precision="nf4",
                    compute_dtype_name=gpu_compute_dtype,
                    quantize_vision_layers=quantize_vision_layers,
                    quantization_mode=(
                        "nf4-full" if quantize_vision_layers else "nf4-llm-only"
                    ),
                )
            return _LocateAnythingRuntimeSelection(
                device_name=device_name,
                precision=gpu_compute_dtype,
                compute_dtype_name=gpu_compute_dtype,
                quantize_vision_layers=False,
                quantization_mode="none",
            )
        return _LocateAnythingRuntimeSelection(
            device_name=device_name,
            precision=requested_precision,
            compute_dtype_name=requested_precision,
            quantize_vision_layers=False,
            quantization_mode="none",
        )

    # requested_device == "auto"
    if requested_precision == "nf4":
        if not cuda_available:
            raise InvalidRequestError(
                "LocateAnything 4-bit (nf4) 量化需要 CUDA GPU",
                details={
                    "device": requested_device,
                    "precision": requested_precision,
                },
            )
        if not bnb_available:
            raise ServiceConfigurationError(
                "LocateAnything 4-bit (nf4) 量化需要安装 accelerate>=1.1.0 与 bitsandbytes>=0.46.1"
            )
        quantize_vision_layers = (
            True
            if quantize_vision == "always"
            else (
                False
                if quantize_vision == "never"
                else effective_free < _MIN_CUDA_FREE_BYTES_FOR_NF4_LLM_ONLY
            )
        )
        return _LocateAnythingRuntimeSelection(
            device_name="cuda:0",
            precision="nf4",
            compute_dtype_name=gpu_compute_dtype,
            quantize_vision_layers=quantize_vision_layers,
            quantization_mode="nf4-full" if quantize_vision_layers else "nf4-llm-only",
        )

    if requested_precision in _AUTO_PRECISIONS:
        if (
            requested_precision == "auto"
            and cuda_available
            and effective_free >= _MIN_CUDA_FREE_BYTES_FOR_BF16_AUTO
        ):
            return _LocateAnythingRuntimeSelection(
                device_name="cuda:0",
                precision=gpu_compute_dtype,
                compute_dtype_name=gpu_compute_dtype,
                quantize_vision_layers=False,
                quantization_mode="none",
            )
        if (
            cuda_available
            and bnb_available
            and effective_free >= _MIN_CUDA_FREE_BYTES_FOR_NF4_LLM_ONLY
        ):
            quantize_vision_layers = quantize_vision == "always"
            return _LocateAnythingRuntimeSelection(
                device_name="cuda:0",
                precision="nf4",
                compute_dtype_name=gpu_compute_dtype,
                quantize_vision_layers=quantize_vision_layers,
                quantization_mode=(
                    "nf4-full" if quantize_vision_layers else "nf4-llm-only"
                ),
            )
        if (
            cuda_available
            and bnb_available
            and effective_free >= _MIN_CUDA_FREE_BYTES_FOR_NF4_FULL
        ):
            quantize_vision_layers = quantize_vision != "never"
            return _LocateAnythingRuntimeSelection(
                device_name="cuda:0",
                precision="nf4",
                compute_dtype_name=gpu_compute_dtype,
                quantize_vision_layers=quantize_vision_layers,
                quantization_mode=(
                    "nf4-full" if quantize_vision_layers else "nf4-llm-only"
                ),
            )
        return _LocateAnythingRuntimeSelection(
            device_name="cpu",
            precision="bf16",
            compute_dtype_name="bf16",
            quantize_vision_layers=False,
            quantization_mode="none",
        )

    device_name = (
        "cuda:0"
        if cuda_available and effective_free >= _MIN_CUDA_FREE_BYTES_FOR_BF16_AUTO
        else "cpu"
    )
    return _LocateAnythingRuntimeSelection(
        device_name=device_name,
        precision=requested_precision,
        compute_dtype_name=requested_precision,
        quantize_vision_layers=False,
        quantization_mode="none",
    )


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
        tokenizer: object | None = None,
        compute_dtype: object | None = None,
        quantization_mode: str = "none",
        close_hook: Callable[[], None] | None = None,
    ) -> None:
        self.model_asset_id = model_asset_id
        self.device_name = device_name
        self.runtime_precision = precision
        self.decode_mode = decode_mode
        self._infer_fn = infer_fn
        self._model = model
        self._processor = processor
        self._tokenizer = tokenizer
        self._compute_dtype = compute_dtype
        self.quantization_mode = quantization_mode
        self._close_hook = close_hook
        self.closed = False

    def predict(
        self,
        *,
        image_bytes: bytes | memoryview,
        prompt_items: tuple[LocateAnythingPromptItem, ...],
        min_box_area: float = 1.0,
        max_detections: int = 200,
        max_new_tokens: int = DEFAULT_MAX_NEW_TOKENS,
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
        raw_answer = self._run_model_inference(
            rgb_image,
            query,
            max_new_tokens=max_new_tokens,
        )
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
            "quantization_mode": self.quantization_mode,
            "decode_mode": self.decode_mode,
            "query": query,
            "image_size": [image_width, image_height],
            "count": len(regions),
            "coordinate_scale": 1000,
            "nullable_score": True,
            "infer_ms": round((perf_counter() - started_at) * 1000.0, 3),
        }
        return regions, summary

    def _run_model_inference(
        self,
        image: Image.Image,
        query: str,
        *,
        max_new_tokens: int = DEFAULT_MAX_NEW_TOKENS,
    ) -> str:
        """执行本地模型推理或测试注入推理回调；禁止访问 projectsrc 或外网下载。"""

        if self._infer_fn is not None:
            return str(self._infer_fn(image, query))
        if self._model is None or self._processor is None:
            raise ServiceConfigurationError("LocateAnything 本地推理权重尚未就绪")

        tokenizer = self._tokenizer or getattr(self._processor, "tokenizer", self._processor)
        if hasattr(self._processor, "py_apply_chat_template") and hasattr(
            self._processor, "process_vision_info"
        ):
            import torch

            prompt_text = (
                f"Locate all the instances that matches the following description: {query}."
            )
            messages = [
                {
                    "role": "user",
                    "content": [
                        {"type": "image", "image": image},
                        {"type": "text", "text": prompt_text},
                    ],
                }
            ]
            chat_text = self._processor.py_apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
            )
            images, videos = self._processor.process_vision_info(messages)
            inputs = self._processor(
                text=[chat_text],
                images=images,
                videos=videos,
                return_tensors="pt",
            )
            # 4-bit Params4bit 参数底层为 uint8 存储，必须显式使用 compute_dtype 转换视觉输入，不能读取参数 dtype。
            model_device = torch.device(self.device_name)
            model_dtype = (
                self._compute_dtype
                if self._compute_dtype is not None
                else torch.bfloat16
            )
            if self._compute_dtype is None and self.runtime_precision != "nf4":
                params_fn = getattr(self._model, "parameters", None)
                if callable(params_fn):
                    first_param = next(params_fn(), None)
                    if first_param is not None:
                        model_device = first_param.device
                        model_dtype = first_param.dtype

            tensor_inputs: dict[str, object] = {}
            for key, value in inputs.items():
                if torch.is_tensor(value):
                    moved = value.to(model_device)
                    if key == "pixel_values":
                        moved = moved.to(model_dtype)
                    tensor_inputs[key] = moved
                else:
                    tensor_inputs[key] = value

            # 使用 NVIDIA 官方默认采样参数（temperature=0.7, top_p=0.9, repetition_penalty=1.1），防止 greedy MTP 重复框死循环并确保生成 <|im_end|>。
            with torch.no_grad():
                response = self._model.generate(
                    pixel_values=tensor_inputs["pixel_values"],
                    input_ids=tensor_inputs["input_ids"],
                    attention_mask=tensor_inputs["attention_mask"],
                    image_grid_hws=tensor_inputs.get("image_grid_hws"),
                    tokenizer=tokenizer,
                    max_new_tokens=max_new_tokens,
                    use_cache=True,
                    generation_mode=self.decode_mode,
                    temperature=0.7,
                    do_sample=True,
                    top_p=0.9,
                    repetition_penalty=1.1,
                    verbose=False,
                )
            raw_answer = response[0] if isinstance(response, tuple) else response
            return str(raw_answer)

        prompt_text = f"Detect {query} in the image."
        inputs = self._processor(text=[prompt_text], images=[image], return_tensors="pt")
        to_fn = getattr(inputs, "to", None)
        if callable(to_fn) and self.device_name != "cpu":
            inputs = to_fn(self.device_name)
        generated_ids = self._model.generate(
            **inputs,
            max_new_tokens=max_new_tokens,
            do_sample=False,
        )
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
        was_cuda = self.device_name.startswith("cuda")
        hook = self._close_hook
        self._close_hook = None
        self._infer_fn = None
        self._model = None
        self._processor = None
        self._tokenizer = None
        if hook is not None:
            try:
                hook()
            except (RuntimeError, OSError, ValueError, TypeError):
                _LOGGER.debug("LocateAnything close_hook 执行异常", exc_info=True)
        gc.collect()
        if was_cuda:
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except (RuntimeError, OSError):
                _LOGGER.debug("释放 LocateAnything CUDA 缓存失败", exc_info=True)


@contextmanager
def _optional_dependency_stubs() -> Iterator[None]:
    """为 checkpoint 自定义代码中的可选训练/数据依赖提供临时模块占位。"""

    stub_specs: tuple[tuple[str, dict[str, object]], ...] = (
        ("peft", {"LoraConfig": object, "get_peft_model": lambda model, _cfg: model}),
        ("lmdb", {}),
        ("decord", {}),
    )
    inserted: list[str] = []
    try:
        for name, attrs in stub_specs:
            if name in sys.modules or importlib.util.find_spec(name) is not None:
                continue
            mod = types.ModuleType(name)
            mod.__spec__ = importlib.machinery.ModuleSpec(name, loader=None)
            for attr_name, attr_val in attrs.items():
                setattr(mod, attr_name, attr_val)
            sys.modules[name] = mod
            inserted.append(name)
        yield
    finally:
        for name in inserted:
            sys.modules.pop(name, None)


def _reinitialize_non_persistent_rope_buffers(
    model: object,
    *,
    device: object,
    dtype: object,
) -> None:
    """在 transformers 5.x meta 初始化后重建 Qwen2RotaryEmbedding 非持久化缓存。"""

    import torch

    modules_fn = getattr(model, "modules", None)
    if not callable(modules_fn):
        return
    for module in modules_fn():
        if (
            hasattr(module, "inv_freq")
            and hasattr(module, "_set_cos_sin_cache")
            and hasattr(module, "base")
            and hasattr(module, "dim")
            and hasattr(module, "max_position_embeddings")
        ):
            inv_freq = 1.0 / (
                module.base
                ** (
                    torch.arange(0, module.dim, 2, device=device, dtype=torch.float32)
                    / module.dim
                )
            )
            module.register_buffer("inv_freq", inv_freq, persistent=False)
            module._set_cos_sin_cache(
                seq_len=module.max_position_embeddings,
                device=device,
                dtype=dtype,
            )


def _load_local_transformers_components(
    variant: LocateAnythingPretrainedVariant,
    *,
    requested_device: str,
    requested_precision: str,
    quantize_vision: str = DEFAULT_QUANTIZE_VISION,
    sibling_loader_count: int = 1,
    gpu_vram_reserve_bytes: int | None = None,
) -> tuple[object, object, object, str, str, object, str]:
    """严格以 local_files_only=True 从本地目录加载模型与处理器（含按显存分级 NF4 量化）。"""

    try:
        import torch
        from transformers import AutoConfig, AutoProcessor, AutoTokenizer
        from transformers.cache_utils import DynamicCache
        from transformers.dynamic_module_utils import get_class_from_dynamic_module
        from transformers.modeling_utils import PreTrainedModel
    except Exception as exc:
        raise ServiceConfigurationError(
            "当前 Python 运行时缺少 LocateAnything 所需的 torch 或 transformers 依赖"
        ) from exc

    class _CompatDynamicCache(DynamicCache):
        """兼容 transformers 4.x legacy KV cache 元组读写协议的缓存适配器。"""

        @classmethod
        def from_legacy_cache(cls, past_key_values=None):
            cache = cls()
            if past_key_values is not None:
                for layer_idx, (key_states, value_states) in enumerate(past_key_values):
                    cache.update(key_states, value_states, layer_idx)
            return cache

        def to_legacy_cache(self):
            if hasattr(self, "layers"):
                return tuple((layer.keys, layer.values) for layer in self.layers)
            return tuple(zip(self.key_cache, self.value_cache))

    cuda_available = torch.cuda.is_available()
    cuda_free_bytes = 0
    bf16_supported = False
    if cuda_available:
        try:
            cuda_index = 0
            if requested_device.startswith("cuda:"):
                cuda_index = int(requested_device.split(":", 1)[1])
            cuda_free_bytes, _ = torch.cuda.mem_get_info(cuda_index)
        except (RuntimeError, OSError, ValueError):
            cuda_free_bytes = 0
        try:
            bf16_supported = bool(torch.cuda.is_bf16_supported())
        except (RuntimeError, OSError):
            bf16_supported = False
    bnb_available, _ = _is_bnb_4bit_runtime_available()

    selection = _resolve_device_and_precision(
        requested_device=requested_device,
        requested_precision=requested_precision,
        quantize_vision=quantize_vision,
        cuda_available=cuda_available,
        cuda_free_bytes=cuda_free_bytes,
        bf16_supported=bf16_supported,
        bnb_available=bnb_available,
        sibling_loader_count=sibling_loader_count,
        gpu_vram_reserve_bytes=gpu_vram_reserve_bytes,
    )
    dtype_map = {
        "bf16": torch.bfloat16,
        "fp16": torch.float16,
        "fp32": torch.float32,
    }
    compute_dtype = dtype_map[selection.compute_dtype_name]

    model_path = str(variant.model_dir)
    with _optional_dependency_stubs():
        tokenizer = AutoTokenizer.from_pretrained(
            model_path,
            trust_remote_code=True,
            local_files_only=True,
        )
        processor = AutoProcessor.from_pretrained(
            model_path,
            trust_remote_code=True,
            local_files_only=True,
        )
        cfg = AutoConfig.from_pretrained(
            model_path,
            trust_remote_code=True,
            local_files_only=True,
        )
        # 在本地无 MagiAttention / FlashAttention2 环境下强制切换为标准 PyTorch SDPA。
        cfg._attn_implementation = "sdpa"
        cfg.text_config._attn_implementation = "sdpa"
        cfg.vision_config._attn_implementation = "sdpa"
        if not hasattr(cfg.text_config, "rope_theta"):
            rope_params = getattr(cfg.text_config, "rope_parameters", None) or {}
            cfg.text_config.rope_theta = rope_params.get("rope_theta", 1000000.0)

        model_cls = get_class_from_dynamic_module(
            "modeling_locateanything.LocateAnythingForConditionalGeneration",
            model_path,
            local_files_only=True,
        )
        model_mod = sys.modules[model_cls.__module__]
        qwen2_mod = sys.modules[model_mod.Qwen2ForCausalLM.__module__]

        def _compat_check_attn(self, attn_implementation, is_init_check=False, **kwargs):
            if attn_implementation == "magi":
                return "magi"
            return PreTrainedModel._check_and_adjust_attn_implementation(
                self,
                attn_implementation,
                is_init_check=is_init_check,
                **kwargs,
            )

        model_mod.LocateAnythingPreTrainedModel._check_and_adjust_attn_implementation = (
            _compat_check_attn
        )
        qwen2_mod.Qwen2PreTrainedModel._check_and_adjust_attn_implementation = (
            _compat_check_attn
        )
        if not hasattr(qwen2_mod.DynamicCache, "to_legacy_cache"):
            qwen2_mod.DynamicCache = _CompatDynamicCache
        if isinstance(getattr(qwen2_mod.Qwen2ForCausalLM, "_tied_weights_keys", None), list):
            qwen2_mod.Qwen2ForCausalLM._tied_weights_keys = {
                "lm_head.weight": "model.embed_tokens.weight"
            }
        if not hasattr(model_cls, "all_tied_weights_keys"):
            model_cls.all_tied_weights_keys = {
                "language_model.lm_head.weight": "language_model.model.embed_tokens.weight"
            }
        if getattr(model_cls, "_tp_plan", None) is None:
            model_cls._tp_plan = {}
        if getattr(model_cls, "_ep_plan", None) is None:
            model_cls._ep_plan = {}

        if selection.precision == "nf4":
            from transformers import BitsAndBytesConfig

            skip_modules = (
                ["mlp1", "lm_head"]
                if selection.quantize_vision_layers
                else ["vision_model", "mlp1", "lm_head"]
            )
            bnb_config = BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_use_double_quant=True,
                bnb_4bit_compute_dtype=compute_dtype,
                llm_int8_skip_modules=skip_modules,
            )
            # bitsandbytes 量化模型不可再调用 .to()，必须通过 device_map 在加载时直接落卡。
            model = model_cls.from_pretrained(
                model_path,
                config=cfg,
                quantization_config=bnb_config,
                device_map={"": selection.device_name},
                local_files_only=True,
            )
        else:
            try:
                model = model_cls.from_pretrained(
                    model_path,
                    config=cfg,
                    dtype=compute_dtype,
                    local_files_only=True,
                )
            except TypeError:
                model = model_cls.from_pretrained(
                    model_path,
                    config=cfg,
                    torch_dtype=compute_dtype,
                    local_files_only=True,
                )
            if selection.device_name != "cpu":
                model.to(selection.device_name)

    model.eval()
    target_device = (
        torch.device(selection.device_name)
        if selection.precision == "nf4"
        else next(model.parameters()).device
    )
    _reinitialize_non_persistent_rope_buffers(
        model,
        device=target_device,
        dtype=compute_dtype,
    )
    return (
        model,
        processor,
        tokenizer,
        selection.device_name,
        selection.precision,
        compute_dtype,
        selection.quantization_mode,
    )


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
        quantize_vision = normalize_quantize_vision(
            loader_node.parameters.get("quantize_vision")
        )
        decode_mode = normalize_decode_mode(loader_node.parameters.get("decode_mode"))
        reserve_gib = loader_node.parameters.get("gpu_vram_reserve_gib")
        reserve_bytes = None
        if reserve_gib is not None:
            if type(reserve_gib) not in (int, float) or not isfinite(reserve_gib) or reserve_gib < 0:
                raise InvalidRequestError("LocateAnything GPU 显存预留必须为非负数（GiB）")
            reserve_bytes = int(reserve_gib * _BYTES_PER_GIB)
        sibling_loader_count = 1
        require_manager = getattr(
            runtime_context, "require_workflow_model_session_manager", None
        )
        if callable(require_manager):
            try:
                manager = require_manager()
                get_count = getattr(manager, "get_preparing_loader_count", None)
                if callable(get_count):
                    sibling_loader_count = max(1, int(get_count()))
            except (RuntimeError, ValueError, TypeError):
                sibling_loader_count = 1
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
                "fp32" if requested_precision in _AUTO_PRECISIONS else requested_precision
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
            (
                model,
                processor,
                tokenizer,
                device_name,
                resolved_precision,
                compute_dtype,
                quantization_mode,
            ) = _load_local_transformers_components(
                variant,
                requested_device=requested_device,
                requested_precision=requested_precision,
                quantize_vision=quantize_vision,
                sibling_loader_count=sibling_loader_count,
                gpu_vram_reserve_bytes=reserve_bytes,
            )
            session = LocateAnythingWorkflowModelSession(
                model_asset_id=variant.model_asset_id,
                device_name=device_name,
                precision=resolved_precision,
                decode_mode=decode_mode,
                model=model,
                processor=processor,
                tokenizer=tokenizer,
                compute_dtype=compute_dtype,
                quantization_mode=quantization_mode,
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
                "quantization_mode": session.quantization_mode,
                "sibling_loader_count": sibling_loader_count,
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
            max_new_tokens=WARMUP_MAX_NEW_TOKENS,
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
