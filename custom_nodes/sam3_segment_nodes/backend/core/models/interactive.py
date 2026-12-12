"""SAM3 单图 interactive project-native 运行时。"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import torch
from torch import nn

from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.support.detection import (
    enable_pytorch_cuda_inference_fast_path,
    resolve_execution_device_name,
)

from ..checkpoint.loader import (
    Sam3CheckpointBranches,
    build_sam3_interactive_state_dict,
    load_sam3_checkpoint_branches,
)
from ..postprocess.masks import (
    DEFAULT_MASK_THRESHOLD,
    DEFAULT_POLYGON_SIMPLIFY_RATIO,
    DEFAULT_STABILITY_OFFSET,
    Sam3RegionItem,
    postprocess_sam3_interactive_masks,
)
from ..preprocess.image import PreparedSam3Image, preprocess_sam3_image
from ..prompts.encoding import (
    PreparedSam3InteractivePrompts,
    build_sam3_interactive_prompt_tensors,
)
from ..nn.prompt_mask_modules import (
    PromptEncoder,
    SAM2MaskDecoder,
    SAM2TwoWayTransformer,
)
from ..nn.vision_backbone import (
    PositionEmbeddingSine,
    SAM3VisualBackbone,
    Sam3ViTDetNeck,
    ViT,
    build_sam3_vit_trunk,
    release_rotary_device_caches,
)


@dataclass(frozen=True)
class Sam3InteractivePrediction:
    """描述一次 SAM3 interactive 推理结果。"""

    regions: tuple[Sam3RegionItem, ...]
    summary: dict[str, object]


@dataclass(frozen=True)
class Sam3InteractiveFrameContext:
    """描述一帧已完成预处理与特征提取的 interactive 推理上下文。"""

    prepared_image: PreparedSam3Image
    features: dict[str, object]
    low_res_feature_map: torch.Tensor
    mask_prompt_width: int
    mask_prompt_height: int


@dataclass(frozen=True)
class Sam3InteractivePropagationSeed:
    """描述首帧交互结果交给视频 propagation 的内部 tensor。"""

    mask_logits: torch.Tensor
    object_tokens: torch.Tensor
    prompt_ids: tuple[str, ...]


def _resolve_runtime_torch_dtype(*, device_name: str, precision: str) -> torch.dtype:
    """把节点参数 precision 解析成实际运行 dtype。"""

    normalized_precision = str(precision or "auto").strip().lower()
    if not device_name.startswith("cuda"):
        if normalized_precision not in {"auto", "fp32"}:
            raise InvalidRequestError(
                "SAM3 CPU runtime 只支持 fp32",
                details={"device": device_name, "precision": normalized_precision},
            )
        return torch.float32
    if normalized_precision == "auto":
        return torch.float16
    if normalized_precision == "fp16":
        return torch.float16
    if normalized_precision == "bf16":
        is_bf16_supported = getattr(torch.cuda, "is_bf16_supported", None)
        if not callable(is_bf16_supported) or not bool(is_bf16_supported()):
            raise InvalidRequestError(
                "当前 CUDA device 不支持 bf16",
                details={"device": device_name, "precision": normalized_precision},
            )
        return torch.bfloat16
    return torch.float32


def _resolve_requested_device_name(requested_device_name: str) -> str:
    """把 auto 解析成当前 PyTorch runtime 的最佳可用设备。"""

    if requested_device_name == "auto":
        return "cuda:0" if torch.cuda.is_available() else "cpu"
    return requested_device_name


def _load_compatible_state_dict(
    model: nn.Module,
    source_state_dict: dict[str, torch.Tensor],
    *,
    checkpoint_path: Path,
) -> dict[str, object]:
    """只加载名称和 shape 完全匹配的参数，并拒绝未初始化模型参数。"""

    model_state_dict = model.state_dict()
    shape_mismatches = {
        key: {
            "expected": list(model_state_dict[key].shape),
            "actual": list(value.shape),
        }
        for key, value in source_state_dict.items()
        if key in model_state_dict
        and tuple(model_state_dict[key].shape) != tuple(value.shape)
    }
    if shape_mismatches:
        raise InvalidRequestError(
            "SAM3 checkpoint 与 interactive architecture 的 tensor shape 不兼容",
            details={
                "checkpoint_path": str(checkpoint_path),
                "shape_mismatches": shape_mismatches,
            },
        )
    compatible_state_dict = {
        key: value
        for key, value in source_state_dict.items()
        if key in model_state_dict
        and tuple(model_state_dict[key].shape) == tuple(value.shape)
    }
    incompatible_keys = model.load_state_dict(compatible_state_dict, strict=False)
    missing_parameter_keys = sorted(
        key
        for key in incompatible_keys.missing_keys
        if key in dict(model.named_parameters())
    )
    if missing_parameter_keys:
        raise InvalidRequestError(
            "SAM3 checkpoint 缺少 interactive architecture 必需参数",
            details={
                "checkpoint_path": str(checkpoint_path),
                "missing_parameter_keys": missing_parameter_keys,
            },
        )
    return {
        "loaded_key_count": len(compatible_state_dict),
        "source_key_count": len(source_state_dict),
        "ignored_source_key_count": len(source_state_dict) - len(compatible_state_dict),
    }


class Sam3InteractiveImageModel(nn.Module):
    """只覆盖单图 interactive 分割所需最小接口的 SAM3 模型。"""

    mask_threshold: float = 0.0

    def __init__(self, *, shared_trunk: ViT | None = None) -> None:
        super().__init__()
        self.image_size = 1008
        self.backbone_stride = 14
        self.hidden_dim = 256
        self.mem_dim = 64
        self.num_feature_levels = 3
        self.directly_add_no_mem_embed = True
        self.use_high_res_features_in_sam = True

        self.image_encoder = SAM3VisualBackbone(
            vision_backbone=Sam3ViTDetNeck(
                position_encoding=PositionEmbeddingSine(
                    num_pos_feats=256,
                    normalize=True,
                    scale=None,
                    temperature=10000,
                ),
                d_model=256,
                branch_name="interactive_convs",
                scale_factors=(4.0, 2.0, 1.0),
                trunk=shared_trunk or build_sam3_vit_trunk(),
            ),
            scalp=0,
        )

        self.sam_prompt_embed_dim = self.hidden_dim
        self.sam_image_embedding_size = self.image_size // self.backbone_stride
        self.sam_prompt_encoder = PromptEncoder(
            embed_dim=self.sam_prompt_embed_dim,
            image_embedding_size=(
                self.sam_image_embedding_size,
                self.sam_image_embedding_size,
            ),
            input_image_size=(self.image_size, self.image_size),
            mask_in_chans=16,
        )
        self.sam_mask_decoder = SAM2MaskDecoder(
            num_multimask_outputs=3,
            transformer=SAM2TwoWayTransformer(
                depth=2,
                embedding_dim=self.sam_prompt_embed_dim,
                mlp_dim=2048,
                num_heads=8,
            ),
            transformer_dim=self.sam_prompt_embed_dim,
            iou_head_depth=3,
            iou_head_hidden_dim=256,
            use_high_res_features=True,
            iou_prediction_use_sigmoid=True,
            pred_obj_scores=True,
            pred_obj_scores_mlp=True,
            use_multimask_token_for_obj_ptr=True,
            dynamic_multimask_via_stability=True,
            dynamic_multimask_stability_delta=0.05,
            dynamic_multimask_stability_thresh=0.98,
        )

        self.no_mem_embed = nn.Parameter(torch.zeros(1, 1, self.hidden_dim))

    def forward_image(
        self,
        image_tensor: torch.Tensor,
        *,
        trunk_feature: torch.Tensor | None = None,
    ) -> dict[str, object]:
        """抽取单图视觉特征。"""

        backbone_out = self.image_encoder.forward_image(
            image_tensor,
            trunk_feature=trunk_feature,
        )
        backbone_out["backbone_fpn"][0] = self.sam_mask_decoder.conv_s0(
            backbone_out["backbone_fpn"][0]
        )
        backbone_out["backbone_fpn"][1] = self.sam_mask_decoder.conv_s1(
            backbone_out["backbone_fpn"][1]
        )
        return backbone_out

    def _prepare_backbone_features(
        self,
        backbone_out: dict[str, object],
        *,
        batch: int = 1,
    ) -> tuple[
        dict[str, object], list[torch.Tensor], list[torch.Tensor], list[tuple[int, int]]
    ]:
        """按 SAM2 predictor 的约定整理视觉特征。"""

        if batch > 1:
            backbone_out = {
                **backbone_out,
                "backbone_fpn": [
                    feat.expand(batch, -1, -1, -1)
                    for feat in backbone_out["backbone_fpn"]
                ],
                "vision_pos_enc": [
                    pos.expand(batch, -1, -1, -1)
                    for pos in backbone_out["vision_pos_enc"]
                ],
            }
        feature_maps = backbone_out["backbone_fpn"][-self.num_feature_levels :]
        vision_pos_embeds = backbone_out["vision_pos_enc"][-self.num_feature_levels :]
        feat_sizes = [
            (tensor.shape[-2], tensor.shape[-1]) for tensor in vision_pos_embeds
        ]
        vision_feats = [tensor.flatten(2).permute(2, 0, 1) for tensor in feature_maps]
        vision_pos_embeds = [
            tensor.flatten(2).permute(2, 0, 1) for tensor in vision_pos_embeds
        ]
        return backbone_out, vision_feats, vision_pos_embeds, feat_sizes

    def extract_interactive_features(
        self,
        prepared_image: PreparedSam3Image,
        *,
        trunk_feature: torch.Tensor | None = None,
    ) -> dict[str, object]:
        """把输入图片转换成 interactive prompt 推理需要的特征。"""

        backbone_out = self.forward_image(
            prepared_image.image_tensor,
            trunk_feature=trunk_feature,
        )
        _, vision_feats, _vision_pos_embeds, feat_sizes = (
            self._prepare_backbone_features(backbone_out)
        )
        if self.directly_add_no_mem_embed:
            vision_feats[-1] = vision_feats[-1] + self.no_mem_embed.to(
                vision_feats[-1].dtype
            )
        feature_maps = [
            feat.permute(1, 2, 0).view(1, -1, *feat_size)
            for feat, feat_size in zip(vision_feats, feat_sizes)
        ]
        return {
            "image_embed": feature_maps[-1],
            "high_res_feats": feature_maps[:-1],
            "low_res_feature_map": feature_maps[-1],
        }

    def predict_mask_logits(
        self,
        *,
        features: dict[str, object],
        prompts: PreparedSam3InteractivePrompts,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        """运行 prompt encoder + mask decoder，输出低分辨率 mask logits 与得分。"""

        mask_logits, iou_scores, final_scores, _object_tokens = (
            self._predict_mask_logits_and_tokens(
                features=features,
                prompts=prompts,
            )
        )
        return mask_logits, iou_scores, final_scores

    def predict_mask_logits_and_tokens(
        self,
        *,
        features: dict[str, object],
        prompts: PreparedSam3InteractivePrompts,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        """同时返回视频 propagation 所需的 interactive object tokens。"""

        return self._predict_mask_logits_and_tokens(
            features=features,
            prompts=prompts,
        )

    def _predict_mask_logits_and_tokens(
        self,
        *,
        features: dict[str, object],
        prompts: PreparedSam3InteractivePrompts,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        """执行 interactive decoder，并保留最佳 mask 对应的 token。"""

        image_embed = features["image_embed"]
        batch_size = _read_prepared_prompt_batch_size(prompts)
        point_inputs = None
        if prompts.point_coords is not None and prompts.point_labels is not None:
            point_inputs = (prompts.point_coords, prompts.point_labels)
        else:
            # SAM3 参考实现即使只有 Box 或 Mask，也会加入一个 label=-1 的
            # 空点 token。省略它会改变 sparse prompt token 序列并显著影响结果。
            point_inputs = (
                torch.zeros(
                    (batch_size, 1, 2),
                    dtype=image_embed.dtype,
                    device=image_embed.device,
                ),
                -torch.ones(
                    (batch_size, 1),
                    dtype=torch.int32,
                    device=image_embed.device,
                ),
            )
        _synchronize_cuda_tensor(features["image_embed"])
        prompt_encoder_started_at = perf_counter()
        prompt_masks = prompts.prompt_masks
        if prompt_masks is not None:
            prompt_size = tuple(
                int(size) * 4 for size in self.sam_prompt_encoder.image_embedding_size
            )
            if tuple(prompt_masks.shape[-2:]) != prompt_size:
                prompt_masks = torch.nn.functional.interpolate(
                    prompt_masks,
                    size=prompt_size,
                    mode="bilinear",
                    align_corners=False,
                    antialias=True,
                )
        sparse_embeddings, dense_embeddings = self.sam_prompt_encoder(
            points=point_inputs,
            boxes=prompts.boxes,
            masks=prompt_masks,
        )
        sparse_embeddings = sparse_embeddings.to(dtype=image_embed.dtype)
        dense_embeddings = dense_embeddings.to(dtype=image_embed.dtype)
        _synchronize_cuda_tensor(sparse_embeddings)
        self.last_prompt_encoder_ms = round(
            (perf_counter() - prompt_encoder_started_at) * 1000,
            3,
        )
        high_res_feats = features["high_res_feats"]
        batched_mode = batch_size > 1
        multimask_output = _should_use_multimask_output(prompts)
        _synchronize_cuda_tensor(image_embed)
        decoder_started_at = perf_counter()
        mask_logits, iou_scores, sam_tokens_out, object_score_logits = (
            self.sam_mask_decoder(
                image_embeddings=image_embed,
                image_pe=self.sam_prompt_encoder.get_dense_pe().to(
                    dtype=image_embed.dtype,
                    device=image_embed.device,
                ),
                sparse_prompt_embeddings=sparse_embeddings,
                dense_prompt_embeddings=dense_embeddings,
                multimask_output=multimask_output,
                repeat_image=batched_mode,
                high_res_features=high_res_feats,
            )
        )
        _synchronize_cuda_tensor(mask_logits)
        self.last_mask_decoder_ms = round(
            (perf_counter() - decoder_started_at) * 1000,
            3,
        )
        # 与 SAM3 tracker 参考实现一致：object score 小于等于零时必须把
        # mask 设为 NO_OBJ_SCORE，不能把无对象 logits 继续交给阈值后处理。
        object_is_present = object_score_logits > 0
        mask_logits = torch.where(
            object_is_present[:, :, None, None],
            mask_logits,
            torch.tensor(
                -1024.0,
                dtype=mask_logits.dtype,
                device=mask_logits.device,
            ),
        )
        final_scores = iou_scores
        if multimask_output:
            # SAM3 使用 IoU head 选择单点提示的最佳候选。
            best_mask_indexes = iou_scores.argmax(dim=1)
            batch_indexes = torch.arange(
                mask_logits.shape[0],
                device=mask_logits.device,
            )
            selected_iou_scores = iou_scores[
                batch_indexes,
                best_mask_indexes,
            ]
            selected_sam_tokens = sam_tokens_out[
                batch_indexes,
                best_mask_indexes,
            ]
            mask_logits = mask_logits[batch_indexes, best_mask_indexes].unsqueeze(1)
            iou_scores = selected_iou_scores.unsqueeze(1)
            final_scores = selected_iou_scores
        else:
            final_scores = final_scores.squeeze(1)
            selected_sam_tokens = sam_tokens_out[:, 0]
        if object_score_logits.ndim == 2:
            final_scores = torch.where(
                object_is_present.squeeze(1),
                final_scores,
                torch.zeros_like(final_scores),
            )
        self.last_multimask_output = multimask_output
        return mask_logits, iou_scores, final_scores, selected_sam_tokens

    def set_imgsz(self, imgsz: list[int] = [1008, 1008]) -> None:
        """更新输入尺寸。"""

        self.image_encoder.set_imgsz(imgsz)


def build_sam3_interactive_image_model(
    *,
    checkpoint_path: Path,
    requested_device_name: str,
    precision: str,
    checkpoint_branches: Sam3CheckpointBranches | None = None,
) -> tuple[Sam3InteractiveImageModel, str, torch.dtype]:
    """构建并加载 project-native SAM3 interactive 单图模型。"""

    resolved_device_name = resolve_execution_device_name(
        torch_module=torch,
        requested_device_name=_resolve_requested_device_name(requested_device_name),
    )
    enable_pytorch_cuda_inference_fast_path(
        torch_module=torch, device_name=resolved_device_name
    )
    runtime_torch_dtype = _resolve_runtime_torch_dtype(
        device_name=resolved_device_name, precision=precision
    )

    model = Sam3InteractiveImageModel()
    interactive_state_dict = build_sam3_interactive_state_dict(
        checkpoint_branches or load_sam3_checkpoint_branches(checkpoint_path)
    )
    compatibility_summary = _load_compatible_state_dict(
        model,
        interactive_state_dict,
        checkpoint_path=checkpoint_path,
    )
    model.checkpoint_compatibility_summary = compatibility_summary
    model.eval()
    model.to(device=torch.device(resolved_device_name), dtype=runtime_torch_dtype)
    return model, resolved_device_name, runtime_torch_dtype


class Sam3InteractiveRuntimeSession:
    """封装单图 interactive 推理的可复用会话。"""

    def __init__(
        self,
        *,
        checkpoint_path: Path,
        model_asset_id: str,
        architecture_id: str,
        requested_device_name: str,
        precision: str,
        checkpoint_branches: Sam3CheckpointBranches | None = None,
        checkpoint_sha256: str | None = None,
        prebuilt_model: Sam3InteractiveImageModel | None = None,
        resolved_device_name: str | None = None,
        runtime_torch_dtype: torch.dtype | None = None,
        owns_model: bool = True,
        shared_trunk_cache: object | None = None,
    ) -> None:
        self.model_asset_id = model_asset_id
        self.architecture_id = architecture_id
        self.checkpoint_path = checkpoint_path
        self.precision = precision
        self.checkpoint_sha256 = str(checkpoint_sha256 or "").strip()
        self.session_generation = uuid4().hex
        self._owns_model = bool(owns_model)
        self._shared_trunk_cache = shared_trunk_cache
        if prebuilt_model is None:
            self.model, self.device_name, self.runtime_torch_dtype = (
                build_sam3_interactive_image_model(
                    checkpoint_path=checkpoint_path,
                    requested_device_name=requested_device_name,
                    precision=precision,
                    checkpoint_branches=checkpoint_branches,
                )
            )
        else:
            if resolved_device_name is None or runtime_torch_dtype is None:
                raise ValueError("prebuilt_model 必须同时提供 device 与 dtype")
            self.model = prebuilt_model
            self.device_name = resolved_device_name
            self.runtime_torch_dtype = runtime_torch_dtype
        self._feature_cache_key: str | None = None
        self._feature_cache_context: Sam3InteractiveFrameContext | None = None
        self._feature_cache_hits = 0
        self._feature_cache_misses = 0
        self._last_preprocess_ms = 0.0
        self._last_backbone_ms = 0.0
        self._last_feature_cache_hit = False
        self._last_feature_cache_identity_source = "encoded-bytes-sha256"

    @torch.inference_mode()
    def prepare_frame_context(
        self,
        *,
        image_bytes: bytes,
        image_payload: object,
        image_content_sha256: str | None = None,
    ) -> Sam3InteractiveFrameContext:
        """预处理图片并提取可复用的单帧 interactive 特征。"""

        preprocess_started_at = perf_counter()
        prepared_image = preprocess_sam3_image(
            image_bytes,
            image_payload=image_payload,
            precision="fp16"
            if self.runtime_torch_dtype == torch.float16
            else "bf16"
            if self.runtime_torch_dtype == torch.bfloat16
            else "fp32",
        )
        prepared_image = PreparedSam3Image(
            image_tensor=prepared_image.image_tensor.to(
                device=self.model.no_mem_embed.device, dtype=self.runtime_torch_dtype
            ),
            original_width=prepared_image.original_width,
            original_height=prepared_image.original_height,
            target_width=prepared_image.target_width,
            target_height=prepared_image.target_height,
            scale_x=prepared_image.scale_x,
            scale_y=prepared_image.scale_y,
        )
        self._last_preprocess_ms = round(
            (perf_counter() - preprocess_started_at) * 1000,
            3,
        )
        _synchronize_cuda_tensor(prepared_image.image_tensor)
        backbone_started_at = perf_counter()
        trunk_feature = None
        if self._shared_trunk_cache is not None:
            get_or_compute = getattr(
                self._shared_trunk_cache,
                "get_or_compute",
                None,
            )
            if callable(get_or_compute):
                cache_identity = image_content_sha256 or sha256(image_bytes).hexdigest()
                trunk_feature = get_or_compute(
                    image_identity=cache_identity,
                    image_tensor=prepared_image.image_tensor,
                    trunk=self.model.image_encoder.vision_backbone.trunk,
                )
        features = self.model.extract_interactive_features(
            prepared_image,
            trunk_feature=trunk_feature,
        )
        _synchronize_cuda_tensor(features["image_embed"])
        self._last_backbone_ms = round(
            (perf_counter() - backbone_started_at) * 1000,
            3,
        )
        mask_prompt_height, mask_prompt_width = (
            self.model.sam_prompt_encoder.mask_input_size
        )
        context = Sam3InteractiveFrameContext(
            prepared_image=prepared_image,
            features=features,
            low_res_feature_map=features["low_res_feature_map"],
            mask_prompt_width=mask_prompt_width,
            mask_prompt_height=mask_prompt_height,
        )
        return context

    def get_or_prepare_frame_context(
        self,
        *,
        image_bytes: bytes,
        image_payload: object,
    ) -> tuple[Sam3InteractiveFrameContext, bool]:
        """只保留最近一张图片的 interactive feature context。"""

        image_content_sha256, identity_source = _resolve_image_content_identity(
            image_bytes=image_bytes,
            image_payload=image_payload,
        )
        self._last_feature_cache_identity_source = identity_source
        cache_key = "|".join(
            (
                self.model_asset_id,
                self.architecture_id,
                self.session_generation,
                self.checkpoint_sha256,
                self.device_name,
                str(self.runtime_torch_dtype),
                "1008x1008",
                image_content_sha256,
            )
        )
        if (
            self._feature_cache_key == cache_key
            and self._feature_cache_context is not None
        ):
            self._feature_cache_hits += 1
            self._last_preprocess_ms = 0.0
            self._last_backbone_ms = 0.0
            self._last_feature_cache_hit = True
            return self._feature_cache_context, True
        context = self.prepare_frame_context(
            image_bytes=image_bytes,
            image_payload=image_payload,
            image_content_sha256=image_content_sha256,
        )
        self._feature_cache_context = context
        self._feature_cache_key = cache_key
        self._feature_cache_misses += 1
        self._last_feature_cache_hit = False
        return context, False

    @torch.inference_mode()
    def predict_from_frame_context(
        self,
        *,
        frame_context: Sam3InteractiveFrameContext,
        prompt_items: tuple[object, ...],
        refine_iterations: int = 2,
        mask_threshold: float = DEFAULT_MASK_THRESHOLD,
        stability_offset: float = DEFAULT_STABILITY_OFFSET,
        min_component_area: int | None = None,
        polygon_simplify_ratio: float = DEFAULT_POLYGON_SIMPLIFY_RATIO,
        max_prompt_batch_size: int | None = None,
    ) -> Sam3InteractivePrediction:
        """复用已提取的单帧特征执行 interactive prompt 推理。"""

        prepared_image = frame_context.prepared_image
        normalized_refine_iterations = max(1, min(int(refine_iterations), 3))
        mask_logits_list: list[torch.Tensor] = []
        final_scores_list: list[torch.Tensor] = []
        prompt_prepare_ms = 0.0
        prompt_encoder_ms = 0.0
        decoder_ms = 0.0
        used_multimask_output = False
        sparse_prompt_kinds = {
            str(getattr(item, "prompt_kind", "")) for item in prompt_items
        }
        can_batch_sparse_prompts = len(
            sparse_prompt_kinds
        ) == 1 and sparse_prompt_kinds.issubset({"point", "box"})
        batch_size = max_prompt_batch_size or len(prompt_items)
        prompt_batches = (
            tuple(
                prompt_items[start : start + batch_size]
                for start in range(0, len(prompt_items), batch_size)
            )
            if can_batch_sparse_prompts
            else tuple((prompt_item,) for prompt_item in prompt_items)
        )
        for prompt_batch in prompt_batches:
            prompt_prepare_started_at = perf_counter()
            prompts = build_sam3_interactive_prompt_tensors(
                tuple(prompt_batch),
                source_width=prepared_image.original_width,
                source_height=prepared_image.original_height,
                target_width=prepared_image.target_width,
                target_height=prepared_image.target_height,
                mask_prompt_width=frame_context.mask_prompt_width,
                mask_prompt_height=frame_context.mask_prompt_height,
                device=self.model.no_mem_embed.device,
                prompt_mask_dtype=self.runtime_torch_dtype,
            )
            prompt_prepare_ms += (perf_counter() - prompt_prepare_started_at) * 1000
            item_mask_logits, _item_iou_scores, item_final_scores = (
                self.model.predict_mask_logits(
                    features=frame_context.features,
                    prompts=prompts,
                )
            )
            prompt_encoder_ms += float(
                getattr(self.model, "last_prompt_encoder_ms", 0.0)
            )
            decoder_ms += float(getattr(self.model, "last_mask_decoder_ms", 0.0))
            used_multimask_output = used_multimask_output or bool(
                getattr(self.model, "last_multimask_output", False)
            )
            for _refine_index in range(1, normalized_refine_iterations):
                refine_mask_logits = torch.nn.functional.interpolate(
                    item_mask_logits,
                    size=(
                        prepared_image.target_height,
                        prepared_image.target_width,
                    ),
                    mode="bilinear",
                    align_corners=False,
                )
                refined_prompts = PreparedSam3InteractivePrompts(
                    point_coords=None,
                    point_labels=None,
                    boxes=None,
                    prompt_masks=refine_mask_logits,
                    prompt_ids=prompts.prompt_ids,
                    prompt_kinds=tuple("mask" for _ in prompts.prompt_kinds),
                )
                item_mask_logits, _item_iou_scores, item_final_scores = (
                    self.model.predict_mask_logits(
                        features=frame_context.features,
                        prompts=refined_prompts,
                    )
                )
                prompt_encoder_ms += float(
                    getattr(self.model, "last_prompt_encoder_ms", 0.0)
                )
                decoder_ms += float(getattr(self.model, "last_mask_decoder_ms", 0.0))
            mask_logits_list.append(item_mask_logits)
            final_scores_list.append(item_final_scores.reshape(-1))
        mask_logits = torch.cat(mask_logits_list, dim=0)
        final_scores = torch.cat(final_scores_list, dim=0)
        prompt_prepare_ms = round(prompt_prepare_ms, 3)
        prompt_encoder_ms = round(prompt_encoder_ms, 3)
        decoder_ms = round(decoder_ms, 3)
        postprocess_started_at = perf_counter()
        # 参考实现先恢复到模型输入分辨率，再映射回源图。直接从 decoder
        # 低分辨率放大到源图会改变边界插值，尤其影响小目标和细边缘。
        high_resolution_mask_logits = torch.nn.functional.interpolate(
            mask_logits.float(),
            size=(
                prepared_image.target_height,
                prepared_image.target_width,
            ),
            mode="bilinear",
            align_corners=False,
        )
        region_items = postprocess_sam3_interactive_masks(
            high_resolution_mask_logits,
            source_width=prepared_image.original_width,
            source_height=prepared_image.original_height,
            prompt_items=prompt_items,
            scores=final_scores,
            threshold=mask_threshold,
            stability_offset=stability_offset,
            min_component_area=min_component_area,
            polygon_simplify_ratio=polygon_simplify_ratio,
        )
        postprocess_ms = round((perf_counter() - postprocess_started_at) * 1000, 3)
        prompt_kinds = sorted({str(item.prompt_kind) for item in prompt_items})
        summary = {
            "project_native": True,
            "model_asset_id": self.model_asset_id,
            "architecture_id": self.architecture_id,
            "device": self.device_name,
            "precision": "fp16"
            if self.runtime_torch_dtype == torch.float16
            else "bf16"
            if self.runtime_torch_dtype == torch.bfloat16
            else "fp32",
            "prompt_count": len(prompt_items),
            "prompt_kinds": prompt_kinds,
            "region_count": len(region_items),
            "inference_mode": "interactive-segment",
            "postprocess_profile": "sam3-default",
            "mask_threshold": mask_threshold,
            "stability_offset": stability_offset,
            "min_component_area": min_component_area,
            "polygon_simplify_ratio": polygon_simplify_ratio,
            "checkpoint_compatibility": dict(
                getattr(self.model, "checkpoint_compatibility_summary", {})
            ),
            "feature_cache": {
                "scope": "latest-image",
                "key_components": [
                    "session-generation",
                    "model-asset",
                    "device",
                    "precision",
                    "inference-profile",
                    "image-content-sha256",
                ],
                "hit": self._last_feature_cache_hit,
                "hits": self._feature_cache_hits,
                "misses": self._feature_cache_misses,
                "session_generation": self.session_generation,
                "checkpoint_sha256": self.checkpoint_sha256 or None,
                "identity_source": self._last_feature_cache_identity_source,
            },
            "timings_ms": {
                "preprocess": self._last_preprocess_ms,
                "backbone": self._last_backbone_ms,
                "prompt_prepare": prompt_prepare_ms,
                "prompt_encoder": prompt_encoder_ms,
                "decoder": decoder_ms,
                "postprocess": postprocess_ms,
            },
            "prompt_batching": (
                "homogeneous-sparse"
                if can_batch_sparse_prompts and len(prompt_items) > 1
                else "single"
            ),
            "largest_prompt_batch": max(map(len, prompt_batches), default=0),
            "single_point_multimask_selection": used_multimask_output,
            "refine_iterations": normalized_refine_iterations,
            "cuda_memory": _read_cuda_memory_summary(self.device_name),
        }
        return Sam3InteractivePrediction(regions=tuple(region_items), summary=summary)

    @torch.inference_mode()
    def build_propagation_seed(
        self,
        *,
        frame_context: Sam3InteractiveFrameContext,
        prompt_items: tuple[object, ...],
        refine_iterations: int = 2,
    ) -> Sam3InteractivePropagationSeed:
        """生成首帧 mask logits 与 object token，不执行区域后处理。"""

        if not prompt_items:
            raise InvalidRequestError("SAM3 视频 propagation 至少需要一个 prompt")
        normalized_refine_iterations = max(1, int(refine_iterations))
        prepared_image = frame_context.prepared_image
        prompt_kinds = {
            str(getattr(item, "prompt_kind", "")) for item in prompt_items
        }
        can_batch = len(prompt_kinds) == 1 and prompt_kinds.issubset(
            {"point", "box"}
        )
        prompt_batches = (
            (prompt_items,)
            if can_batch
            else tuple((item,) for item in prompt_items)
        )
        mask_logits_items: list[torch.Tensor] = []
        object_token_items: list[torch.Tensor] = []
        prompt_ids: list[str] = []
        for prompt_batch in prompt_batches:
            prompts = build_sam3_interactive_prompt_tensors(
                tuple(prompt_batch),
                source_width=prepared_image.original_width,
                source_height=prepared_image.original_height,
                target_width=prepared_image.target_width,
                target_height=prepared_image.target_height,
                mask_prompt_width=frame_context.mask_prompt_width,
                mask_prompt_height=frame_context.mask_prompt_height,
                device=self.model.no_mem_embed.device,
                prompt_mask_dtype=self.runtime_torch_dtype,
            )
            (
                current_mask_logits,
                _iou_scores,
                _final_scores,
                current_object_tokens,
            ) = self.model.predict_mask_logits_and_tokens(
                features=frame_context.features,
                prompts=prompts,
            )
            for _ in range(1, normalized_refine_iterations):
                refine_mask = torch.nn.functional.interpolate(
                    current_mask_logits,
                    size=(
                        prepared_image.target_height,
                        prepared_image.target_width,
                    ),
                    mode="bilinear",
                    align_corners=False,
                )
                refined_prompts = PreparedSam3InteractivePrompts(
                    point_coords=None,
                    point_labels=None,
                    boxes=None,
                    prompt_masks=refine_mask,
                    prompt_ids=prompts.prompt_ids,
                    prompt_kinds=tuple(
                        "mask" for _ in prompts.prompt_kinds
                    ),
                )
                (
                    current_mask_logits,
                    _iou_scores,
                    _final_scores,
                    current_object_tokens,
                ) = self.model.predict_mask_logits_and_tokens(
                    features=frame_context.features,
                    prompts=refined_prompts,
                )
            mask_logits_items.append(
                torch.nn.functional.interpolate(
                    current_mask_logits.float(),
                    size=(
                        prepared_image.target_height,
                        prepared_image.target_width,
                    ),
                    mode="bilinear",
                    align_corners=False,
                )
            )
            object_token_items.append(current_object_tokens)
            prompt_ids.extend(prompts.prompt_ids)
        return Sam3InteractivePropagationSeed(
            mask_logits=torch.cat(mask_logits_items, dim=0),
            object_tokens=torch.cat(object_token_items, dim=0),
            prompt_ids=tuple(prompt_ids),
        )

    @torch.inference_mode()
    def predict(
        self,
        *,
        image_bytes: bytes,
        image_payload: object,
        prompt_items: tuple[object, ...],
        refine_iterations: int = 2,
        mask_threshold: float = DEFAULT_MASK_THRESHOLD,
        stability_offset: float = DEFAULT_STABILITY_OFFSET,
        min_component_area: int | None = None,
        polygon_simplify_ratio: float = DEFAULT_POLYGON_SIMPLIFY_RATIO,
        max_prompt_batch_size: int | None = None,
    ) -> Sam3InteractivePrediction:
        """内部自动预处理并完成 interactive 推理。"""

        frame_context, _cache_hit = self.get_or_prepare_frame_context(
            image_bytes=image_bytes, image_payload=image_payload
        )
        return self.predict_from_frame_context(
            frame_context=frame_context,
            prompt_items=prompt_items,
            refine_iterations=refine_iterations,
            mask_threshold=mask_threshold,
            stability_offset=stability_offset,
            min_component_area=min_component_area,
            polygon_simplify_ratio=polygon_simplify_ratio,
            max_prompt_batch_size=max_prompt_batch_size,
        )

    def close(self) -> None:
        """释放模型引用和可回收的 CUDA 显存。"""

        if self._owns_model:
            release_rotary_device_caches(self.model)
            self.model.to(device=torch.device("cpu"))
        self._feature_cache_context = None
        self._feature_cache_key = None
        if self._owns_model and torch.cuda.is_available():
            torch.cuda.empty_cache()


def _should_use_multimask_output(
    prompts: PreparedSam3InteractivePrompts,
) -> bool:
    """单正点且没有 Box 时生成多个候选，并由模型得分选择最佳 Mask。"""

    if not prompts.prompt_kinds or any(
        prompt_kind != "point" for prompt_kind in prompts.prompt_kinds
    ):
        return False
    if prompts.point_labels is None:
        return False
    valid_label_counts = (prompts.point_labels >= 0).sum(dim=1)
    positive_label_counts = (prompts.point_labels == 1).sum(dim=1)
    return bool(
        torch.all(valid_label_counts == 1).item()
        and torch.all(positive_label_counts == 1).item()
    )


def _read_prepared_prompt_batch_size(
    prompts: PreparedSam3InteractivePrompts,
) -> int:
    """按 Point、Box、Mask 的真实输入优先级读取 Prompt batch。"""

    if prompts.point_coords is not None:
        return int(prompts.point_coords.shape[0])
    if prompts.boxes is not None:
        return int(prompts.boxes.shape[0])
    if prompts.prompt_masks is not None:
        return int(prompts.prompt_masks.shape[0])
    return 1


def _resolve_image_content_identity(
    *,
    image_bytes: bytes,
    image_payload: object,
) -> tuple[str, str]:
    """优先使用 image-ref 自带内容摘要，缺失时回退到实际读取字节。"""

    if isinstance(image_payload, dict):
        content_sha256 = str(image_payload.get("content_sha256") or "").strip()
        if content_sha256:
            return content_sha256, "payload-content-sha256"
    return sha256(image_bytes).hexdigest(), "encoded-bytes-sha256"


def _synchronize_cuda_tensor(value: object) -> None:
    """在计时边界同步相关 CUDA device，避免异步执行污染阶段耗时。"""

    if not torch.is_tensor(value) or value.device.type != "cuda":
        return
    torch.cuda.synchronize(value.device)


def _read_cuda_memory_summary(device_name: str) -> dict[str, int] | None:
    """读取当前 session 设备的 CUDA 显存诊断值。"""

    if not device_name.startswith("cuda") or not torch.cuda.is_available():
        return None
    device = torch.device(device_name)
    return {
        "allocated_bytes": int(torch.cuda.memory_allocated(device)),
        "reserved_bytes": int(torch.cuda.memory_reserved(device)),
        "max_allocated_bytes": int(torch.cuda.max_memory_allocated(device)),
        "max_reserved_bytes": int(torch.cuda.max_memory_reserved(device)),
    }


__all__ = [
    "Sam3InteractiveFrameContext",
    "Sam3InteractiveImageModel",
    "Sam3InteractivePrediction",
    "Sam3InteractiveRuntimeSession",
    "build_sam3_interactive_image_model",
]
