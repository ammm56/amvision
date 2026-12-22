"""提供包内清理保护、跨进程设备独占和未决拍摄记录。"""

import errno
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from amvar_node_sdk.devices import (
    DeviceBusy,
    DeviceError,
    DeviceFault,
)


@contextmanager
def cleanup(action, stage: str):
    """退出时执行 action。已有主错误时追加清理阶段，保留主错误类型。"""
    try:
        yield
    except BaseException as primary:
        try:
            action()
        except Exception as failure:  # noqa: BLE001 - 保留原故障及独立的清理故障
            primary.add_note(f"MVS {stage} 清理失败: {failure}")
            if isinstance(primary, DeviceError):
                primary.details.setdefault("cleanup_failures", []).append(stage)
        raise
    else:
        action()


def state_directory() -> Path:
    """仅允许受信任的本机配置指定共享状态目录。"""
    configured = os.environ.get("AMVAR_MVS_STATE_DIR")
    if configured:
        root = Path(configured)
    else:
        root = Path(os.environ.get("ProgramData", "")) / "amvar" / "hikrobot-mvs"
    if not root.is_absolute():
        raise DeviceFault("请配置相机本机共享状态目录的绝对路径")
    return root


@contextmanager
def exclusive(root: Path, serial: str, *, runtime=False):
    """持有序列号对应的非阻塞操作系统文件锁，返回同目录的未决记录路径。"""
    stem = sha256(serial.encode("utf-8")).hexdigest()
    marker = root / (stem + ".pending")
    try:
        root.mkdir(parents=True, exist_ok=True)
        lock = (root / (stem + ".lock")).open("a+b")
    except OSError as exc:
        raise DeviceFault("无法访问 MVS 共享状态目录") from exc
    with lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise DeviceBusy("海康相机正在使用或设备锁不可用") from exc
        check_pending(marker, serial)
        if not runtime and read_reference(marker) is not None:
            raise DeviceFault("相机有待核对的常连接基线，需在正式实例确认后释放")
        # 关闭文件描述符即释放锁，保留锁文件，避免删除后新旧进程锁住不同文件。
        yield marker


def check_pending(marker: Path, serial: str, *, capture_only=False) -> None:
    """新开与再次借用均检查保护记录，无法确认记录状态时停止准入。"""
    protections = (
        (marker, "相机有未决拍摄，需现场核对并复位"),
        (
            marker.with_suffix(".strobe"),
            "相机频闪输出未确认恢复，需现场核对接线、输出和设备状态",
        ),
        (
            marker.with_suffix(".settings"),
            "相机参数未确认恢复，需现场核对配置和设备状态",
        ),
    )
    for pending, message in protections[:1] if capture_only else protections:
        try:
            pending.stat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise DeviceFault("无法检查相机保护记录") from error
        raise DeviceFault(
            message, details={"serial_number": serial, "marker": pending.name}
        )


def mark_pending(
    path: Path, capture_id: str, generation: str, *, field="capture_id"
) -> None:
    """在触发或修改输出前独占创建未决记录并刷盘，失败时禁止操作。"""
    write_guard(path, {field: capture_id, "generation": generation})


def _link_pending(path: Path, pending: Path) -> bool:
    """同目录独占增加拍摄名。仅明确不支持硬链接且目标不存在时回到分开刷盘。"""
    try:
        os.link(path, pending)
    except OSError as error:
        code = getattr(error, "winerror", None)
        if code is not None:
            unsupported = code in (
                1,
                50,
            )  # ERROR_INVALID_FUNCTION / ERROR_NOT_SUPPORTED
        else:
            unsupported = error.errno in (
                errno.ENOSYS,
                getattr(errno, "EOPNOTSUPP", -1),
            )
        if not unsupported:
            raise
        try:
            pending.stat(follow_symlinks=False)
        except FileNotFoundError:
            return False
        raise
    return True


@dataclass(frozen=True)
class GuardFile:
    """独立保护文件的创建路径、原始文件身份和含拍摄编号的完整内容。"""

    path: Path
    identity: os.stat_result
    content: bytes

    def verify(self) -> None:
        """在同一打开句柄核对身份与完整内容，拒绝替换、截断和追加。"""
        try:
            with self.path.open("rb") as file:
                if (
                    os.path.samestat(self.identity, os.fstat(file.fileno()))
                    and file.read(len(self.content) + 1) == self.content
                ):
                    return
        except OSError as error:
            raise DeviceFault("无法核对相机保护记录") from error
        raise DeviceFault("相机保护记录已变化，需现场核对")


def write_guard(
    path: Path,
    payload: dict,
    *,
    pending: Path | None = None,
    evidence: list[GuardFile] | None = None,
) -> bool:
    """独占写入并刷盘，返回是否建立硬链接。evidence 可收集独立文件的核对依据。"""
    linked = False
    try:
        with path.open("x", encoding="utf-8") as file:
            if pending is not None:
                linked = _link_pending(path, pending)
            content = json.dumps(payload)
            file.write(content)
            file.flush()
            if evidence is not None:
                identity = os.fstat(file.fileno())
                if not identity.st_ino:
                    raise DeviceFault("无法确认相机保护记录的文件身份")
                evidence.append(GuardFile(path, identity, content.encode("utf-8")))
            os.fsync(file.fileno())
    except OSError as exc:
        raise DeviceFault("MVS 未决记录写入失败，已禁止触发") from exc
    return linked


REFERENCE_FORMAT = "amvar.hikrobot.baseline.v1"


def read_reference(marker: Path, *, handoff=False) -> dict | None:
    """读取已确认的只读基线或调试交接记录。缺失以外的读取异常均禁止自动建连。"""
    try:
        with marker.with_suffix(".handoff" if handoff else ".baseline").open(
            "rb"
        ) as file:
            raw = file.read(65537)
        if len(raw) > 65536:
            raise ValueError("基线过大")
        reference = json.loads(raw)
        if (
            not isinstance(reference, dict)
            or reference.get("format_id") != REFERENCE_FORMAT
            or not isinstance(reference.get("identity"), dict)
            or not isinstance(reference.get("features"), dict)
        ):
            raise ValueError("不支持的基线")
        return reference
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as error:
        raise DeviceFault("常连接基线不存在有效记录，需现场核对") from error
