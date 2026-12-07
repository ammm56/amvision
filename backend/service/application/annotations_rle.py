"""COCO RLE 的有界格式转换，不展开整张图像。"""

from backend.service.application.errors import InvalidRequestError


def uncompress_rle(rle):
    """解码 COCO 差分 varint，保留孔洞和列主序。"""
    text, counts, position = rle["counts"], [], 0
    while position < len(text):
        value, shift, more = 0, 0, True
        while more:
            if position >= len(text) or shift > 60:
                raise InvalidRequestError("RLE 编码无效")
            char = ord(text[position]) - 48
            position += 1
            if not 0 <= char <= 63:
                raise InvalidRequestError("RLE 字符无效")
            value |= (char & 31) << shift
            shift += 5
            more = bool(char & 32)
            if not more and char & 16:
                value |= -1 << shift
        if len(counts) > 2:
            value += counts[-2]
        if value < 0:
            raise InvalidRequestError("RLE 计数不能为负")
        counts.append(value)
    if sum(counts) != rle["size"][0] * rle["size"][1]:
        raise InvalidRequestError("RLE 尺寸不匹配")
    return {"size": rle["size"], "counts": counts}
