"""供本地视觉语言模型复用的 CLIP 分词器。"""

from __future__ import annotations

import gzip
import html
from functools import lru_cache
from pathlib import Path

import torch

from .values import NodeError

try:
    import regex as regex_re
except ImportError as exc:  # pragma: no cover - 当前环境已安装 regex
    raise RuntimeError("当前运行环境缺少 regex，无法加载本地文本编码器") from exc

try:
    import ftfy
except ImportError:  # pragma: no cover - 开发环境可选依赖
    ftfy = None


class ClipSimpleTokenizer:
    """本地 CLIP BPE tokenizer。"""

    def __init__(self, *, bpe_path: Path) -> None:
        self.bpe_path = bpe_path
        self.byte_encoder = _bytes_to_unicode()
        self.byte_decoder = {value: key for key, value in self.byte_encoder.items()}
        merges = gzip.open(bpe_path, "rt", encoding="utf-8").read().split("\n")
        merges = merges[1 : 49152 - 256 - 2 + 1]
        merge_pairs = [tuple(merge.split()) for merge in merges if merge.strip()]
        vocab = list(_bytes_to_unicode().values())
        vocab += [f"{value}</w>" for value in vocab]
        vocab.extend("".join(merge) for merge in merge_pairs)
        vocab.extend(["<|startoftext|>", "<|endoftext|>"])
        self.encoder = dict(zip(vocab, range(len(vocab))))
        self.decoder = {value: key for key, value in self.encoder.items()}
        self.bpe_ranks = dict(zip(merge_pairs, range(len(merge_pairs))))
        self.cache = {
            "<|startoftext|>": "<|startoftext|>",
            "<|endoftext|>": "<|endoftext|>",
        }
        self.pattern = regex_re.compile(
            r"""<\|startoftext\|>|<\|endoftext\|>|'s|'t|'re|'ve|'m|'ll|'d|[\p{L}]+|[\p{N}]|[^\s\p{L}\p{N}]+""",
            regex_re.IGNORECASE,
        )
        self.sot_token_id = self.encoder["<|startoftext|>"]
        self.eot_token_id = self.encoder["<|endoftext|>"]
        self.context_length = 77

    def encode(self, text: str) -> list[int]:
        """把文本编码为 BPE token id 列表。"""

        bpe_tokens: list[int] = []
        normalized_text = _whitespace_clean(_basic_clean(text)).lower()
        for token in regex_re.findall(self.pattern, normalized_text):
            byte_encoded = "".join(
                self.byte_encoder[value] for value in token.encode("utf-8")
            )
            bpe_tokens.extend(
                self.encoder[bpe_token]
                for bpe_token in self._bpe(byte_encoded).split(" ")
            )
        return bpe_tokens

    def __call__(
        self,
        texts: str | list[str],
        *,
        context_length: int | None = None,
        truncate: bool = True,
    ) -> torch.LongTensor:
        """返回 CLIP 风格的 token tensor。"""

        normalized_texts = [texts] if isinstance(texts, str) else list(texts)
        normalized_context_length = context_length or self.context_length
        result = torch.zeros(
            len(normalized_texts), normalized_context_length, dtype=torch.long
        )
        for index, text in enumerate(normalized_texts):
            tokens = [self.sot_token_id, *self.encode(text), self.eot_token_id]
            if len(tokens) > normalized_context_length:
                if not truncate:
                    raise NodeError(
                        "文本提示长度超过 CLIP tokenizer 最大上下文长度",
                        details={
                            "context_length": normalized_context_length,
                            "text_length": len(tokens),
                        },
                    )
                tokens = tokens[:normalized_context_length]
                tokens[-1] = self.eot_token_id
            result[index, : len(tokens)] = torch.as_tensor(tokens, dtype=torch.long)
        return result

    def _bpe(self, token: str) -> str:
        """执行一次 BPE merge。"""

        cached_value = self.cache.get(token)
        if cached_value is not None:
            return cached_value
        word = (*tuple(token[:-1]), f"{token[-1]}</w>")
        pairs = _get_pairs(word)
        if not pairs:
            return f"{token}</w>"

        while True:
            bigram = min(pairs, key=lambda pair: self.bpe_ranks.get(pair, float("inf")))
            if bigram not in self.bpe_ranks:
                break
            first, second = bigram
            new_word: list[str] = []
            cursor = 0
            while cursor < len(word):
                try:
                    next_index = word.index(first, cursor)
                    new_word.extend(word[cursor:next_index])
                    cursor = next_index
                except ValueError:
                    new_word.extend(word[cursor:])
                    break

                if (
                    cursor < len(word) - 1
                    and word[cursor] == first
                    and word[cursor + 1] == second
                ):
                    new_word.append(first + second)
                    cursor += 2
                else:
                    new_word.append(word[cursor])
                    cursor += 1
            word = tuple(new_word)
            if len(word) == 1:
                break
            pairs = _get_pairs(word)
        merged_word = " ".join(word)
        self.cache[token] = merged_word
        return merged_word


@lru_cache(maxsize=1)
def _bytes_to_unicode() -> dict[int, str]:
    """构造 CLIP tokenizer 的 byte 到 unicode 映射。"""

    byte_values = list(range(ord("!"), ord("~") + 1))
    byte_values += list(range(ord("¡"), ord("¬") + 1))
    byte_values += list(range(ord("®"), ord("ÿ") + 1))
    unicode_values = byte_values[:]
    extra_index = 0
    for value in range(2**8):
        if value not in byte_values:
            byte_values.append(value)
            unicode_values.append(2**8 + extra_index)
            extra_index += 1
    unicode_chars = [chr(value) for value in unicode_values]
    return dict(zip(byte_values, unicode_chars))


def _get_pairs(word: tuple[str, ...]) -> set[tuple[str, str]]:
    """读取 token 序列中的相邻 pair。"""

    pairs: set[tuple[str, str]] = set()
    previous = word[0]
    for current in word[1:]:
        pairs.add((previous, current))
        previous = current
    return pairs


def _basic_clean(text: str) -> str:
    """执行最小文本清洗。"""

    normalized_text = text
    if ftfy is not None:
        normalized_text = ftfy.fix_text(normalized_text)
    normalized_text = html.unescape(html.unescape(normalized_text))
    return normalized_text.strip()


def _whitespace_clean(text: str) -> str:
    """压缩多余空白。"""

    return regex_re.sub(r"\s+", " ", text).strip()
