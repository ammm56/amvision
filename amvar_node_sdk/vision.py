"""视觉节点的可选能力。引用只能来自本次输入或本次发布，保存目的地来自节点配置。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class Destination:
    """当前节点已配置的文件或目录。"""

    kind: str
    scope: str


@dataclass(frozen=True, slots=True)
class Saved:
    """本次写入回执。"""

    kind: str
    object_key: str | None
    metadata: dict

    def to_payload(self) -> dict:
        """返回可序列化的回执副本。"""
        return dict(self.metadata)


class Vision(Protocol):
    """矩阵操作保留原始通道及精度。JSON 参数和输入均为与宿主隔离的工作副本。"""

    inputs: dict
    parameters: dict
    debug: bool
    timing: bool

    def read(
        self,
        *,
        input_name: str = "image",
        imdecode_flags: int | None = None,
        copy_raw: bool = False,
    ) -> tuple[dict, Any]: ...
    def decode(
        self,
        *,
        image_payload: dict,
        imdecode_flags: int | None = None,
        copy_raw: bool = False,
        error_message: str = "",
    ) -> tuple[dict, Any]: ...
    def content(self, *, image_payload: dict | None = None) -> tuple[dict, bytes]: ...
    def publish(self, *, image_matrix: Any, typed: bool = False) -> dict: ...
    def is_transient_output(self) -> bool: ...
    def publish_frame(self, image_matrix: Any, *, typed: bool = False) -> dict: ...
    def publish_encoded(
        self, *, content: bytes, media_type: str, width: int, height: int
    ) -> dict: ...
    def preview(
        self, *, image_payload: dict, response_transport_mode: str, variant_name: str
    ) -> dict: ...
    def panel(self, *, image_payload: dict, title: str, **options: Any) -> dict: ...
    def mask(
        self, *, region_item: dict, image_width: int, image_height: int
    ) -> Any: ...
    def measurement(self, parameter: str, kind: str) -> dict: ...
    def to_value(self, source: str, payload: dict) -> object: ...
    def artifact(self, key: str) -> Path: ...
    def destination(
        self, *, scope: str, required: bool = False
    ) -> Destination | None: ...
    def save(
        self,
        *,
        save_location: Destination,
        content: bytes,
        file_name: str | None = None,
        overwrite: bool = True,
    ) -> Saved: ...
    def stored_image(self, *, object_key: str, **metadata: Any) -> dict: ...
