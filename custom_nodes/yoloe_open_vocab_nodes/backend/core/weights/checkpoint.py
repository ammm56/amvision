"""只读项目预置的纯张量权重。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import torch

from amvar_node_sdk.values import NodeError


@dataclass(frozen=True)
class PromptFreeCheckpointArtifacts:
    """描述 prompt-free checkpoint 解析后的关键信息。"""

    checkpoint_path: Path
    model_name: str
    model_scale: str
    model_config: dict[str, object]
    class_names: dict[int, str]
    input_size: tuple[int, int]
    state_dict: dict[str, torch.Tensor]


def load_prompt_free_checkpoint_artifacts(
    *, checkpoint_path: Path
) -> PromptFreeCheckpointArtifacts:
    """读取独立权重，禁止加载序列化的上游模型类。"""
    payload = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    if (
        not isinstance(payload, dict)
        or payload.get("format_id") != "amvar.yoloe.weights.v1"
    ):
        raise NodeError("需要 amvar YOLOE 纯张量权重")
    state = payload.get("state_dict")
    if (
        not isinstance(state, dict)
        or not state
        or not all(
            isinstance(key, str) and isinstance(tensor, torch.Tensor)
            for key, tensor in state.items()
        )
    ):
        raise NodeError("YOLOE 权重内容不完整")
    return PromptFreeCheckpointArtifacts(
        checkpoint_path=checkpoint_path,
        model_name=payload["model_name"],
        model_scale=payload["model_scale"],
        model_config=payload["model_config"],
        class_names=payload["class_names"],
        input_size=tuple(payload["input_size"]),
        state_dict=state,
    )


def is_ignored_text_prompt_checkpoint_key(key: str) -> bool:
    """判断 text/visual prompt runtime 可忽略的 fused-only checkpoint 分支。"""

    return ".lrpc." in key or ".one2one_" in key
