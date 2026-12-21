"""点云 I/O 显式预算；未提供策略不启用，测试值不成为生产默认。"""

from dataclasses import dataclass
from typing import Annotated

from pydantic import Field, model_validator

from amvar_node_sdk.cloud.contracts.metrology import Contract


BytesLimit = Annotated[int, Field(strict=True, gt=0, le=2**53 - 1)]


@dataclass(frozen=True, kw_only=True)
class CloudAssetPolicy:
    """管理面显式大小与工作块预算；没有生产缺省值。"""

    max_asset_bytes: int
    max_archive_bytes: int
    chunk_bytes: int

    def __post_init__(self):
        """拒绝布尔、无限容量和大于预算的读取块。"""
        values = (self.max_asset_bytes, self.max_archive_bytes, self.chunk_bytes)
        if any(type(v) is not int or v <= 0 for v in values) or self.chunk_bytes > min(
            values[:2]
        ):
            raise ValueError("点云资产策略必须是显式正整数且读取块不能超过容量")


class PointCloudIoPolicy(Contract):
    """解码、临时工作区和分块上限；不冒充整个进程 RSS 硬限制。"""

    max_header_bytes: BytesLimit
    max_decoded_bytes: BytesLimit
    max_working_bytes: BytesLimit
    chunk_rows: BytesLimit
    chunk_bytes: BytesLimit
    max_live_array_bytes: BytesLimit

    @model_validator(mode="after")
    def check_capacity(self):
        """单次允许的解码数组必须能被运行内活跃数组预算容纳。"""
        if self.max_decoded_bytes > self.max_live_array_bytes:
            raise ValueError("max_decoded_bytes 不得超过 max_live_array_bytes")
        if self.chunk_bytes > self.max_working_bytes:
            raise ValueError("chunk_bytes 不得超过 max_working_bytes")
        return self
