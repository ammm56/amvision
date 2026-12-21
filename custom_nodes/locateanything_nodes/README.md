# LocateAnything 定位节点

`locateanything.nodes` 0.1.10 使用 `amvar_node_sdk >=1.2,<2`。节点包独立构建，权重和 Python 依赖由本地运行环境提供。

| 节点 | 输入和输出 |
|---|---|
| `custom.locateanything.load-checkpoint` | 预热并验证模型，通过 SDK 发布只在当前工作流内有效的模型引用 |
| `custom.locateanything.text-to-prompts` | 按 `</c>`、英文逗号、分号或换行拆分 `text.v1`，去重后输出 `text-prompts.v1` |
| `custom.locateanything.text-locate` | 使用模型、图像和正向文本提示，输出原图像素坐标的 `regions.v1` 与推理摘要 |
| `custom.locateanything.regions-to-prompts` | 将检测框转换为 SAM3 交互分割使用的 `prompt-regions.v1` |

## 构建与安装

在仓库根目录使用开发环境执行以下命令。输出文件须为新路径。

```powershell
conda activate amvision
python -m amvar_node_sdk.build custom_nodes/locateanything_nodes build/locateanything.nodes.zip --publisher amvar
```

工作台的节点包管理页可导入此 ZIP。运行环境须满足 [manifest.json](manifest.json) 的分发版本，包含 Pillow、PyTorch、Transformers、safetensors 和 bitsandbytes。发行时由同目录 Python 提供这些依赖，节点不执行安装命令。CUDA 设备须有匹配的 NVIDIA 驱动。当前清单在安装时也校验 bitsandbytes，CPU 推理不调用量化算子。

## 本地模型

默认资产清单位于 `data/files/models/pretrained/locateanything/detection/default/manifest.json`。其中 `model_asset_id` 为 `locateanything/default`，`architecture_id` 为 `locateanything.pbd.v1`，`model_dir` 指向同目录的 `checkpoints`。本地预置的 LocateAnything-3B 清单标记为仅限非商业研究，使用和分发需遵守模型许可。

加载器从 SDK 的预训练目录读取 `config.json`、Qwen2 词表及分词配置、`model.safetensors.index.json` 和索引列出的分片。PyTorch 执行 MoonViT、跨模态投影和 Qwen2 解码。权重目录中的 Python 脚本不参与加载。模型、图像及分词数据均无需联网。

`auto` 根据可用显存、同批加载的其他模型数量和预留量选择 CUDA 或 CPU。显式 `nf4` 要求 CUDA，`quantize_vision` 控制视觉线性层是否参与量化。`fast` 并行解码，`slow` 逐词解码，`hybrid` 遇到不完整的框时逐词补齐。解码按最高得分选择 token，抑制重复结果。与随机采样得到的框可能有差异。

模型不输出置信度。`regions.v1` 中的 `score` 字段必填，此包固定输出 `null`。面积和类别筛选保留符合条件的无分数框。设置分数阈值或选择最高分时只使用有数值分数的框。分数摘要的 `count` 只统计参与计算的分数。

## 验证

```powershell
conda activate amvision
python -m pytest tests/test_annotation_phase9_custom_nodes.py tests/test_nullable_region_scores.py tests/test_locateanything_real_weight.py
```

真实权重测试从 ZIP 登记四个节点，核对 CPU BF16 和 CUDA NF4 的预热、定位结果、框重叠率及 SAM3 桥接。缺少本地资产时跳过权重测试，缺少 CUDA 时跳过 GPU 用例。
