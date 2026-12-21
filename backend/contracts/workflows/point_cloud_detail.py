"""已保存点云的可重建显示索引；不是新的点云资产或测量结果。"""

from typing import Literal
from typing import Annotated
from pydantic import Field, model_validator

from amvar_node_sdk.cloud.contracts.geometry3d import SupportBounds
from amvar_node_sdk.cloud.contracts.metrology import Contract, ResourceReference
from amvar_node_sdk.cloud.contracts.point_cloud import (
    CloudField,
    CloudSpatial,
    JsonCount,
    PositiveCount,
    Sha256,
    FIELD_WIDTHS,
)
from amvar_node_sdk.cloud.contracts.cloud_voxel import CloudVoxelGrid
from amvar_node_sdk.cloud.contracts.cloud_normal_info import CloudNormalInfo
from amvar_node_sdk.cloud.contracts.point_cloud_runtime import ResampleCloudMethod


class DetailVoxel(Contract):
    """每行仅附体素键和成员数，完整 CSR 仍由原资产持有。"""

    keys_offset: JsonCount
    members_offset: JsonCount
    aggregation: ResampleCloudMethod
    grid: CloudVoxelGrid


def detail_index_dtype(count: int) -> Literal["uint32", "uint64"]:
    """按最大合法行号选择无损整数宽度，不由坐标精度推断。"""
    return "uint32" if count <= 2**32 else "uint64"


class DetailField(CloudField):
    """原始字段在紧密行记录中的偏移，数据精度不变。"""

    offset: JsonCount


class DetailBlock(Contract):
    """一块有限数量的实测或生成顶点，摘要绑定实际字节。"""

    block_id: JsonCount
    count: PositiveCount
    bounds: SupportBounds
    byte_length: PositiveCount
    sha256: Sha256


class CloudDetailIndex(Contract):
    """全资产范围与叶块范围分开；不包含运行引用或本地路径。"""

    format_id: Literal["amvision.point-cloud-detail.v1"] = (
        "amvision.point-cloud-detail.v1"
    )
    source: ResourceReference
    generation: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$", strict=True)]
    spatial: CloudSpatial
    vertex_kind: Literal["source", "generated"]
    point_count: PositiveCount
    source_point_count: PositiveCount
    valid_count: PositiveCount
    excluded_count: JsonCount
    bounds: SupportBounds
    fields: tuple[DetailField, ...]
    row_bytes: PositiveCount
    logical_dtype: Literal["uint32", "uint64"]
    identity_dtype: Literal["uint32", "uint64"]
    logical_offset: JsonCount
    identity_offset: JsonCount
    leaf_limit: PositiveCount
    blocks: tuple[DetailBlock, ...]
    voxel: DetailVoxel | None = None
    normal_info: CloudNormalInfo | None = None
    profile_records: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_layout(self):
        """拒绝字段重叠、大小伪报、缺块和来源计数不一致。"""
        if (
            self.source.kind != "point-cloud"
            or self.valid_count + self.excluded_count != self.point_count
        ):
            raise ValueError("点云细节来源或计数无效")
        offset = 0
        names = set()
        for field in self.fields:
            if field.offset != offset or field.name in names:
                raise ValueError("点云细节字段布局无效")
            names.add(field.name)
            offset += FIELD_WIDTHS[field.dtype] * field.components
        identity_count = (
            self.source_point_count
            if self.vertex_kind == "source"
            else self.point_count
        )
        if self.logical_dtype != detail_index_dtype(
            self.point_count
        ) or self.identity_dtype != detail_index_dtype(identity_count):
            raise ValueError("点云细节行号宽度与来源计数不一致")
        logical_width = FIELD_WIDTHS[self.logical_dtype]
        identity_width = FIELD_WIDTHS[self.identity_dtype]
        if self.normal_info is not None:
            self.normal_info.check_fields(
                self.fields, self.spatial, generated=self.vertex_kind == "generated"
            )
        if self.profile_records:
            fields = {f.name: f for f in self.fields}
            if self.vertex_kind != "source" or any(
                name not in fields
                or fields[name].dtype != "uint64"
                or fields[name].components != 1
                for name in ("acquisition_line_id", "profile_sample_index")
            ):
                raise ValueError("轮廓细节缺少原始采集身份字段")
        if self.voxel is not None:
            if (
                self.vertex_kind != "generated"
                or self.voxel.keys_offset != offset
                or self.voxel.members_offset != offset + 24
                or self.voxel.aggregation.parameters.settings.kind != "voxel-centroid"
            ):
                raise ValueError("体素细节来源或布局无效")
            offset += 32
        if "positions" not in names or (
            self.logical_offset,
            self.identity_offset,
            self.row_bytes,
        ) != (offset, offset + logical_width, offset + logical_width + identity_width):
            raise ValueError("点云细节行布局无效")
        if (
            not self.blocks
            or sum(block.count for block in self.blocks) != self.valid_count
        ):
            raise ValueError("点云细节块不完整")
        for index, block in enumerate(self.blocks):
            if (
                block.block_id != index
                or block.count > self.leaf_limit
                or block.byte_length != block.count * self.row_bytes
            ):
                raise ValueError("点云细节块长度无效")
            if any(
                a < low or b > high
                for a, b, low, high in zip(
                    block.bounds.min, block.bounds.max, self.bounds.min, self.bounds.max
                )
            ):
                raise ValueError("点云细节块越界")
        return self
