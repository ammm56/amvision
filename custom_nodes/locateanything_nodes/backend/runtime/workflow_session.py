"""LocateAnything 接入通用 Workflow Model Session 生命周期。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING

from amvar_node_sdk import LoadedModel, ModelLoad
from amvar_node_sdk.model_tools import pretrained_root, resolve_execution_device_name
from amvar_node_sdk.values import NodeError

if TYPE_CHECKING:
    from PIL import Image


from ..parser import (
    LocateAnythingPromptItem,
    LocateAnythingRegion,
    format_locateanything_query,
    parse_locateanything_output,
)
from .inference import GroundingModel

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


@dataclass(frozen=True)
class LocateAnythingPretrainedVariant:
    """记录预置模型清单中的资产编号、架构和分片目录。"""

    model_asset_id: str
    architecture_id: str
    model_dir: Path


def normalize_model_asset_id(value: object) -> str:
    """规范化 LocateAnything 模型资产标识。"""

    normalized = str(value or DEFAULT_MODEL_ASSET_ID).strip()
    if not normalized:
        return DEFAULT_MODEL_ASSET_ID
    if normalized.startswith("/") or ".." in normalized.split("/"):
        raise NodeError(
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
    raise NodeError(
        "LocateAnything device 仅支持 auto、cpu 或 cuda:N",
        details={"device": value},
    )


def normalize_precision(value: object) -> str:
    """规范化推理精度参数。"""

    normalized = str(value or DEFAULT_PRECISION).strip().lower() or DEFAULT_PRECISION
    if normalized not in SUPPORTED_PRECISIONS:
        raise NodeError(
            "LocateAnything precision 仅支持 auto、auto-nf4、fp32、fp16、bf16 或 nf4",
            details={"precision": value},
        )
    return normalized


def normalize_quantize_vision(value: object) -> str:
    """规范化 4-bit 量化时视觉编码器的量化策略。"""

    normalized = (
        str(value or DEFAULT_QUANTIZE_VISION).strip().lower() or DEFAULT_QUANTIZE_VISION
    )
    if normalized not in SUPPORTED_QUANTIZE_VISION_MODES:
        raise NodeError(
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
    """检查 NF4 量化与矩阵乘法算子。"""
    try:
        from bitsandbytes import matmul_4bit
        from bitsandbytes.functional import quantize_4bit
    except (ImportError, OSError, RuntimeError) as error:
        return False, str(error)
    return callable(matmul_4bit) and callable(quantize_4bit), None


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

    reserve = gpu_vram_reserve_bytes
    if reserve is None:
        reserve = max(0, sibling_loader_count - 1) * _SIBLING_GPU_LOADER_RESERVE_BYTES
    available = max(0, cuda_free_bytes - reserve)
    can_run_full = available >= _MIN_CUDA_FREE_BYTES_FOR_BF16_AUTO
    can_run_nf4 = bnb_available and available >= _MIN_CUDA_FREE_BYTES_FOR_NF4_FULL
    device = requested_device
    if device == "auto":
        use_gpu = requested_precision == "nf4" or (
            cuda_available
            and (
                (can_run_full and requested_precision != "auto-nf4")
                or (can_run_nf4 and requested_precision in _AUTO_PRECISIONS)
            )
        )
        device = "cuda:0" if use_gpu else "cpu"
    if device == "cpu":
        if requested_precision == "nf4":
            raise NodeError("LocateAnything 4-bit (nf4) 量化需要 CUDA GPU")
        precision = (
            "bf16" if requested_precision in _AUTO_PRECISIONS else requested_precision
        )
        return _LocateAnythingRuntimeSelection(
            device, precision, precision, False, "none"
        )
    if not cuda_available:
        raise NodeError("当前机器未检测到 CUDA GPU")
    dtype = "bf16" if bf16_supported else "fp16"
    if requested_precision in {"nf4", "auto-nf4"} or (
        requested_precision == "auto" and not can_run_full and bnb_available
    ):
        if not bnb_available:
            raise NodeError("LocateAnything 4-bit (nf4) 量化需要 bitsandbytes")
        vision = quantize_vision == "always" or (
            quantize_vision == "auto"
            and available < _MIN_CUDA_FREE_BYTES_FOR_NF4_LLM_ONLY
        )
        return _LocateAnythingRuntimeSelection(
            device, "nf4", dtype, vision, "nf4-full" if vision else "nf4-llm-only"
        )
    precision = dtype if requested_precision == "auto" else requested_precision
    return _LocateAnythingRuntimeSelection(device, precision, precision, False, "none")


def normalize_decode_mode(value: object) -> str:
    """规范化并行框解码策略。"""

    normalized = (
        str(value or DEFAULT_DECODE_MODE).strip().lower() or DEFAULT_DECODE_MODE
    )
    if normalized not in SUPPORTED_DECODE_MODES:
        raise NodeError(
            "LocateAnything decode_mode 仅支持 hybrid、fast 或 slow",
            details={"decode_mode": value},
        )
    return normalized


def resolve_locateanything_pretrained_variant(
    *, model_asset_id: object = DEFAULT_MODEL_ASSET_ID
) -> LocateAnythingPretrainedVariant:
    """仅在 SDK 提供的预置目录内解析 LocateAnything-3B 分片资产。"""
    root = (pretrained_root() / "locateanything").resolve()
    asset = normalize_model_asset_id(model_asset_id)
    matches = []
    for manifest in root.rglob("manifest.json"):
        if not manifest.resolve().is_relative_to(root):
            raise NodeError("LocateAnything 清单越出预置目录")
        metadata = json.loads(manifest.read_text("utf-8"))
        if metadata.get("model_asset_id") != asset:
            continue
        model_dir = (manifest.parent / metadata["model_dir"]).resolve()
        if not model_dir.is_relative_to(manifest.parent) or not model_dir.is_dir():
            raise NodeError("LocateAnything 模型目录不存在或越出预置目录")
        architecture = metadata["architecture_id"]
        if architecture != "locateanything.pbd.v1":
            raise NodeError("LocateAnything 模型架构不匹配")
        matches.append(LocateAnythingPretrainedVariant(asset, architecture, model_dir))
    if len(matches) != 1:
        raise NodeError(f"LocateAnything 模型资产不存在或重复 {asset}")
    return matches[0]


@dataclass
class LocateAnythingSession:
    """一个加载节点独占的模型、资产编号、实际设备、精度和解码策略。"""

    model: GroundingModel | None
    model_asset_id: str
    device_name: str
    runtime_precision: str
    decode_mode: str
    quantization_mode: str

    @property
    def closed(self) -> bool:
        """是否已归还全部权重。"""
        return self.model is None

    def close(self) -> None:
        """释放当前会话的张量，避免清理其他模型的全局缓存。"""
        self.model = None

    def predict(
        self,
        *,
        image: Image.Image,
        prompt_items: tuple[LocateAnythingPromptItem, ...],
        min_box_area: float = 1.0,
        max_detections: int = 200,
        max_new_tokens: int = DEFAULT_MAX_NEW_TOKENS,
    ) -> tuple[tuple[LocateAnythingRegion, ...], dict[str, object]]:
        """执行单图定位，并按原图尺寸、最小面积和数量上限返回像素框。"""
        if self.model is None:
            raise NodeError("LocateAnything 会话已关闭")
        image_width, image_height = image.size
        query, _ = format_locateanything_query(prompt_items)
        started_at = perf_counter()
        raw_answer = self.model.generate(image, query, self.decode_mode, max_new_tokens)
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


def load(options: ModelLoad) -> LoadedModel:
    """按 SDK 加载参数和同批模型数量决定设备、精度与显存预留。"""
    import torch

    start = perf_counter()
    if set(options.consumers) != {"custom.locateanything.text-locate"}:
        raise NodeError("LocateAnything 消费节点不匹配")
    params = options.parameters
    variant = resolve_locateanything_pretrained_variant(
        model_asset_id=params.get("model_asset_id")
    )
    device = normalize_device(params.get("device"))
    precision = normalize_precision(params.get("precision"))
    quantize = normalize_quantize_vision(params.get("quantize_vision"))
    mode = normalize_decode_mode(params.get("decode_mode"))
    reserve = params.get("gpu_vram_reserve_gib")
    if reserve is not None and (
        type(reserve) not in (float, int) or not isfinite(reserve) or reserve < 0
    ):
        raise NodeError("LocateAnything GPU 显存预留必须为非负数（GiB）")
    cuda = device != "cpu" and torch.cuda.is_available()
    free, bf16, nf4 = 0, False, False
    if cuda:
        target = resolve_execution_device_name(
            torch_module=torch,
            requested_device_name="cuda:0" if device == "auto" else device,
        )
        with torch.cuda.device(target):
            free, _ = torch.cuda.mem_get_info()
            bf16 = torch.cuda.is_bf16_supported()
            if precision in {"auto", "auto-nf4", "nf4"}:
                nf4, _ = _is_bnb_4bit_runtime_available()
    selection = _resolve_device_and_precision(
        requested_device=device,
        requested_precision=precision,
        quantize_vision=quantize,
        cuda_available=cuda,
        cuda_free_bytes=free,
        bf16_supported=bf16,
        bnb_available=nf4,
        sibling_loader_count=options.loader_count,
        gpu_vram_reserve_bytes=None
        if reserve is None
        else int(reserve * _BYTES_PER_GIB),
    )
    dtype = {"bf16": torch.bfloat16, "fp16": torch.float16, "fp32": torch.float32}[
        selection.compute_dtype_name
    ]
    model = GroundingModel(
        variant.model_dir,
        device=selection.device_name,
        dtype=dtype,
        quantization=selection.quantization_mode,
    )
    session = LocateAnythingSession(
        model,
        variant.model_asset_id,
        selection.device_name,
        selection.precision,
        mode,
        selection.quantization_mode,
    )
    return LoadedModel(
        session=session,
        asset_id=session.model_asset_id,
        device=session.device_name,
        precision=session.runtime_precision,
        capabilities=("text-locate",),
        metadata={
            "architecture_id": variant.architecture_id,
            "decode_mode": mode,
            "quantization_mode": session.quantization_mode,
            "sibling_loader_count": options.loader_count,
            "load_total_ms": round((perf_counter() - start) * 1000, 3),
        },
    )


def warmup(
    session: LocateAnythingSession, consumers: tuple[str, ...]
) -> dict[str, object]:
    """通过与消费节点相同的推理路径预热单图定位。"""
    from PIL import Image

    _, summary = session.predict(
        image=Image.new("RGB", (64, 64), (32, 32, 32)),
        prompt_items=(LocateAnythingPromptItem("warmup-object", "object", "object"),),
        max_new_tokens=WARMUP_MAX_NEW_TOKENS,
    )
    return summary


def validate(
    session: LocateAnythingSession, result: object, consumers: tuple[str, ...]
) -> dict[str, object]:
    """核对预热返回的资产、设备、精度和图像尺寸。允许空图没有检测框。"""
    if (
        not isinstance(result, dict)
        or session.closed
        or (
            result.get("model_asset_id") != session.model_asset_id
            or result.get("device") != session.device_name
            or result.get("precision") != session.runtime_precision
            or result.get("image_size") != [64, 64]
            or set(consumers) != {"custom.locateanything.text-locate"}
        )
    ):
        raise NodeError("LocateAnything 预热验证失败")
    return {"warmup": "passed", "validated_modes": ["text-locate"]}
