"""YOLOE runtime session 有界获取入口。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ..payloads.pretrained import (
    normalize_device,
    normalize_precision,
    resolve_yoloe_pretrained_variant,
)
from .sessions import (
    close_runtime_session,
    create_prompt_free_runtime_session,
    create_text_prompt_runtime_session,
    create_visual_prompt_runtime_session,
)


def get_or_create_yoloe_text_prompt_runtime_session(
    *,
    model_series: str,
    model_scale: str,
    device: str,
    precision: str,
    request: Invocation,
) -> object:
    """返回 YOLOE 文本提示推理会话 lease。"""

    return _acquire_session(
        mode="text-prompt",
        model_series=model_series,
        model_scale=model_scale,
        device=device,
        precision=precision,
        request=request,
    )


def get_or_create_yoloe_prompt_free_runtime_session(
    *,
    model_series: str,
    model_scale: str,
    device: str,
    precision: str,
    request: Invocation,
) -> object:
    """返回 YOLOE prompt-free 推理会话 lease。"""

    return _acquire_session(
        mode="prompt-free",
        model_series=model_series,
        model_scale=model_scale,
        device=device,
        precision=precision,
        request=request,
    )


def get_or_create_yoloe_visual_prompt_runtime_session(
    *,
    model_series: str,
    model_scale: str,
    device: str,
    precision: str,
    request: Invocation,
) -> object:
    """返回 YOLOE 视觉提示推理会话 lease。"""

    return _acquire_session(
        mode="visual-prompt",
        model_series=model_series,
        model_scale=model_scale,
        device=device,
        precision=precision,
        request=request,
    )


def _acquire_session(
    *,
    mode: str,
    model_series: str,
    model_scale: str,
    device: str,
    precision: str,
    request: Invocation,
) -> object:
    """规范化配置并从当前进程有界池获取 session。"""

    normalized_device = normalize_device(device)
    normalized_precision = normalize_precision(precision)
    variant = resolve_yoloe_pretrained_variant(
        model_series=model_series,
        model_scale=model_scale,
        prompt_free=mode == "prompt-free",
    )

    key = (
        mode,
        str(variant.checkpoint_path),
        normalized_device,
        normalized_precision,
    )

    def factory() -> object:
        """按当前 mode 创建底层 YOLOE session。"""

        if mode == "text-prompt":
            return create_text_prompt_runtime_session(
                variant=variant,
                device_name=normalized_device,
                precision=normalized_precision,
            )
        if mode == "prompt-free":
            return create_prompt_free_runtime_session(
                variant=variant,
                device_name=normalized_device,
                precision=normalized_precision,
            )
        return create_visual_prompt_runtime_session(
            variant=variant,
            device_name=normalized_device,
            precision=normalized_precision,
        )

    return request.acquire_session(key, factory, close_runtime_session)


__all__ = [
    "get_or_create_yoloe_prompt_free_runtime_session",
    "get_or_create_yoloe_text_prompt_runtime_session",
    "get_or_create_yoloe_visual_prompt_runtime_session",
]
