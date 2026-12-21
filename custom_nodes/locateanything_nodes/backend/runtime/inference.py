"""LocateAnything-3B 单图定位。只读取本地配置、词表和 safetensors。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import torch
    from torch import Tensor

from PIL import Image

from amvar_node_sdk.values import NodeError


class GroundingModel:
    """每个会话持有一份权重。注意力缓存、文本和图像仅在单次生成中有效。"""

    def __init__(
        self, directory: Path, *, device: str, dtype: torch.dtype, quantization: str
    ):
        """从预置分片逐个读取参数，按会话选定的计算设备、精度和 NF4 范围存放。"""
        import torch
        from safetensors import safe_open
        from transformers import Qwen2Tokenizer

        self.device = torch.device(device)
        self.dtype = dtype
        self.config = json.loads((directory / "config.json").read_text("utf-8"))
        self.text = self.config["text_config"]
        self.vision = self.config["vision_config"]
        if (
            self.config["model_type"] != "locateanything"
            or self.text["model_type"] != "qwen2"
            or self.text["block_size"] != 6
            or self.vision["model_type"] != "moonvit"
            or self.vision["merge_kernel_size"] != [2, 2]
            or not self.text["tie_word_embeddings"]
        ):
            raise NodeError("需要 LocateAnything-3B 的 MoonViT 和 Qwen2 分片权重")
        self.tokenizer = Qwen2Tokenizer.from_pretrained(
            str(directory), local_files_only=True
        )
        index = json.loads(
            (directory / "model.safetensors.index.json").read_text("utf-8")
        )
        self.weights: dict[str, Tensor] = {}
        self.quantized = {}
        files = index["weight_map"]
        for shard in sorted(set(files.values())):
            path = (directory / shard).resolve()
            if path.parent != directory or path.suffix != ".safetensors":
                raise NodeError("LocateAnything 权重分片必须位于当前模型目录")
            # 在 Windows 上逐张量读取，避免为数 GB 的权重文件创建写时复制映射。
            with safe_open(str(path), framework="pt", backend="pread") as tensors:
                for name, filename in files.items():
                    # 该模型的词嵌入与输出头共享权重。
                    if filename != shard or name == "language_model.lm_head.weight":
                        continue
                    weight = tensors.get_tensor(name).to(
                        device=self.device, dtype=dtype
                    )
                    if weight.ndim == 2 and (
                        (
                            quantization != "none"
                            and name.startswith("language_model.model.layers.")
                        )
                        or (
                            quantization == "nf4-full"
                            and name.startswith("vision_model.encoder.blocks.")
                        )
                    ):
                        from bitsandbytes.functional import quantize_4bit

                        self.quantized[name] = quantize_4bit(
                            weight, quant_type="nf4", compress_statistics=True
                        )
                    else:
                        self.weights[name] = weight

    def linear(self, x: Tensor, name: str) -> Tensor:
        """按层名读取权重，NF4 只量化线性投影，不改变残差精度。"""
        import torch.nn.functional as F

        key = name + ".weight"
        bias = self.weights.get(name + ".bias")
        if key in self.quantized:
            from bitsandbytes import matmul_4bit

            packed, state = self.quantized[key]
            return matmul_4bit(x, packed.t(), quant_state=state, bias=bias)
        return F.linear(x, self.weights[key], bias)

    def norm(self, x: Tensor, name: str) -> Tensor:
        """应用视觉编码器或跨模态投影层的 LayerNorm。"""
        import torch.nn.functional as F

        return F.layer_norm(
            x,
            x.shape[-1:],
            self.weights[name + ".weight"],
            self.weights[name + ".bias"],
        )

    def image_embeddings(self, image: Image.Image) -> Tensor:
        """把单张 RGB 图像映射为 2×2 patch 组，按行排列视觉 token。"""
        import torch
        import torch.nn.functional as F

        patch = self.vision["patch_size"]
        heads = self.vision["num_attention_heads"]
        dim = self.vision["hidden_size"] // heads
        scale = min(1.0, math.sqrt(25600 * patch**2 / (image.width * image.height)))
        width, height = [2 * math.ceil(n * scale / (2 * patch)) for n in image.size]
        if max(width, height) >= 512:
            raise NodeError("图像长宽比超过 LocateAnything 位置编码范围")
        resized = image.resize(
            (width * patch, height * patch), Image.Resampling.BICUBIC
        )
        pixels = torch.frombuffer(bytearray(resized.tobytes()), dtype=torch.uint8)
        pixels = pixels.view(resized.height, resized.width, 3).permute(2, 0, 1)
        pixels = (pixels.float() / 127.5 - 1).to(self.device, self.dtype)
        prefix = "vision_model.patch_embed."
        features = F.conv2d(
            pixels,
            self.weights[prefix + "proj.weight"],
            self.weights[prefix + "proj.bias"],
            stride=patch,
        )
        positions = self.weights[prefix + "pos_emb.weight"].permute(2, 0, 1)
        positions = F.interpolate(
            positions[None], size=(height, width), mode="bicubic"
        )[0]
        x = (features + positions).flatten(1).t().contiguous()

        # 交错的横纵旋转角按网格直接计算，避免常驻完整位置表。
        indices = torch.arange(width * height, device=self.device)
        xy = torch.stack((indices % width, indices // width), dim=1)
        freq = 10000.0 ** (-torch.arange(0, dim, 4, device=self.device).float() / dim)
        angles = (xy[:, None, :] * freq[:, None]).flatten(1)
        phase = torch.polar(torch.ones_like(angles), angles)[:, None, :]

        def rotate(t: Tensor) -> Tensor:
            """为视觉查询和键添加二维 RoPE。"""
            pairs = torch.view_as_complex(t.float().reshape(len(x), heads, -1, 2))
            return (
                torch.view_as_real(pairs * phase)
                .flatten(-2)
                .to(self.dtype)
                .transpose(0, 1)
            )

        for i in range(self.vision["num_hidden_layers"]):
            layer = f"vision_model.encoder.blocks.{i}."
            qkv = self.linear(self.norm(x, layer + "norm0"), layer + "wqkv")
            q, k, v = qkv.view(len(x), 3, heads, dim).unbind(1)
            attended = F.scaled_dot_product_attention(
                rotate(q)[None], rotate(k)[None], v.transpose(0, 1)[None]
            )
            x = x + self.linear(attended[0].transpose(0, 1).reshape_as(x), layer + "wo")
            hidden = self.linear(self.norm(x, layer + "norm1"), layer + "mlp.fc0")
            x = x + self.linear(F.gelu(hidden, approximate="tanh"), layer + "mlp.fc1")
        x = self.norm(x, "vision_model.encoder.final_layernorm")
        groups = (
            x.reshape(height // 2, 2, width // 2, 2, -1)
            .transpose(1, 2)
            .reshape(len(x) // 4, -1)
        )
        hidden = self.linear(self.norm(groups, "mlp1.0"), "mlp1.1")
        return self.linear(F.gelu(hidden), "mlp1.3")

    def next_logits(
        self,
        tokens: list[int],
        image: Tensor | None,
        cache: dict[int, tuple[Tensor, Tensor]],
        parallel: bool,
    ) -> Tensor:
        """执行 Qwen2 增量前向。并行窗口内的预测互相可见，仅缓存已确认的前缀。"""
        import torch
        import torch.nn.functional as F

        cfg = self.text
        heads, kv_heads = cfg["num_attention_heads"], cfg["num_key_value_heads"]
        dim = cfg["hidden_size"] // heads
        offset = cache[0][0].size(1) if cache else 0
        prefix = offset + len(tokens)
        window = cfg["block_size"] if parallel else 0
        ids = tokens + (
            [tokens[-1]] + [cfg["text_mask_token_id"]] * (window - 1)
            if parallel
            else []
        )
        embeddings = self.weights["language_model.model.embed_tokens.weight"]
        inputs = torch.tensor(ids, device=self.device)
        x = F.embedding(inputs, embeddings)
        if image is not None:
            x[inputs == self.config["image_token_index"]] = image
        positions = torch.arange(offset, prefix + window, device=self.device)
        mask = torch.ones(
            len(ids), prefix + window, device=self.device, dtype=torch.bool
        ).tril(offset)
        if parallel:
            positions[-window:] -= 1
            mask[-window:, prefix:] = True
            mask[-window:, prefix - 1] = False
        freq = cfg["rope_theta"] ** (
            -torch.arange(0, dim, 2, device=self.device).float() / dim
        )
        angles = torch.outer(positions.float(), freq).repeat(1, 2)
        cos, sin = angles.cos().to(self.dtype), angles.sin().to(self.dtype)

        def rotate(t: Tensor) -> Tensor:
            """为每个文本注意力头添加一维 RoPE。"""
            a, b = t.chunk(2, dim=-1)
            return t * cos + torch.cat((-b, a), dim=-1) * sin

        def rms(t: Tensor, name: str) -> Tensor:
            """按 Qwen2 的 epsilon 使用 float32 累积均方值。"""
            z = t.float()
            return (
                z * torch.rsqrt(z.square().mean(-1, keepdim=True) + cfg["rms_norm_eps"])
            ).to(self.dtype) * self.weights[name + ".weight"]

        for i in range(cfg["num_hidden_layers"]):
            layer = f"language_model.model.layers.{i}."
            hidden = rms(x, layer + "input_layernorm")
            q, k, v = [
                self.linear(hidden, layer + f"self_attn.{name}_proj")
                .view(len(x), count, dim)
                .transpose(0, 1)
                for name, count in (("q", heads), ("k", kv_heads), ("v", kv_heads))
            ]
            q, k = rotate(q), rotate(k)
            if offset:
                old_k, old_v = cache[i]
                k, v = torch.cat((old_k, k), 1), torch.cat((old_v, v), 1)
            cache[i] = k[:, :prefix], v[:, :prefix]
            attended = F.scaled_dot_product_attention(
                q[None], k[None], v[None], attn_mask=mask, enable_gqa=True
            )
            x = x + self.linear(
                attended[0].transpose(0, 1).reshape_as(x), layer + "self_attn.o_proj"
            )
            hidden = rms(x, layer + "post_attention_layernorm")
            gated = F.silu(self.linear(hidden, layer + "mlp.gate_proj")) * self.linear(
                hidden, layer + "mlp.up_proj"
            )
            x = x + self.linear(gated, layer + "mlp.down_proj")
        return F.linear(
            rms(x[-(window or 1) :], "language_model.model.norm"), embeddings
        ).float()

    def generate(self, image: Image.Image, query: str, mode: str, limit: int) -> str:
        """按模式生成文本和像素框。hybrid 在并行坐标不完整时逐词补齐当前框。"""
        import torch

        with torch.inference_mode():
            return self._decode(image, query, mode, limit)

    def _decode(self, image: Image.Image, query: str, mode: str, limit: int) -> str:
        """使用当前图像特征、查询串和解码模式，最多生成 limit 个 token。"""
        import torch

        features = self.image_embeddings(image)
        prompt = (
            "<|im_start|>system\nYou are a helpful assistant.\n<|im_end|>\n"
            "<|im_start|>user\n<image 1><img>"
            + "<IMG_CONTEXT>"
            * len(features)
            + f"</img>Locate all the instances that matches the following description: {query}."
            "<|im_end|>\n<|im_start|>assistant\n"
        )
        tokens = self.tokenizer.encode(prompt, add_special_tokens=False)
        if len(tokens) + limit > self.text["max_position_embeddings"] or tokens.count(
            self.config["image_token_index"]
        ) != len(features):
            raise NodeError("LocateAnything 提示过长或包含图像占位符")
        cfg = self.config
        result: list[int] = []
        cache = {}
        parallel = mode != "slow"
        while len(result) < limit:
            logits = self.next_logits(
                tokens, features if not cache else None, cache, parallel
            )
            if result:
                scores = logits[:, result]
                logits[:, result] = torch.where(scores > 0, scores / 1.1, scores * 1.1)
            tokens = logits.argmax(-1).tolist()
            null = self.text["null_token_id"]
            if tokens[0] in (null, self.text["eos_token_id"]):
                break
            if parallel and tokens[0] == cfg["box_start_token_id"]:
                if tokens[1] == cfg["none_token_id"]:
                    tokens = [tokens[0], tokens[1], cfg["box_end_token_id"]]
                elif mode == "hybrid":
                    for j in range(1, 6):
                        valid = (
                            cfg["coord_start_token_id"]
                            <= tokens[j]
                            <= cfg["coord_end_token_id"]
                            if j < 5
                            else tokens[j] == cfg["box_end_token_id"]
                        )
                        if not valid:
                            tokens = tokens[:j]
                            parallel = False
                            break
            elif parallel:
                if null in tokens:
                    tokens = tokens[: tokens.index(null)]
                if len(tokens) >= 2 and tokens[-2:] == [cfg["ref_end_token_id"]] * 2:
                    tokens.pop()
            elif mode == "hybrid" and tokens[0] == cfg["box_end_token_id"]:
                parallel = True
            result.extend(tokens)
        return self.tokenizer.decode(result[:limit], skip_special_tokens=False)
