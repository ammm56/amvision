"""受管矩阵节点的调用边界。只在显式声明相关能力时绑定。"""

import json
from copy import deepcopy
from pathlib import Path

from amvar_node_sdk.vision import Destination, Saved
from backend.nodes import runtime_support as images
from backend.nodes import save_locations
from backend.nodes.debug_image_panel import (
    build_debug_image_preview_output,
    is_debug_image_panel_enabled,
)
from backend.nodes.measurement_resources import require_prepared_measurement_resource
from backend.service.application.workflows.runtime.policies import (
    should_return_workflow_timing_metadata,
)


def _identity(value):
    """定位图像时只看传输字段，允许业务层增补裁剪序号等标注。"""
    kind = value.get("transport_kind")
    transport = {
        "storage": "object_key",
        "memory": "image_handle",
        "local-path": "local_path",
        "buffer": "buffer_ref",
        "frame": "frame_ref",
    }.get(kind)
    if not transport or not value.get(transport):
        return None
    return kind, json.dumps(value[transport], sort_keys=True)


def _snapshot_transient_frame(matrix):
    """为直返帧保留受控工作区或完整的不可变灰度像素，其他来源独立复制。"""
    import numpy as np

    from amvar_node_sdk.frames import _GrayFrameOwner

    owner = matrix.base
    if type(owner) is _GrayFrameOwner and owner.matches(matrix):
        return matrix
    if matrix.ndim == 2 and matrix.flags.c_contiguous and not matrix.flags.writeable:
        while type(owner) is np.ndarray:
            owner = owner.base
        # 只读视图可能指向可变内存，且小 ROI 不能保留整张大图。
        # 从精确等长的 bytes 重建数组头，隔离生产者后续对 shape、dtype 的修改。
        if type(owner) is bytes and len(owner) == matrix.nbytes:
            return np.frombuffer(owner, dtype=np.uint8).reshape(matrix.shape)
    return matrix.copy()


class VisionSession:
    """单次调用内的矩阵视图、来源核验和已配置的保存位置。"""

    def __init__(self, request, control, capabilities, inputs, parameters, ports):
        """只登记图像端口及图形契约的源图，不从普通 value 参数授予读图权限。"""
        self._request = request
        self._check = control.checkpoint
        self._capabilities = frozenset(capabilities)
        self._images = {}
        self._saved = set()
        self._inputs = {p.name for p in ports if p.payload_type_id == "image-ref.v1"}
        self.inputs = deepcopy(inputs)
        self.parameters = deepcopy(parameters)
        self.debug = "image.preview" in capabilities and is_debug_image_panel_enabled(
            request
        )
        self.timing = should_return_workflow_timing_metadata(request.execution_metadata)
        self._artifacts = set()
        for p in ports:
            item = inputs.get(p.name)
            if not isinstance(item, dict):
                continue
            # 只接受正式契约中的资源字段，普通参数中的同名键不代表访问权。
            if p.payload_type_id == "stereo-calibration.v1":
                rectification = item.get("rectification")
                maps = (
                    rectification.get("map_object_keys")
                    if isinstance(rectification, dict)
                    else None
                )
                if isinstance(maps, dict):
                    for name in (
                        "left_map_x",
                        "left_map_y",
                        "right_map_x",
                        "right_map_y",
                    ):
                        if isinstance(maps.get(name), str) and maps[name].endswith(
                            ".npy"
                        ):
                            self._artifacts.add(maps[name])
            if p.payload_type_id == "value.v1" and p.name == "model":
                model = item.get("value")
                if (
                    isinstance(model, dict)
                    and model.get("format_id") == "amvision.variation-model.v1"
                ):
                    key = model.get("object_key")
                    if isinstance(key, str) and key.endswith(".npz"):
                        self._artifacts.add(key)
            if p.name in self._inputs:
                self._register(item)
            if p.payload_type_id == "image-refs.v1":
                for ref in item["items"]:
                    self._register(ref)
            if p.payload_type_id == "frame-window.v1":
                for frame in item["items"]:
                    self._register(frame["image"])
            if p.payload_type_id in {"regions.v1", "prompt-regions.v1"}:
                for region in item["items"]:
                    if region.get("mask_image"):
                        self._register(region["mask_image"])
            # 标注结果可以只保留原图尺寸。摘要不是可读取的图像引用。
            source = item.get("source_image")
            if (
                p.payload_type_id not in {"value.v1", "response-body.v1"}
                and isinstance(source, dict)
                and _identity(source) is not None
            ):
                self._register(source)

    def _register(self, value):
        """登记宿主签发的引用并保留独立副本。"""
        ref = images.require_image_payload(value)
        key = _identity(ref)
        if key is None:
            raise ValueError("图像传输字段不完整")
        self._images[key] = deepcopy(ref)
        return value

    def _ref(self, item):
        """读取宿主核对过的原始引用，忽略调用方对路径等字段的覆盖。"""
        self._check()
        ref = self._images.get(_identity(item))
        if ref is None:
            raise ValueError("图像未绑定到当前节点")
        return ref

    def _require(self, capability):
        """每次调用核验生命周期和所需权限。"""
        self._check()
        if capability not in self._capabilities:
            raise ValueError("缺少视觉节点能力")

    def read(self, *, input_name="image", **kwargs):
        """读取当前输入端口。"""
        if input_name not in self._inputs:
            raise ValueError("无此图像端口")
        return self.decode(
            image_payload=self._request.input_values[input_name], **kwargs
        )

    def decode(
        self,
        *,
        image_payload,
        imdecode_flags=None,
        copy_raw=False,
        error_message="无法读取输入图片",
    ):
        """借用只读矩阵。可写操作需显式请求副本。"""
        import cv2
        import numpy as np

        ref = self._ref(image_payload)
        payload, matrix = images.load_image_matrix_from_payload(
            self._request,
            image_payload=deepcopy(ref),
            cv2_module=cv2,
            np_module=np,
            imdecode_flags=imdecode_flags,
            copy_raw=copy_raw,
            error_message=error_message,
        )
        if not copy_raw:
            matrix = matrix.view()
            matrix.flags.writeable = False
        return payload, matrix

    def content(self, *, image_payload=None):
        """读取原始编码图像。"""
        self._check()
        if image_payload is not None:
            payload, data = images.load_image_content_from_payload(
                self._request, image_payload=deepcopy(self._ref(image_payload))
            )
            return deepcopy(payload), bytes(data)
        if "image" not in self._inputs:
            raise ValueError("无原图端口")
        payload, data = images.load_image_content(self._request)
        return deepcopy(payload), bytes(data)

    def publish(self, *, image_matrix, typed=False):
        """将矩阵发布到本次运行的图像注册表。"""
        self._check()
        put = (
            images.register_typed_image_matrix
            if typed
            else images.register_image_matrix
        )
        return self._register(put(self._request, image_matrix=image_matrix.copy()))

    def is_transient_output(self):
        """由执行图判断是否可以复用只读帧，节点参数无权指定。"""
        self._require("image.frame")
        return images.require_execution_image_registry(self._request).is_transient_output(
            self._request.node_id
        )

    def publish_frame(self, image_matrix, *, typed=False):
        """仅显式声明的帧源可以提交原图直返，其他矩阵仍需复制。"""
        import numpy as np

        self._require("image.frame")
        if type(image_matrix) is not np.ndarray or image_matrix.dtype != np.uint8:
            raise ValueError("帧必须是 uint8 矩阵")
        if typed:
            return self.publish(image_matrix=image_matrix, typed=True)
        image_matrix = (
            _snapshot_transient_frame(image_matrix)
            if self.is_transient_output()
            else image_matrix.copy()
        )
        return self._register(
            images.register_image_matrix(
                self._request, image_matrix=image_matrix, final_output=True
            )
        )

    def publish_encoded(self, *, content, media_type, width, height):
        """登记已编码的图片。"""
        self._check()
        return self._register(
            images.register_image_bytes(
                self._request,
                content=bytes(content),
                media_type=media_type,
                width=width,
                height=height,
            )
        )

    def panel(
        self,
        *,
        image_payload,
        title,
        overlays=None,
        interaction=None,
        artifact_name="debug-preview",
    ):
        """仅在编辑态提供调试面板。"""
        self._require("image.preview")
        if not self.debug:
            return {}
        return build_debug_image_preview_output(
            self._request,
            image_payload=self._ref(image_payload),
            title=title,
            overlays=overlays,
            interaction=interaction,
            artifact_name=artifact_name,
        )

    def preview(self, *, image_payload, response_transport_mode, variant_name):
        """预览一个已登记的图像。"""
        self._require("image.preview")
        return images.build_preview_response_image_payload(
            self._request,
            image_payload=self._ref(image_payload),
            response_transport_mode=response_transport_mode,
            variant_name=variant_name,
        )

    def mask(self, *, region_item, image_width, image_height):
        """按实际区域的掩码引用生成二值矩阵。"""
        from backend.nodes.core_nodes.support.region import build_region_binary_mask

        self._check()
        if region_item.get("mask_image"):
            region_item = dict(
                region_item, mask_image=self._ref(region_item["mask_image"])
            )
        return build_region_binary_mask(
            self._request,
            region_item=region_item,
            image_width=image_width,
            image_height=image_height,
        )

    def measurement(self, parameter, kind):
        """按项目、类型和版本解析执行准备阶段已经核对的资源。"""
        self._require("measurement.read")
        data = require_prepared_measurement_resource(self._request, parameter, kind)
        return {k: deepcopy(data[k]) for k in ("content", "image") if k in data}

    def to_value(self, source, payload):
        """调用结构化视觉结果到 JSON 的单向转换。"""
        from backend.nodes.payload_adapters import PAYLOAD_ADAPTER_REGISTRY

        self._check()
        return PAYLOAD_ADAPTER_REGISTRY.convert(
            source, "value.v1", payload, request=self._request
        )

    def artifact(self, key: str) -> Path:
        """仅开放输入引用中的校正矩阵和差异模型。"""
        self._require("measurement.read")
        if key not in self._artifacts:
            raise ValueError("未绑定的测量资源")
        return images.require_dataset_storage(self._request).resolve(key)

    def _location(self, scope):
        """位置只从宿主收到的原始参数或显式声明的请求端口解析。"""
        raw = self._request.parameters.get("save_location")
        values = self._request.input_values
        if "image.save.request" in self._capabilities:
            override = (values.get("request") or {}).get("value")
            if isinstance(override, dict):
                raw = override.get("save_location", raw)
        elif values.get("save_location") is not None:
            return save_locations.resolve_required_save_location_from_request(
                self._request, scope=scope
            )
        return save_locations.resolve_optional_save_location(raw, scope=scope)

    def destination(self, *, scope, required=False):
        """目标由宿主参数决定，作者不能另行选取路径。"""
        self._require("image.save")
        location = self._location(scope)
        if not location:
            if required:
                raise ValueError("缺少保存位置")
            return None
        return Destination(location.kind, scope)

    def save(self, *, save_location, content, file_name=None, overwrite=True):
        """按已配置位置写入，返回公开回执。"""
        self._require("image.save")
        if save_location.scope not in {"file", "directory"} or bool(file_name) != (
            save_location.scope == "directory"
        ):
            raise ValueError("保存路径类型不匹配")
        target = self._location(save_location.scope)
        if (
            target is None
            or target.kind != save_location.kind
            or type(overwrite) is not bool
        ):
            raise ValueError("保存位置或覆盖参数无效")
        saved = save_locations.save_bytes(
            self._request,
            save_location=target,
            content=bytes(content),
            file_name=file_name,
            overwrite=overwrite,
        )
        if saved.object_key:
            self._saved.add(saved.object_key)
        return Saved(saved.kind, saved.object_key, saved.to_payload())

    def stored_image(self, *, object_key, **metadata):
        """只允许输出本次写入的图片。"""
        self._require("image.save")
        if object_key not in self._saved:
            raise ValueError("未保存的图片")
        return self._register(
            images.build_storage_image_payload(object_key=object_key, **metadata)
        )

    def verify(self, outputs, ports):
        """拒绝未绑定或被篡改的图像输出。"""
        for name, port in ports.items():
            item = outputs.get(name)
            if item is None:
                continue
            refs = [item] if port.payload_type_id == "image-ref.v1" else item["items"]
            for ref in refs:
                original = self._ref(ref)
                for key in (
                    "local_path",
                    "object_key",
                    "image_handle",
                    "buffer_ref",
                    "frame_ref",
                    "transport_kind",
                ):
                    if original.get(key) != ref.get(key):
                        raise ValueError("图像输出引用不匹配")
