"""旧版节点的文本模型导入路径，资源只在读取时解析。"""

from amvar_text import *  # noqa: F403

from .model_tools import pretrained_root


def __getattr__(name):
    """兼容历史插件导入的三个路径常量。"""
    files = {
        "CLIP_TOKENIZER_BPE_PATH": "clip/tokenizer/bpe_simple_vocab_16e6.txt.gz",
        "CLIP_VIT_B_32_PATH": "clip/vit-b-32/ViT-B-32.pt",
        "MOBILECLIP_BLT_TS_PATH": "mobileclip/blt/mobileclip_blt.ts",
    }
    if name not in files:
        raise AttributeError(name)
    return pretrained_root() / "text-encoders" / files[name]
