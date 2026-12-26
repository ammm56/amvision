"""供真实 Worker 注入的 MVS 模拟绑定，避免子进程加载 API 和测试装配。"""

import ctypes
import gc
import os
from pathlib import Path
from threading import get_native_id
from time import perf_counter_ns, thread_time_ns
from types import SimpleNamespace as Obj

SERIAL = "00123"
CAMERAS = ((SERIAL, "gige"), ("009", "usb3"), ("00456", "gige"), ("010", "usb3"))
SIZES = {"tiny": (12, 8), "5mp": (2448, 2048), "25mp": (5120, 5120)}

# 节拍测试每个 Worker 只驱动一个序列号，节点和设备线程共用同一进程的单调时钟。
_camera_marks: list[tuple[int, str, int, int, int]] = []


def _thread_cycle_reader():
    """仅计量当前线程。Windows 原生周期与耗时单位不同，不按标称主频换算。"""
    if os.name != "nt":
        return None
    try:
        # 保留 GIL，避免查询探针本身在其他线程竞争时反复让出解释器。
        kernel = ctypes.PyDLL("kernel32")
        query = kernel.QueryThreadCycleTime
        query.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulonglong))
        query.restype = ctypes.c_int
        return query
    except (AttributeError, OSError):
        return None


_cycles = _thread_cycle_reader()


def mark_camera_stage(key: str) -> None:
    """仅由临时测试包记录阶段 key，采集期间不格式化、不追加文件。"""
    cycles = ctypes.c_ulonglong()
    # Windows 当前线程伪句柄 -2。没有计数器时单独标识不可用。
    value = cycles.value if _cycles and _cycles(-2, ctypes.byref(cycles)) else -1
    _camera_marks.append((perf_counter_ns(), key, get_native_id(), thread_time_ns(), value))


class FakeCamera:
    """模拟两个接口的枚举、一个独占设备、动态 ROI 约束和可立即复用的帧缓冲。"""

    def __init__(self):
        """初始设备参数、调用记录、失效注入点与厂商结构体替身。"""
        from custom_nodes.hikrobot_mvs_nodes.backend.features import source_bytes
        from custom_nodes.hikrobot_mvs_nodes.spec import PIXELS

        # 绑定当前测试包的长度计算，采集期间无需重复解析节点包模块。
        self._source_bytes = source_bytes
        self.values = {
            "Width": 12,
            "Height": 8,
            "OffsetX": 0,
            "OffsetY": 0,
            "ExposureTime": 600.0,
            "Gain": 1.0,
            "ExposureAuto": "Continuous",
            "GainAuto": "Continuous",
            "TriggerMode": "Off",
            "TriggerSource": "Line0",
            "TriggerSelector": "FrameStart",
            "AcquisitionMode": "Continuous",
            "TriggerCacheEnable": True,
            "TriggerDelay": 0.0,
            "AcquisitionFrameRateEnable": False,
            "AcquisitionFrameRate": 20.0,
            "PixelFormat": "Mono8",
            "ReverseX": False,
            "ReverseY": False,
        }
        self.initial = dict(self.values)
        self.enums = {
            "ExposureAuto": ("Off", "Continuous"),
            "GainAuto": ("Off", "Continuous"),
            "PixelFormat": PIXELS,
            "AcquisitionMode": ("Continuous", "MultiFrame"),
            "TriggerSelector": ("FrameStart",),
            "TriggerSource": ("Line0", "Software"),
            "TriggerMode": ("Off", "On"),
        }
        self.events = []
        self.shots = []
        self.waits = []
        self.fault = ""
        self.cancel = None
        self.readonly = set()
        self.unsupported = set()
        self.binding = Obj(
            MvCamera=self,
            MV_ACCESS_Exclusive=1,
            MV_GIGE_DEVICE=1,
            MV_USB_DEVICE=4,
            MV_CC_DEVICE_INFO_LIST=Obj,
            MV_CC_DEVICE_INFO=Obj(from_buffer_copy=lambda device: device),
            MV_XML_AccessMode=ctypes.c_int,
            AM_NI=0,
            AM_WO=2,
            AM_RO=3,
            AM_RW=4,
            MV_E_SUPPORT=0x80000001,
            MV_E_NODATA=0x80000007,
            MVCC_INTVALUE_EX=Obj,
            MVCC_FLOATVALUE=Obj,
            MVCC_ENUMVALUE_EX=Obj,
            MVCC_ENUMENTRY=Obj,
            MV_FRAME_OUT=Obj,
            MV_CC_PIXEL_CONVERT_PARAM_EX=Obj,
        )
        for i, pixel in enumerate(PIXELS):
            setattr(
                self.binding, "PixelType_Gvsp_" + pixel.replace("Packed", "_Packed"), i
            )

    def __call__(self):
        """模拟 MvCamera 构造器。"""
        return self

    def event(self, key):
        """记录厂商调用并按名称注入错误码。"""
        self.events.append(key)
        return 0x80000003 if self.fault == key else 0

    def MV_CC_Initialize(self):
        """初始化。"""
        return self.event("init")

    def MV_CC_Finalize(self):
        """终止 SDK。"""
        return self.event("finalize")

    def MV_CC_GetSDKVersion(self):
        """模拟版本字。"""
        return 0x04090003

    def MV_CC_EnumDevices(self, mask, devices):
        """按接口掩码填写枚举列表，允许模拟重复序列号。"""
        devices.pDeviceInfo = []
        for kind, key, serial in [
            (1, "stGigEInfo", SERIAL),
            (4, "stUsb3VInfo", SERIAL if self.fault == "duplicate" else "009"),
        ]:
            if kind & mask and self.fault != "empty":
                item = Obj(
                    chSerialNumber=serial.encode() + b"\0xxx", chModelName=b"MV-TEST"
                )
                devices.pDeviceInfo.append(
                    Obj(contents=Obj(nTLayerType=kind, SpecialInfo=Obj(**{key: item})))
                )
        devices.nDeviceNum = len(devices.pDeviceInfo)
        return self.event("enum")

    def MV_CC_CreateHandle(self, device):
        """创建指定设备句柄。"""
        assert device.nTLayerType in (1, 4)
        return self.event("create")

    def MV_CC_OpenDevice(self, access, key):
        """只接受非抢占式独占打开。"""
        assert (access, key) == (1, 0)
        return self.event("open")

    def MV_CC_CloseDevice(self):
        """关闭。"""
        return self.event("close")

    def MV_CC_DestroyHandle(self):
        """销毁。"""
        return self.event("destroy")

    def MV_XML_GetNodeAccessMode(self, name, mode):
        """模拟只读、可写及不支持的参数。"""
        if (
            self.fault == "source_hidden"
            and name == "TriggerSource"
            and self.values["TriggerMode"] == "Off"
        ):
            mode.value = 1
            return 0
        mode.value = (
            0
            if name in self.unsupported
            or (name not in self.values and name != "PayloadSize")
            else 3
            if name in self.readonly or name == "PayloadSize"
            else 4
        )
        return 0

    def MV_CC_GetIntValueEx(self, name, data):
        """宽高和偏移量互相限制，必须每次重新读取范围。"""
        v = self.values
        bounds = {
            "Width": 12 - v["OffsetX"],
            "Height": 8 - v["OffsetY"],
            "OffsetX": 12 - v["Width"],
            "OffsetY": 8 - v["Height"],
        }
        size = self._source_bytes(v["Width"], v["Height"], v["PixelFormat"])
        data.nCurValue = v.get(name, size)
        data.nMin = 2 if name in ("Width", "Height") else 0
        data.nMax = bounds.get(name, size)
        data.nInc = 2
        return 0

    def MV_CC_GetFloatValue(self, name, data):
        """模拟浮点能力。"""
        data.fCurValue, data.fMin, data.fMax = self.values[name], 0.0, 10000.0
        return 0

    def MV_CC_GetEnumValueEx(self, name, data):
        """模拟相机特有的枚举索引。"""
        data.nCurValue = self.enums[name].index(self.values[name])
        data.nSupportedNum = len(self.enums[name])
        data.nSupportValue = list(range(data.nSupportedNum))
        return 0

    def MV_CC_GetEnumEntrySymbolic(self, name, entry):
        """把索引转换为符号。"""
        entry.chSymbolic = self.enums[name][entry.nValue].encode()
        return 0

    def MV_CC_GetBoolValue(self, name, data):
        """填充布尔指针。"""
        data.value = self.values[name]
        return 0

    def write(self, name, value):
        """模拟写入生效、回读偏差、恢复失败。"""
        if self.fault == "restore" and name == "Gain" and value == 1:
            return 3
        self.values[name] = (
            value + 5
            if self.fault == "mismatch" and name == "Gain" and value == 4
            else value
        )
        return self.event("write:" + name)

    MV_CC_SetIntValueEx = MV_CC_SetFloatValue = MV_CC_SetBoolValue = (
        MV_CC_SetEnumValueByString
    ) = write

    def MV_CC_StartGrabbing(self):
        """启动取流。"""
        return self.event("start")

    def MV_CC_ClearImageBuffer(self):
        """清空历史帧。"""
        return self.event("clear")

    def MV_CC_SetCommandValue(self, command):
        """记录唯一一次触发时的参数，支持命令刚发出时取消。"""
        assert command == "TriggerSoftware" and self.values["TriggerMode"] == "On"
        assert (
            self.values["TriggerSource"] == "Software"
            and not self.values["TriggerCacheEnable"]
        )
        self.shots.append(dict(self.values))
        if self.cancel:
            self.cancel.set()
        return self.event("trigger")

    def MV_CC_GetImageBuffer(self, frame, timeout):
        """交付有标识的模拟帧或返回无数据，帧内容随拍次变化。"""
        self.waits.append(timeout)
        if self.fault == "timeout" or (self.fault == "poll" and len(self.waits) == 1):
            return self.binding.MV_E_NODATA
        if self.fault == "receive":
            return 5
        v = self.values
        w, h, fmt = v["Width"], v["Height"], v["PixelFormat"]
        size = self._source_bytes(w, h, fmt)
        self.buffer = (ctypes.c_ubyte * size)(*([len(self.shots)] * size))
        if fmt.endswith("Packed"):
            self.buffer[:3] = [1, 2, 3]
        frame.pBufAddr = ctypes.cast(self.buffer, ctypes.POINTER(ctypes.c_ubyte))
        frame.stFrameInfo = Obj(
            nWidth=w,
            nHeight=h,
            nExtendWidth=0,
            nExtendHeight=0,
            nFrameLenEx=0,
            nFrameLen=size - int(self.fault == "short"),
            enPixelType=self.enums["PixelFormat"].index(fmt),
            nLostPacket=int(self.fault == "lost"),
            nSubImageNum=0,
            nDevTimeStampHigh=1,
            nDevTimeStampLow=42,
            nFrameNum=len(self.shots),
        )
        return self.event("receive")

    def MV_CC_ConvertPixelTypeEx(self, convert):
        """用固定颜色验证转换目的缓冲的所有权。"""
        ctypes.memset(convert.pDstBuffer, 7, convert.nDstBufferSize)
        convert.nDstLen = convert.nDstBufferSize
        return self.event("convert")

    def MV_CC_FreeImageBuffer(self, frame):
        """归还时立即覆盖所有数据，暴露对原缓冲区的错误引用。"""
        ctypes.memset(frame.pBufAddr, 0, len(self.buffer))
        return self.event("free")

    def MV_CC_StopGrabbing(self):
        """停止本拍取流。"""
        return self.event("stop")


class LoggedCamera(FakeCamera):
    """测试专用厂商替身，逐项记录实际执行的进程和操作顺序。"""

    def event(self, key):
        """每次写完立即关闭文件，父进程可在正式停止前后分别核验。"""
        path = Path(os.environ["AMVAR_MVS_STATE_DIR"]) / "operations.log"
        with path.open("a", encoding="utf-8") as output:
            output.write(f"{os.getpid()} {key}\n")
        return super().event(key)

    @property
    def offline(self):
        """只控制指定测试进程的模拟网线。"""
        return (
            Path(os.environ["AMVAR_MVS_STATE_DIR"]) / f"{os.getpid()}.offline"
        ).exists()

    def MV_CC_IsDeviceConnected(self):
        """空闲时拔线由 SDK 连接检查发现。"""
        return not self.offline

    def MV_CC_EnumDevices(self, mask, devices):
        """模拟掉线时暂时无法枚举，禁止错误打开。"""
        code = super().MV_CC_EnumDevices(mask, devices)
        if self.offline:
            devices.nDeviceNum = 0
        return code


class TimedCamera(LoggedCamera):
    """每个 Worker 单独记录厂商时间，避免并发写同一文件。"""

    def __init__(self):
        """只在临时测试包装配中选择 Mono8 画幅。"""
        super().__init__()
        self.root = Path(os.environ["AMVAR_MVS_STATE_DIR"])
        self.size = (self.root / "frame-size").read_text(encoding="utf-8")
        self.buffered = (self.root / "buffer-events").exists()
        self.log = []
        width, height = SIZES[self.size]
        self.values.update(Width=width, Height=height)

    @staticmethod
    def _measure_gc(phase, info):
        """只在显式诊断时记录 Worker 全代回收的起止点，不干预收集时机。"""
        if info["generation"] == 2:
            mark_camera_stage("worker_gc2_" + phase)

    def MV_CC_FreeImageBuffer(self, frame):
        """记录应用完成复制的时刻，单独计量模拟 SDK 覆写 frame 的成本。"""
        mark_camera_stage("free_begin")
        code = super().MV_CC_FreeImageBuffer(frame)
        mark_camera_stage("overwrite_end")
        return code

    def MV_CC_EnumDevices(self, mask, devices):
        """为两个接口各增加一个不同的模拟序列号。"""
        code = super().MV_CC_EnumDevices(mask, devices)
        for serial, transport in CAMERAS[2:]:
            kind, key = (1, "stGigEInfo") if transport == "gige" else (4, "stUsb3VInfo")
            if mask & kind:
                info = Obj(chSerialNumber=serial.encode(), chModelName=b"MV-TEST")
                item = Obj(nTLayerType=kind, SpecialInfo=Obj(**{key: info}))
                devices.pDeviceInfo.append(Obj(contents=item))
        devices.nDeviceNum = len(devices.pDeviceInfo)
        return code

    def MV_CC_GetIntValueEx(self, name, data):
        """模拟大画幅传感器的范围及当前帧大小。"""
        code = super().MV_CC_GetIntValueEx(name, data)
        if name in ("Width", "Height"):
            data.nMax = self.values[name]
        return code

    def MV_CC_GetImageBuffer(self, frame, timeout):
        """按帧号填满整块 Mono8 缓冲，复用分配，避免生成数千万个 Python 列表元素。"""
        if self.size == "tiny":
            return super().MV_CC_GetImageBuffer(frame, timeout)
        width, height = SIZES[self.size]
        length = width * height
        if not hasattr(self, "buffer"):
            self.buffer = (ctypes.c_ubyte * length)()
        number = len(self.shots)
        ctypes.memset(self.buffer, number % 256, length)
        frame.pBufAddr = ctypes.cast(self.buffer, ctypes.POINTER(ctypes.c_ubyte))
        frame.stFrameInfo = Obj(
            nWidth=width,
            nHeight=height,
            nExtendWidth=0,
            nExtendHeight=0,
            nFrameLenEx=0,
            nFrameLen=length,
            enPixelType=self.binding.PixelType_Gvsp_Mono8,
            nLostPacket=0,
            nSubImageNum=0,
            nDevTimeStampHigh=1,
            nDevTimeStampLow=number,
            nFrameNum=number,
        )
        code = self.event("receive")
        mark_camera_stage("copy_begin")
        return code

    def event(self, key):
        """取流和连接事件取同机单调时间，跳过参数写入日志。"""
        if key == "init" and os.environ.get("AMVAR_TEST_WORKER_GC") == "1":
            if self._measure_gc not in gc.callbacks:
                gc.callbacks.append(self._measure_gc)
        elif key == "finalize" and self._measure_gc in gc.callbacks:
            gc.callbacks.remove(self._measure_gc)
        if not key.startswith("write:"):
            when = perf_counter_ns()
            path = self.root / f"{os.getpid()}.log"
            self.log.append(f"{when} {key}\n")
            if not self.buffered or key == "finalize":
                with path.open("a", encoding="utf-8") as stream:
                    stream.writelines(self.log)
                self.log.clear()
            if key == "finalize" and _camera_marks:
                # 保留原厂商事件文件及计数口径，阶段记录单独在结束时写出。
                with path.with_suffix(".stages").open("a", encoding="utf-8") as stream:
                    stream.writelines(
                        f"{t} {name} {tid} {cpu} {cycles}\n"
                        for t, name, tid, cpu, cycles in _camera_marks
                    )
                _camera_marks.clear()
        return FakeCamera.event(self, key)


class MultiSerialCamera(FakeCamera):
    """以实际打开的设备序列号编码像素，归还帧时沿用原替身的清零操作。"""

    def MV_CC_EnumDevices(self, mask, devices):
        devices.pDeviceInfo = []
        if 1 & mask:
            for index in range(10):
                serial = f"cam-{index}".encode() + b"\0"
                item = Obj(chSerialNumber=serial, chModelName=b"MV-SIM-10")
                devices.pDeviceInfo.append(Obj(contents=Obj(nTLayerType=1, SpecialInfo=Obj(stGigEInfo=item))))
        devices.nDeviceNum = len(devices.pDeviceInfo)
        return self.event("enum")

    def MV_CC_CreateHandle(self, device):
        self.index = int(device.SpecialInfo.stGigEInfo.chSerialNumber.rstrip(b"\0").split(b"-")[1])
        self.exposures = self.released = 0
        return super().MV_CC_CreateHandle(device)

    def MV_CC_IsDeviceConnected(self):
        return True

    def MV_CC_SetCommandValue(self, command):
        self.exposures += 1
        return super().MV_CC_SetCommandValue(command)

    def MV_CC_GetImageBuffer(self, frame, timeout):
        code = super().MV_CC_GetImageBuffer(frame, timeout)
        if not code:
            seq = self.exposures
            frame.stFrameInfo.nFrameNum = seq
            frame.stFrameInfo.nDevTimeStampLow = seq
            ctypes.memset(frame.pBufAddr, 1 + self.index * 25 + (seq - 1) % 25, len(self.buffer))
        return code

    def MV_CC_FreeImageBuffer(self, frame):
        """长测只累计曝光与归还次数，避免替身保留每帧的参数和调用历史。"""
        code = super().MV_CC_FreeImageBuffer(frame)
        if not code:
            self.released += 1
        self.shots.clear()
        self.events.clear()
        self.waits.clear()
        return code

    def MV_CC_CloseDevice(self):
        path = Path(os.environ["AMVAR_MVS_STATE_DIR"]) / f"cam-{self.index}"
        with path.open("x", encoding="ascii") as stream:
            stream.write(f"{self.exposures}/{self.released}")
        return super().MV_CC_CloseDevice()
