"""常连接的断开信号、退避、跨句柄帧校验与有界健康快照。"""

from collections import deque
from datetime import UTC, datetime, timedelta
from random import uniform
from threading import Event
from time import monotonic
from uuid import uuid4

from amvar_node_sdk.devices import DeviceError, DeviceFault

PROVIDER = "Hikrobot MVS"
# 只允许空闲在线设备交接给调试，退避和待复位有独立准入规则。
ACTIONS = {
    "idle": ("reconnect", "release"),
    "backoff": ("reconnect",),
    "released": ("reconnect",),
    "blocked": ("reset",),
}

# MvErrorDefine_const.py 中的网络、明确断开和 USB 读写、设备异常。
# Busy、访问拒绝和单次等帧无数据都不能证明断线。
LINK_ERRORS = {"0x80000206", "0x80000211", "0x80000300", "0x80000301", "0x80000302"}
STABLE_SECONDS = 30.0


def retry_delay(failures: int) -> float:
    """按连续失败次数退避。慢速巡检也分散执行，防止多相机同时反复枚举。"""
    if failures >= 8:
        return uniform(55.0, 65.0)
    return min(15.0, 0.5 * 2 ** (failures - 1) * uniform(0.9, 1.1))


def utc_now(delay=0.0) -> str:
    """仅供显示和日志使用，实际调度独立使用单调时钟。"""
    return (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()


class DisconnectSignal:
    """只属于单个句柄的失效标记。旧回调只会唤醒调度器，不能撤销新代次。"""

    def __init__(self, wake: Event):
        """wake 是当前 Worker 的唤醒事件，不持有设备、会话或图。"""
        self.wake = wake
        self.lost = Event()
        self.code = None

    def notify(self, code: int):
        """SDK 回调上下文只记录异常和置位，不等待设备线程或访问 SDK。"""
        self.code = code
        self.lost.set()
        self.wake.set()

    def check(self):
        """在发令及交付边界拒绝已撤销的句柄。"""
        if self.lost.is_set():
            raise DeviceFault(
                "海康相机已断开，本次操作失效",
                details={
                    "disconnected": True,
                    "operation": "DisconnectCallback",
                    "sdk_code": f"0x{self.code:08X}",
                },
            )


class FrameHistory:
    """只保存最近帧的数字标识，不持有图像、业务输入或 SDK 缓冲。"""

    def __init__(self):
        """同代次检查顺序，重新开机可重置计数，但不得再次提交已知的帧。"""
        self.recent = deque(maxlen=64)
        self.previous = None
        self.generation = None

    def accept(self, generation: str, metadata: dict):
        """兼容设备时钟和 16/32 位帧序回绕。证据矛盾时拒绝，不补发下一拍。"""
        number = int(metadata["frame_number"])
        ticks = int(metadata.get("device_timestamp") or 0)
        stale = (number, ticks) in self.recent
        if self.previous and self.generation == generation:
            previous, clock = self.previous
            # 部分设备每次启流从 0 或 1 开始，只在设备时间严格前进时接受。
            advances = 0 < (number - previous) % (1 << 32) < (1 << 31)
            wraps = 0xFFF0 <= previous <= 0xFFFF and number < 16
            restart = number in (0, 1) and ticks > clock > 0
            stale |= not (advances or wraps or restart)
            stale |= bool(clock and ticks and ticks < clock)
        if stale:
            raise DeviceFault(
                "相机返回重复、回退或归属不明的帧，禁止补拍",
                details={"operation": "FrameSequence", "frame_number": number},
            )
        self.generation = generation
        self.previous = (number, ticks)
        self.recent.append(self.previous)


class DeviceHealth:
    """单设备在设备线程内更新状态，宿主只持有按契约复制的最近快照。"""

    def __init__(self, serial, watch):
        """serial 为设备序列号，watch 的生命周期与当前 Worker 实例一致。"""
        self.key = "hikrobot:" + serial
        self.watch = watch
        self.data = {
            "format_id": "amvar.runtime-device-status.v1",
            "provider": PROVIDER,
            "state_token": uuid4().hex,
            "actions": [],
            "serial_number": serial,
            "state": "connecting",
            "available": False,
            "waiting_external": False,
            "next_retry_at": None,
            "reconnect_attempts": 0,
            "reconnect_count": 0,
            "consecutive_failures": 0,
            "last_error": None,
        }
        self.online_since = None
        self.retryable = False

    @property
    def state(self) -> str:
        """调度器仅读取当前状态字符串。"""
        return self.data["state"]

    def publish(self, state=None, **changes):
        """不在回调中发布。available 表示此时是否可立即申请一次借用。"""
        if state is not None:
            # 无故障巡检不打断操作确认。借用、重建、异常和维护均撤销旧令牌。
            if state != "checking" and not (
                state == "idle" and self.state == "checking"
            ):
                self.data["state_token"] = uuid4().hex
            self.data["actions"] = list(ACTIONS.get(state, ()))
            self.data.update(
                state=state, available=state == "idle", waiting_external=False
            )
            if state != "backoff":
                self.data["next_retry_at"] = None
        self.data.update(changes)
        self.watch.publish(self.key, self.data.copy())

    def probed(self):
        """成功的探测才标为在线，连续稳定一段时间后重置退避。"""
        now = monotonic()
        self.data["last_probe_at"] = utc_now()
        if self.online_since is None:
            self.online_since = now
        elif now - self.online_since >= STABLE_SECONDS:
            self.data["consecutive_failures"] = 0

    def fault(self, stage, error):
        """只保留经过挑选的标量诊断。禁止在后台长期保留异常及其调用栈。"""
        details = error.details if isinstance(error, DeviceError) else {}
        code = details.get("sdk_code")
        message = (
            error.message if isinstance(error, DeviceError) else type(error).__name__
        )
        self.retryable = bool(details.get("disconnected") or code in LINK_ERRORS)
        self.data.update(
            last_stage=str(details.get("operation") or stage)[:128],
            last_error=message[:512],
            sdk_code=code,
        )

    def backoff(self) -> float:
        """计算下一次尝试的时间并发布离线状态。"""
        self.online_since = None
        self.data["consecutive_failures"] += 1
        delay = retry_delay(self.data["consecutive_failures"])
        self.publish("backoff", next_retry_at=utc_now(delay))
        return monotonic() + delay

    def unavailable(self):
        """在退避或需复位期间快速拒绝业务，调用方不能强制提前重连。"""
        if self.state == "released":
            message = "相机已释放给调试，须在运行实例诊断页重新连接后使用"
        elif self.state == "blocked":
            reason = self.data["last_error"] or "需现场核对并复位"
            message = (
                "相机暂停使用，未决拍摄或参数未恢复，需现场核对并复位"
                if "未决" in reason else "相机暂停使用，需现场核对并复位"
            )
        else:
            message = "相机断开或正在重连，当前调用未发令"
        raise DeviceFault(message, details={"device": self.data.copy()})
