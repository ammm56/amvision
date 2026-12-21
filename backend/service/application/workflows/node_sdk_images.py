"""受管节点图像边界。默认只读原始内存，显式声明的读图能力绑定当前输入。"""

from contextlib import ExitStack
from math import isfinite

from amvar_node_sdk import ImageBatch, ImageBatchOutput, ImageOutput, ImageView
from backend.nodes.runtime_support import (
    register_image_matrix,
    require_execution_image_registry,
)


def _shape(width, height, pixel_format):
    """按 SDK 声明计算字节排列，禁止隐式转换和推断。"""
    if type(width) is not int or type(height) is not int or min(width, height) <= 0:
        raise ValueError("无效的图像尺寸")
    if pixel_format == "GRAY8":
        return (height, width)
    if pixel_format == "BGR24":
        return (height, width, 3)
    raise ValueError("只允许 GRAY8 或 BGR24")


def borrow(request, payload: dict, leases: ExitStack) -> ImageView:
    """在本次调用结束时释放主视图，不将句柄、路径或 registry 下发给作者。"""
    if (
        payload.get("transport_kind") != "memory"
        or payload.get("media_type") != "image/raw"
        or {"local_path", "object_key", "buffer_ref", "frame_ref"}.intersection(payload)
    ):
        raise ValueError("图像必须由本次执行注册")
    entry = require_execution_image_registry(request).get_entry(payload["image_handle"])
    fmt = (entry.pixel_format or "").upper()
    shape = _shape(entry.width, entry.height, fmt)
    expected = {
        "width": entry.width,
        "height": entry.height,
        "shape": list(shape),
        "pixel_format": entry.pixel_format,
        "dtype": "uint8",
        "layout": "HW" if len(shape) == 2 else "HWC",
    }
    if (
        entry.matrix is None
        or entry.media_type != "image/raw"
        or entry.shape != shape
        or entry.matrix.shape != shape
        or str(entry.matrix.dtype) != "uint8"
        or any(payload.get(k) != v for k, v in expected.items())
        or payload.get("content_sha256", entry.content_sha256) != entry.content_sha256
    ):
        raise ValueError("图像元数据与当前登记不一致")
    pixels = leases.enter_context(memoryview(entry.matrix).cast("B").toreadonly())
    return ImageView(entry.width, entry.height, fmt, pixels)


def _box(value):
    """仅传递有限坐标，不传递路径或注册标识。"""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4 or not all(
        type(i) in (int, float) and isfinite(i) for i in value
    ):
        raise ValueError("无效裁剪框")
    return tuple(value)


def borrow_port(request, value, port, leases):
    """复数端口与集合端口均按输入顺序逐张核对，同一调用结束时撤销。"""
    def one(item):
        if item is None:
            return None
        if port.payload_type_id == "image-ref.v1":
            return borrow(request, item, leases)
        images = item["items"]
        if item.get("count", len(images)) != len(images):
            raise ValueError("图片数量不符")
        return ImageBatch(
            tuple(borrow(request, image, leases) for image in images),
            tuple(_box(image.get("bbox_xyxy")) for image in images),
            tuple(image.get("crop_index") for image in images),
        )

    return tuple(map(one, value)) if port.multiple else one(value)


def prepare_images(result, image_ports):
    """暂存受管输出，返回普通端口和完全脱离作者缓冲区的矩阵。"""
    import numpy as np

    data = dict(result)
    matrices = {}
    for name in image_ports:
        value = data.get(name)
        if value is None:
            continue
        if type(value) is not ImageOutput or type(value.pixels) not in (
            bytes,
            bytearray,
            memoryview,
        ):
            raise ValueError("图像输出必须为 ImageOutput")
        shape = _shape(value.width, value.height, value.pixel_format)
        with memoryview(value.pixels) as pixels:
            if (
                not pixels.c_contiguous
                or pixels.format != "B"
                or pixels.ndim != 1
                or pixels.nbytes
                != value.width * value.height * (3 if len(shape) == 3 else 1)
            ):
                raise ValueError("图像输出字节数或排列不符")
            matrices[name] = np.frombuffer(pixels, dtype=np.uint8).reshape(shape).copy()
        del data[name]
    return data, matrices


def prepare_image_ports(result, ports):
    """先校验整组图像和元数据并复制，再统一登记，禁止部分失败留下输出。"""
    plain = dict(result)
    matrices = {}

    def one(value, port):
        if value is None:
            if not port.metadata.get("nullable", False):
                raise ValueError("端口不可为空")
            return None
        if port.payload_type_id == "image-ref.v1":
            return prepare_images({"image": value}, ("image",))[1]["image"]
        if type(value) is not ImageBatchOutput:
            raise ValueError("需要 ImageBatchOutput")
        if any(type(items) is not tuple for items in (value.items, value.boxes, value.indices)):
            raise ValueError("图片集合和元数据必须是元组")
        n = len(value.items)
        if any(len(items) not in (0, n) for items in (value.boxes, value.indices)):
            raise ValueError("图片元数据数量不符")
        if any(i is not None and type(i) is not int for i in value.indices):
            raise ValueError("图片索引无效")
        _, images = prepare_images(dict(enumerate(value.items)), range(n))
        if len(images) != n:
            raise ValueError("不能输出空图像")
        return [
            (images[i], _box(value.boxes[i]) if value.boxes else None,
             value.indices[i] if value.indices else None)
            for i in range(n)
        ]

    for name, port in ports.items():
        if plain.get(name) is None:
            continue
        value = plain.pop(name)
        if port.multiple:
            if type(value) not in (tuple, list):
                raise ValueError("复数端口需要数组")
            matrices[name] = tuple(one(item, port) for item in value)
        else:
            matrices[name] = one(value, port)
    return plain, matrices


def publish_images(request, matrices, *, save_location=None):

    """作者清理及校验全部成功后才将输出交付本次执行。"""
    def publish(value):
        if value is None:
            return None
        if isinstance(value, tuple):
            return list(map(publish, value))
        if isinstance(value, list):
            items = []
            for matrix, box, index in value:
                image = register_image_matrix(request, image_matrix=matrix)
                if box is not None:
                    image["bbox_xyxy"] = list(box)
                if index is not None:
                    image["crop_index"] = index
                items.append(image)
            return {"items": items, "count": len(items)}
        if save_location:
            import cv2

            from backend.nodes.runtime_support import build_storage_image_payload
            from backend.nodes.save_locations import (
                SAVE_LOCATION_OBJECT_STORE,
                resolve_optional_save_location,
                save_bytes,
            )

            location = resolve_optional_save_location(save_location, scope="file")
            if location is not None:
                ok, encoded = cv2.imencode(".png", value)
                if not ok:
                    raise ValueError("图像编码失败")
                saved = save_bytes(request, save_location=location,content=encoded.tobytes())
                if saved.kind == SAVE_LOCATION_OBJECT_STORE:
                    return build_storage_image_payload(
                        object_key=saved.object_key,width=value.shape[1],height=value.shape[0],media_type="image/png"
                    )
        return register_image_matrix(request, image_matrix=value)

    return {name: publish(value) for name, value in matrices.items()}


class BoundImages:
    """将读图操作绑定到宿主已解析的输入，不提供按路径、句柄或任意对象键读取的接口。"""

    def __init__(self, request, control, leases, capabilities):
        self.request = request
        self.control = control
        self.leases = leases
        self.capabilities = capabilities
        self.references = {}
        leases.callback(self.references.clear)

    def one(self, item):
        """创建当前调用独享的身份，禁止通过作者自制或上次调用的对象指定输入。"""
        from types import MappingProxyType

        from amvar_node_sdk import ImageInput
        from backend.nodes.runtime_support import (
            build_response_image_payload,
            require_image_payload,
        )

        payload = require_image_payload(item)
        public = {k:payload[k] for k in ("width","height","crop_index","region_id","roi_id")
                  if k in payload and type(payload[k]) in (int,str)}
        if "bbox_xyxy" in payload:
            public["bbox_xyxy"] = _box(payload["bbox_xyxy"])

        def read():
            """由宿主按既有图片访问策略解码，确保像素连续且只读。"""
            import cv2
            import numpy as np

            from backend.nodes.runtime_support import load_image_matrix_from_payload

            self.control.checkpoint()
            _, matrix = load_image_matrix_from_payload(
                self.request, image_payload=payload, cv2_module=cv2, np_module=np,
            )
            fmt = "BGR24" if matrix.ndim == 3 else "GRAY8"
            h,w = matrix.shape[:2]
            if matrix.shape != _shape(w,h,fmt) or matrix.dtype != np.uint8:
                raise ValueError("节点读图仅接受八位灰度或 BGR 图像")
            self.control.checkpoint()
            pixels = self.leases.enter_context(memoryview(np.ascontiguousarray(matrix)).cast("B").toreadonly())
            return ImageView(w,h,fmt,pixels)

        def preview(mode):
            """仅允许预览当前图片，保存目标从已校验的节点参数中读取。"""
            self.control.checkpoint()
            if mode != (self.request.parameters.get("response_transport_mode") or "inline-base64"):
                raise ValueError("预览方式不符")
            return build_response_image_payload(
                self.request,image_payload=payload,response_transport_mode=mode,
                save_location=self.request.parameters.get("save_location"),variant_name=self.request.node_id,
            )

        bound = ImageInput(MappingProxyType(public),read,preview if "image.preview" in self.capabilities else None)
        self.references[id(bound)] = (bound,payload)
        return bound

    def bind(self, value, port):
        """校验集合声明及其直接父图，禁止静默丢弃裁剪关系。"""
        from amvar_node_sdk import ImageSet

        if port.multiple:
            raise ValueError("按需读取使用集合端口")
        if port.payload_type_id == "image-ref.v1":
            return self.one(value)
        items = value["items"]
        if value.get("count",len(items)) != len(items):
            raise ValueError("图像集合计数不一致")
        parent = value.get("source_image")
        return ImageSet(tuple(self.one(item) for item in items), self.one(parent) if parent else None)

    def resolve_sources(self, result):
        """只回填真实输入的 source_image，作者无法指定或替换底层句柄。"""
        from amvar_node_sdk import ImageInput

        outputs = dict(result)
        for key, value in outputs.items():
            if not isinstance(value, dict) or not isinstance(value.get("source_image"),ImageInput):
                continue
            bound = value["source_image"]
            original, payload = self.references[id(bound)]
            if original is not bound:
                raise ValueError("图片来源已经失效")
            output = dict(value,source_image=payload)
            if payload.get("object_key"):
                output["source_object_key"] = payload["object_key"]
            outputs[key] = output
        return outputs
