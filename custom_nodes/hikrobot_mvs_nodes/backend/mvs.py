"""Windows x64 MVS 适配。仅执行设备操作时加载本机官方 Python 绑定。"""

import ctypes
import os
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

import numpy as np

from amvar_node_sdk.devices import (
    DeviceFault,
    DeviceInputError,
)
from amvar_node_sdk.frames import TransientGrayBuffer

from ..spec import PIXEL_ALIASES, PIXELS
from .callbacks import DisconnectCallbacks, DisconnectListener
from .features import KINDS, Feature, source_bytes
from .guard import cleanup

_IMPORT_LOCK = RLock()
_FUNCTIONS = [
    "Initialize",
    "Finalize",
    "GetSDKVersion",
    "EnumDevices",
    "CreateHandle",
    "OpenDevice",
    "CloseDevice",
    "DestroyHandle",
    "GetIntValueEx",
    "SetIntValueEx",
    "GetFloatValue",
    "SetFloatValue",
    "GetBoolValue",
    "SetBoolValue",
    "GetEnumValueEx",
    "GetEnumEntrySymbolic",
    "SetEnumValueByString",
    "StartGrabbing",
    "ClearImageBuffer",
    "SetCommandValue",
    "GetImageBuffer",
    "FreeImageBuffer",
    "ConvertPixelTypeEx",
    "StopGrabbing",
]


def load_binding(load_driver):
    """从受信任的 MVS 安装位置加载绑定，核对 DLL 身份与实际使用的全部符号。"""
    if os.name != "nt" or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise DeviceFault("海康 MVS 节点需要 Windows x64")
    with _IMPORT_LOCK:
        try:
            dll = (
                Path(os.environ["CommonProgramFiles(x86)"])
                / "MVS"
                / "Runtime"
                / "Win64_x64"
                / "MvCameraControl.dll"
            )
            if not dll.is_absolute() or not dll.is_file() or load_driver is None:
                raise ValueError("MVS 安装路径或授权无效")
            with os.add_dll_directory(str(dll.parent)):
                library = ctypes.WinDLL(str(dll))
                mv = load_driver()
                if mv.MvCamCtrldll._handle != library._handle:
                    raise ValueError("MVS DLL 路径冲突")
                for key in ["MV_CC_" + name for name in _FUNCTIONS] + [
                    "MV_XML_GetNodeAccessMode",
                    "MV_XML_GetNodeInterfaceType",
                ]:
                    getattr(library, key)
                    getattr(mv.MvCamera, key)
                return mv
        except (
            KeyError,
            ImportError,
            AttributeError,
            OSError,
            TypeError,
            ValueError,
        ) as exc:
            raise DeviceFault(
                "无法加载 MVS x64 运行库及配套 MvImport，请检查本机安装与环境变量"
            ) from exc


def check(code: int, operation: str) -> None:
    """保留 SDK 的操作名与无符号错误码。"""
    if code:
        raise DeviceFault(
            f"MVS {operation} 失败",
            details={"operation": operation, "sdk_code": f"0x{code & 0xFFFFFFFF:08X}"},
        )


def decode(buffer) -> str:
    """读取设备 ASCII 标识，保留序列号的前导零。"""
    return bytes(buffer).split(b"\0", 1)[0].decode("ascii", errors="strict")


@dataclass(frozen=True)
class Candidate:
    """公开的身份信息和只留在进程内的设备描述副本。"""

    identity: dict
    native: object


class MvsSdk:
    """以厂商模块为单位共享初始化和枚举锁，避免注册表重载打断已打开设备。"""

    def __init__(self, mv):
        """mv 为已核验的本机绑定或测试替身。"""
        self.mv = mv
        self.lock = vars(self.mv).setdefault("_amvar_mvs_lock", RLock())

    def diagnose(self) -> dict:
        """仅获取库版本，不枚举、不打开设备。"""
        v = self.mv.MvCamera.MV_CC_GetSDKVersion()
        return {
            "sdk_version": ".".join(
                str((v >> shift) & 255) for shift in (24, 16, 8, 0)
            ),
            "architecture": "x64",
        }

    @contextmanager
    def runtime(self):
        """首个使用者初始化，最后一个使用者释放。"""
        with self.lock:
            users = getattr(self.mv, "_amvar_mvs_users", 0)
            if not users:
                check(self.mv.MvCamera.MV_CC_Initialize(), "Initialize")
            self.mv._amvar_mvs_users = users + 1
        with cleanup(self._release, "Finalize"):
            yield self

    def _release(self):
        """释放一次 SDK 使用权。"""
        with self.lock:
            self.mv._amvar_mvs_users -= 1
            if not self.mv._amvar_mvs_users:
                check(self.mv.MvCamera.MV_CC_Finalize(), "Finalize")

    def devices(self, transport: str) -> list[Candidate]:
        """仅枚举指定接口，下一次枚举前复制设备描述。"""
        mv = self.mv
        types = {"gige": mv.MV_GIGE_DEVICE, "usb3": mv.MV_USB_DEVICE}
        mask = types["gige"] | types["usb3"] if transport == "all" else types[transport]
        result = []
        with self.lock:
            devices = mv.MV_CC_DEVICE_INFO_LIST()
            check(mv.MvCamera.MV_CC_EnumDevices(mask, devices), "EnumDevices")
            for index in range(devices.nDeviceNum):
                info = mv.MV_CC_DEVICE_INFO.from_buffer_copy(
                    devices.pDeviceInfo[index].contents
                )
                if info.nTLayerType == types["gige"]:
                    kind, item = "gige", info.SpecialInfo.stGigEInfo
                elif info.nTLayerType == types["usb3"]:
                    kind, item = "usb3", info.SpecialInfo.stUsb3VInfo
                else:
                    continue
                result.append(
                    Candidate(
                        {
                            "serial_number": decode(item.chSerialNumber),
                            "model": decode(item.chModelName),
                            "transport": kind,
                        },
                        info,
                    )
                )
        return result

    @contextmanager
    def open(self, candidate: Candidate):
        """独占打开目标。部分打开失败也销毁已创建的句柄。"""
        camera = self.mv.MvCamera()
        device = MvsDevice(self.mv, camera)
        check(camera.MV_CC_CreateHandle(candidate.native), "CreateHandle")
        with (
            cleanup(device.detach_disconnect, "DisconnectCallback"),
            cleanup(
                lambda: check(camera.MV_CC_DestroyHandle(), "DestroyHandle"),
                "DestroyHandle",
            ),
        ):
            check(camera.MV_CC_OpenDevice(self.mv.MV_ACCESS_Exclusive, 0), "OpenDevice")
            with cleanup(
                lambda: check(camera.MV_CC_CloseDevice(), "CloseDevice"), "CloseDevice"
            ):
                yield device


class MvsDevice:
    """对已独占的句柄提供特性访问、启停流和有界借帧。"""

    def __init__(self, mv, camera):
        """mv 提供结构体与常量，camera 为当前相机句柄。"""
        self.mv = mv
        self.cleanup_failed = False
        self.camera = camera
        # 正式预览最多持有上一拍一份原图。仅实际重叠时才分配第二份存储，
        # 两份都在读则直接使用本拍独立副本，不等待、不缓存调用或帧。
        self._gray_buffers = (
            TransientGrayBuffer(max_bytes=32 * 1024 * 1024),
            TransientGrayBuffer(max_bytes=32 * 1024 * 1024),
        )
        self._listener: DisconnectListener | None = None
        self._token: int | None = None

    def _optional_method(self, name: str):
        """核对可选 Python 方法与使用的 DLL 符号，支持模拟绑定。"""
        library = getattr(self.mv, "MvCamCtrldll", None)
        if library is not None and not hasattr(library, name):
            return None
        method = getattr(self.camera, name, None)
        return method if callable(method) else None

    def register_disconnect(self, notify: Callable[[int], None]) -> bool:
        """独占打开后注册一次断线通知。仅明确不支持时降级到周期检查。"""
        if self._token is not None:
            raise DeviceFault("同一 MVS 句柄不能重复注册断线回调")
        register = self._optional_method("MV_CC_RegisterExceptionCallBack")
        if register is None:
            return False
        with _IMPORT_LOCK:
            callbacks = getattr(self.mv, "_amvar_disconnect_callbacks", None)
            if callbacks is None:
                callbacks = self.mv._amvar_disconnect_callbacks = DisconnectCallbacks(
                    self.mv
                )
        listener = DisconnectListener(notify)
        token = callbacks.attach(listener)
        try:
            code = register(callbacks.native, ctypes.c_void_p(token))
            if (code & 0xFFFFFFFF) == getattr(self.mv, "MV_E_SUPPORT", 0x80000001):
                return False
            check(code, "RegisterExceptionCallBack")
            self._listener = listener
            self._token = token
            return True
        finally:
            if self._token is None:
                callbacks.detach(token)

    def detach_disconnect(self) -> None:
        """销毁句柄后撤销本次令牌，销毁异常时同样保留模块级原生入口。"""
        if self._token is not None:
            self.mv._amvar_disconnect_callbacks.detach(self._token)
            self._token = None
            self._listener = None

    def require_connected(self) -> None:
        """常连接只在设备线程检查句柄，禁止把未知状态当作在线。"""
        probe = self._optional_method("MV_CC_IsDeviceConnected")
        if probe is None:
            raise DeviceFault("当前 MVS 绑定不支持常连接状态检查")
        online = False if self._listener and self._listener.disconnected else probe()
        if online is False or (self._listener and self._listener.disconnected):
            raise DeviceFault(
                "海康相机已断开，当前会话不能继续",
                details={"operation": "IsDeviceConnected", "disconnected": True},
            )
        if online is not True:
            raise DeviceFault("MVS 连接状态检查未返回布尔值")

    def numeric_kind(self, name: str) -> str:
        """同名数值在不同固件上可能是 IInteger 或 IFloat，按设备 XML 访问。"""
        mv = self.mv
        if not hasattr(self.camera, "MV_XML_GetNodeInterfaceType"):
            raise DeviceFault("当前 MVS 绑定不能查询数值接口类型")
        kind = mv.MV_XML_InterfaceType()
        check(
            self.camera.MV_XML_GetNodeInterfaceType(name, kind),
            "GetNodeInterfaceType " + name,
        )
        if kind.value == mv.IFT_IInteger:
            return "int"
        if kind.value == mv.IFT_IFloat:
            return "float"
        raise DeviceInputError(f"MVS {name} 不是可用数值特性")

    def read(self, name: str) -> Feature:
        """按白名单类型查询指定字段的可用性、读写权限和当前范围。"""
        kind = KINDS[name]
        mv, c = self.mv, self.camera
        mode = mv.MV_XML_AccessMode()
        code = c.MV_XML_GetNodeAccessMode(name, mode)
        if code in (
            mv.MV_E_SUPPORT,
            getattr(mv, "MV_E_GC_NODE_NOT_FOUND", 0x80000109),
        ) or (not code and mode.value == mv.AM_NI):
            return Feature(access="unsupported")
        check(code, "GetNodeAccessMode " + name)
        access = {mv.AM_RW: "rw", mv.AM_RO: "ro", mv.AM_WO: "wo"}.get(
            mode.value, "unavailable"
        )
        if access not in ("rw", "ro"):
            return Feature(access=access)
        if kind == "numeric":
            kind = self.numeric_kind(name)
        if kind == "int":
            data = mv.MVCC_INTVALUE_EX()
            check(c.MV_CC_GetIntValueEx(name, data), "GetIntValueEx " + name)
            return Feature(data.nCurValue, access, data.nMin, data.nMax, data.nInc)
        if kind == "float":
            data = mv.MVCC_FLOATVALUE()
            check(c.MV_CC_GetFloatValue(name, data), "GetFloatValue " + name)
            return Feature(data.fCurValue, access, data.fMin, data.fMax)
        if kind == "bool":
            data = ctypes.c_bool()
            check(c.MV_CC_GetBoolValue(name, data), "GetBoolValue " + name)
            return Feature(data.value, access)
        data = mv.MVCC_ENUMVALUE_EX()
        check(c.MV_CC_GetEnumValueEx(name, data), "GetEnumValueEx " + name)
        entries = {}
        for number in [data.nCurValue, *data.nSupportValue[: data.nSupportedNum]]:
            if number not in entries:
                entry = mv.MVCC_ENUMENTRY()
                entry.nValue = number
                check(
                    c.MV_CC_GetEnumEntrySymbolic(name, entry),
                    "GetEnumEntrySymbolic " + name,
                )
                entries[number] = decode(entry.chSymbolic)
        return Feature(
            entries[data.nCurValue],
            access,
            options=tuple(entries[n] for n in data.nSupportValue[: data.nSupportedNum]),
        )

    def write(self, name: str, value: object) -> None:
        """使用白名单字段对应的 setter 写入，枚举仅使用符号名。"""
        kind = KINDS[name]
        if kind == "numeric":
            kind = self.numeric_kind(name)
            if kind == "int":
                if int(value) != value:
                    raise DeviceInputError(f"MVS {name} 仅支持整数")
                value = int(value)
        setter = {
            "int": "SetIntValueEx",
            "float": "SetFloatValue",
            "bool": "SetBoolValue",
            "enum": "SetEnumValueByString",
        }[kind]
        check(getattr(self.camera, "MV_CC_" + setter)(name, value), setter + " " + name)

    def _return_resource(self, release, operation: str):
        """即使清理错误作为次要故障附加，也必须阻止复用此句柄。"""
        try:
            check(release(), operation)
        except BaseException:
            self.cleanup_failed = True
            raise

    def require_empty_queue(self) -> None:
        """有缓存计数能力时，布防前确认清空成功。残留帧不得交给后续工件。"""
        get_count = self._optional_method("MV_CC_GetValidImageNum")
        if get_count is None:
            return
        count = ctypes.c_uint(0xFFFFFFFF)
        code = get_count(count)
        if (code & 0xFFFFFFFF) == getattr(self.mv, "MV_E_SUPPORT", 0x80000001):
            return
        check(code, "GetValidImageNum")
        if count.value:
            raise DeviceFault(
                "MVS 缓存仍有未确认帧，已禁止布防或触发",
                details={
                    "operation": "GetValidImageNum",
                    "buffered_frames": count.value,
                },
            )

    @contextmanager
    def stream(self, *, external=False, before_arm=None):
        """外部边沿可能在启动时立即到来，须在布防前清历史缓存并检查撤销信号。"""
        if external:
            check(self.camera.MV_CC_ClearImageBuffer(), "ClearImageBuffer")
            if before_arm is not None:
                self.require_empty_queue()
                self.require_connected()
        if before_arm is not None:
            before_arm()
        check(self.camera.MV_CC_StartGrabbing(), "StartGrabbing")
        with cleanup(
            lambda: self._return_resource(
                self.camera.MV_CC_StopGrabbing, "StopGrabbing"
            ),
            "StopGrabbing",
        ):
            if not external:
                check(self.camera.MV_CC_ClearImageBuffer(), "ClearImageBuffer")
            yield

    def trigger(self) -> None:
        """只发送一次软件触发，任何非成功返回均不重试。"""
        check(self.camera.MV_CC_SetCommandValue("TriggerSoftware"), "TriggerSoftware")

    def receive(self, timeout_ms: int, expected: dict, *, transient_gray=False):
        """按时限借帧并归还一次。transient_gray 仅用于已获准直返的灰度图。"""
        frame = self.mv.MV_FRAME_OUT()
        code = self.camera.MV_CC_GetImageBuffer(frame, timeout_ms)
        if code == self.mv.MV_E_NODATA:
            return None
        check(code, "GetImageBuffer")
        with cleanup(
            lambda: self._return_resource(
                lambda: self.camera.MV_CC_FreeImageBuffer(frame), "FreeImageBuffer"
            ),
            "FreeImageBuffer",
        ):
            return self._copy(frame, expected, transient_gray=transient_gray)

    def _copy(self, frame, expected: dict, *, transient_gray=False):
        """校验原始帧与配置的一致性，复制为独立的 uint8 灰度、BGR 或 BGRA 矩阵。"""
        mv = self.mv
        info = frame.stFrameInfo
        width, height = (
            info.nExtendWidth or info.nWidth,
            info.nExtendHeight or info.nHeight,
        )
        length = info.nFrameLenEx or info.nFrameLen
        formats = {
            getattr(mv, "PixelType_Gvsp_" + name.replace("Packed", "_Packed")): name
            for name in PIXELS
            if hasattr(mv, "PixelType_Gvsp_" + name.replace("Packed", "_Packed"))
        }
        pixel = formats.get(info.enPixelType)
        if (
            not frame.pBufAddr
            or info.nLostPacket
            or info.nSubImageNum > 1
            or (width, height, pixel)
            != (
                expected["Width"],
                expected["Height"],
                PIXEL_ALIASES.get(expected["PixelFormat"], expected["PixelFormat"]),
            )
            or length != source_bytes(width, height, pixel)
        ):
            raise DeviceFault("MVS 帧不完整或与配置不符")
        if pixel.startswith("Bayer"):
            image = np.empty((height, width, 3), np.uint8)
            convert = mv.MV_CC_PIXEL_CONVERT_PARAM_EX()
            convert.nWidth, convert.nHeight = width, height
            convert.enSrcPixelType, convert.pSrcData, convert.nSrcDataLen = (
                info.enPixelType,
                frame.pBufAddr,
                length,
            )
            convert.enDstPixelType = mv.PixelType_Gvsp_BGR8_Packed
            convert.pDstBuffer = image.ctypes.data_as(ctypes.POINTER(ctypes.c_ubyte))
            convert.nDstBufferSize = image.nbytes
            check(self.camera.MV_CC_ConvertPixelTypeEx(convert), "ConvertPixelTypeEx")
            if convert.nDstLen != image.nbytes:
                raise DeviceFault("MVS Bayer 转换结果长度不符")
        else:
            source = np.ctypeslib.as_array(frame.pBufAddr, shape=(length,))
            if pixel == "Mono8":
                # 所有路径都必须在归还 SDK 缓冲前完整复制，不能等待上一帧释放。
                image = None
                if transient_gray:
                    gray = source.reshape(height, width)
                    for workspace in self._gray_buffers:
                        image = workspace.try_copy(gray)
                        if image is not None:
                            break
                if image is None:
                    image = np.frombuffer(source.tobytes(), np.uint8).reshape(
                        height, width
                    )
            elif pixel.startswith("Mono"):
                # 非 Packed 的低位对齐单通道，取有效位中最高的 8 位。
                shift = int(pixel[4:]) - 8
                image = (
                    (source.view("<u2").reshape(height, width) >> shift)
                    .clip(0, 255)
                    .astype(np.uint8)
                )
            elif pixel.startswith("BGR"):
                image = np.frombuffer(source.tobytes(), np.uint8).reshape(
                    height, width, -1
                )
            else:
                image = source.reshape(height, width, -1).copy()
                if pixel.startswith("RGB"):
                    image[:, :, :3] = image[:, :, 2::-1].copy()
        ticks = (info.nDevTimeStampHigh << 32) | info.nDevTimeStampLow
        return image, {
            "frame_number": str(info.nFrameNum),
            "device_timestamp": str(ticks) if ticks else None,
            "device_timestamp_unit": "ticks",
            "width": width,
            "height": height,
            "pixel_format": expected["PixelFormat"],
            "output_format": "Mono8"
            if image.ndim == 2
            else "BGRA8"
            if image.shape[2] == 4
            else "BGR8",
        }
