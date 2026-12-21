"""节点运行时的本地文本编码器 helper。"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

import torch

from amvar_node_sdk.clip import ClipSimpleTokenizer

from .values import NodeError

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TEXT_ENCODERS_ROOT = (
    REPOSITORY_ROOT / "data" / "files" / "models" / "pretrained" / "text-encoders"
)
CLIP_TOKENIZER_ROOT = TEXT_ENCODERS_ROOT / "clip" / "tokenizer"
CLIP_TOKENIZER_BPE_PATH = CLIP_TOKENIZER_ROOT / "bpe_simple_vocab_16e6.txt.gz"
CLIP_VIT_B_32_ROOT = TEXT_ENCODERS_ROOT / "clip" / "vit-b-32"
CLIP_VIT_B_32_PATH = CLIP_VIT_B_32_ROOT / "ViT-B-32.pt"
MOBILECLIP_BLT_ROOT = TEXT_ENCODERS_ROOT / "mobileclip" / "blt"
MOBILECLIP_BLT_TS_PATH = MOBILECLIP_BLT_ROOT / "mobileclip_blt.ts"


@dataclass(frozen=True)
class TextEncoderAssets:
    """描述当前节点运行时需要的文本编码器资产。"""

    clip_tokenizer_bpe_path: Path
    mobileclip_blt_ts_path: Path
    clip_vit_b_32_path: Path | None


class MobileClipTorchScriptTextEncoder:
    """本地 MobileCLIP TorchScript 文本编码器。"""

    def __init__(
        self, *, weight_path: Path, tokenizer: ClipSimpleTokenizer, device: str
    ) -> None:
        self.weight_path = weight_path
        self.tokenizer = tokenizer
        try:
            self.device = torch.device(device)
        except Exception as exc:  # pragma: no cover - 非法 device 由调用参数触发
            raise NodeError("文本编码器收到的 device 不是有效 torch device") from exc
        try:
            # 当前随包 MobileCLIP 权重仍是 TorchScript 文件，不能由只接受
            # ExportedProgram 的 torch.export.load 直接读取。兼容抑制只覆盖这一条
            # 已知弃用提示，资产迁移为 PT2 后即可删除。
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message=r"`torch\.jit\.load` is deprecated\..*",
                    category=DeprecationWarning,
                    module=r"torch\.jit\._serialization",
                )
                self.encoder = torch.jit.load(
                    str(weight_path),
                    map_location=self.device,
                )
        except Exception as exc:  # pragma: no cover - 文件损坏或设备不支持
            raise NodeError(
                "无法加载本地 MobileCLIP TorchScript 文本编码器",
                details={"weight_path": str(weight_path), "device": str(self.device)},
            ) from exc
        self.encoder.eval()

    def tokenize(
        self, texts: str | list[str], *, truncate: bool = True
    ) -> torch.LongTensor:
        """把文本编码为 MobileCLIPTS 使用的 token tensor。"""

        return clip_tokenize(texts, tokenizer=self.tokenizer, truncate=truncate).to(
            self.device
        )

    @torch.inference_mode()
    def encode_text(
        self, tokens: torch.Tensor, *, dtype: torch.dtype = torch.float32
    ) -> torch.Tensor:
        """执行本地 MobileCLIPTS 文本编码。"""

        return self.encoder(tokens).to(dtype)


_MOBILECLIP_BLT_ENCODER_CACHE: dict[
    tuple[str, str, str], MobileClipTorchScriptTextEncoder
] = {}
_MOBILECLIP_BLT_ENCODER_CACHE_LOCK = Lock()


def resolve_text_encoder_assets() -> TextEncoderAssets:
    """解析当前项目本地文本编码器资产。"""

    clip_tokenizer_bpe_path = _require_existing_file(
        CLIP_TOKENIZER_BPE_PATH,
        message="缺少本地 CLIP tokenizer BPE 词表文件",
    )
    mobileclip_blt_ts_path = _require_existing_file(
        MOBILECLIP_BLT_TS_PATH,
        message="缺少本地 MobileCLIP TorchScript 文本编码器权重",
    )
    clip_vit_b_32_path = CLIP_VIT_B_32_PATH if CLIP_VIT_B_32_PATH.is_file() else None
    return TextEncoderAssets(
        clip_tokenizer_bpe_path=clip_tokenizer_bpe_path,
        mobileclip_blt_ts_path=mobileclip_blt_ts_path,
        clip_vit_b_32_path=clip_vit_b_32_path,
    )


def resolve_clip_tokenizer_bpe_path() -> Path:
    """返回本地 CLIP tokenizer BPE 词表路径。"""

    return resolve_text_encoder_assets().clip_tokenizer_bpe_path


def resolve_mobileclip_blt_ts_path() -> Path:
    """返回本地 MobileCLIP BLT TorchScript 权重路径。"""

    return resolve_text_encoder_assets().mobileclip_blt_ts_path


def clip_tokenize(
    texts: str | list[str],
    *,
    tokenizer: ClipSimpleTokenizer | None = None,
    context_length: int = 77,
    truncate: bool = True,
) -> torch.LongTensor:
    """提供 project-native 的 clip.tokenize 等价接口。"""

    clip_tokenizer = tokenizer or load_clip_simple_tokenizer()
    return clip_tokenizer(texts, context_length=context_length, truncate=truncate)


def load_clip_simple_tokenizer(*, bpe_path: Path | None = None) -> ClipSimpleTokenizer:
    """加载本地 CLIP tokenizer。"""

    target_path = bpe_path or resolve_clip_tokenizer_bpe_path()
    return _load_clip_simple_tokenizer_cached(str(target_path))


@lru_cache(maxsize=4)
def _load_clip_simple_tokenizer_cached(bpe_path: str) -> ClipSimpleTokenizer:
    """缓存 CLIP tokenizer。"""

    return ClipSimpleTokenizer(bpe_path=Path(bpe_path))


def get_or_create_mobileclip_blt_text_encoder(
    *, device: str
) -> MobileClipTorchScriptTextEncoder:
    """返回可复用的本地 MobileCLIP BLT 文本编码器。"""

    assets = resolve_text_encoder_assets()
    normalized_device = str(device or "cpu").strip().lower() or "cpu"
    cache_key = (
        str(assets.mobileclip_blt_ts_path),
        str(assets.clip_tokenizer_bpe_path),
        normalized_device,
    )
    with _MOBILECLIP_BLT_ENCODER_CACHE_LOCK:
        cached_encoder = _MOBILECLIP_BLT_ENCODER_CACHE.get(cache_key)
        if cached_encoder is not None:
            return cached_encoder
        encoder = MobileClipTorchScriptTextEncoder(
            weight_path=assets.mobileclip_blt_ts_path,
            tokenizer=load_clip_simple_tokenizer(
                bpe_path=assets.clip_tokenizer_bpe_path
            ),
            device=normalized_device,
        )
        _MOBILECLIP_BLT_ENCODER_CACHE[cache_key] = encoder
        return encoder


def _require_existing_file(path: Path, *, message: str) -> Path:
    """要求路径必须存在且为文件。"""

    if not path.is_file():
        raise NodeError(
            message,
            details={"expected_path": str(path)},
        )
    return path


__all__ = [
    "CLIP_TOKENIZER_BPE_PATH",
    "CLIP_VIT_B_32_PATH",
    "MOBILECLIP_BLT_TS_PATH",
    "ClipSimpleTokenizer",
    "MobileClipTorchScriptTextEncoder",
    "TextEncoderAssets",
    "clip_tokenize",
    "get_or_create_mobileclip_blt_text_encoder",
    "load_clip_simple_tokenizer",
    "resolve_clip_tokenizer_bpe_path",
    "resolve_mobileclip_blt_ts_path",
    "resolve_text_encoder_assets",
]
