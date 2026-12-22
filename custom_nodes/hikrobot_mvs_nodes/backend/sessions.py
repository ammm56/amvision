"""每次执行借用独占相机，跨节点只传递本次执行有效的一次性引用。"""

import os
from contextlib import ExitStack, contextmanager
from threading import Lock
from uuid import uuid4

from amvar_node_sdk import Invocation
from amvar_node_sdk.devices import (
    DeviceBusy,
    DeviceError,
    DeviceFault,
    DeviceInputError,
)

from ..spec import SESSION
from .connections import RuntimeConnections
from .features import Settings
from .guard import GuardFile, cleanup, mark_pending, write_guard
from .physical import open_physical
from .recovery import utc_now

# 仅由现场明确选择。独立文件需要两次 fsync，磁盘同步慢时保留单次刷盘。
SEPARATE_GUARDS = os.environ.get("AMVAR_MVS_SEPARATE_GUARDS") == "1"


class Session:
    """保存设备、初始参数恢复记录、业务标识、代次和顺序号。"""

    def __init__(self, request_ids, manager: RuntimeConnections | None):
        """request_ids 属于本次工件，manager 只在正式常连接模式存在。"""
        self.request_ids = request_ids
        self.manager = manager
        self.slot = None
        self.connection_id = None
        self.reused = False
        self.retained = False
        self.stack = ExitStack()
        self.output_reserved = False
        self.settings_reserved = False
        # 仅在单次软件拍摄准备期间允许合并首次改参和本拍的保护记录。
        self.preparing_capture = None
        self.pending_reserved = False
        self.guard_files: list[GuardFile] = []
        self.lock = Lock()
        self.active = True
        self.session_id = uuid4().hex
        self.generation = uuid4().hex
        self.sequence = 0
        self.shots = 0
        self.revision = 0

    def initialize(self, sdk_factory, p, control, *, production: bool) -> None:
        """会话已登记才申请设备，部分打开失败也由该会话释放。"""
        if self.manager is None:
            self.device, self.identity, self.marker = open_physical(
                self.stack, sdk_factory, p, control, production=production
            )
        else:
            slot = self.slot = self.manager.claim(p)
            self.stack.enter_context(cleanup(self.release, "release"))
            self.reused = slot.call(slot.prepare, sdk_factory, control)
            self.connection_id = slot.connection_id
            self.device, self.identity, self.marker = (
                slot.device,
                slot.identity,
                slot.marker,
            )
        self.output_marker = self.marker.with_suffix(".strobe")
        self.settings_marker = self.marker.with_suffix(".settings")
        self.settings = Settings(
            self.device,
            self.reserve_output,
            self.reserve_settings if self.slot else None,
        )
        self.stack.enter_context(cleanup(self.restore_settings, "restore"))
        control.checkpoint()

    def check_connection(self) -> None:
        """只核对当前租用代次和异步失效标记，不在节点线程访问 SDK。"""
        if self.slot is not None:
            self.slot.check(self.connection_id)

    def accept_frame(self, metadata: dict) -> None:
        """只在设备线程核对已复制且已归还缓冲的帧。"""
        if self.slot is not None:
            self.check_connection()
            self.slot.frames.accept(self.connection_id, metadata)

    def set_waiting_external(self, waiting: bool) -> None:
        """外触发无边沿与设备离线分开显示。"""
        if self.slot is not None:
            self.slot.health.publish(waiting_external=waiting)

    def frame_completed(self) -> None:
        """确认成功收回的一帧，只留时间，不在管理器内保存图像。"""
        if self.slot is not None:
            self.slot.health.publish(last_frame_at=utc_now())

    def call(self, action, *args):
        """常连接操作串行执行。已断开的会话不得重新选机或续拍。"""
        if self.slot is None:
            return action(*args)
        try:
            self.manager.require_available()
            self.check_connection()
            result = self.slot.call(action, *args)
            self.check_connection()
            return result
        except DeviceInputError:
            raise
        except BaseException as error:
            self.slot.record_failure("operation", error)
            raise

    def release(self):
        """恢复动作先于归还，关闭失败交给工作流作用域记录。"""
        self.retained = self.manager.release(self.slot)

    def connection_summary(self, *, closing=False):
        """仅常连接输出版本化摘要。物理标识不能作为会话引用使用。"""
        if self.slot is None:
            return {}
        result = {
            "format_id": "amvar.hikrobot.connection.v1",
            "scope": "runtime",
            "connection_id": self.connection_id,
            "reused": self.reused,
        }
        if closing:
            result.update(session_closed=True, device_connected=self.retained)
        return {"connection": result}

    @contextmanager
    def capture_guard(self, p: dict, record: dict):
        """只让本拍在首次改参时提前登记。发令结果未知或收帧失败时保留拍摄名。"""
        if (
            self.slot is not None
            and not self.settings_reserved
            and p.get("trigger_source") != "hardware"
            and self.settings.trigger_profile.get("trigger_source") != "hardware"
        ):
            self.preparing_capture = record["capture_id"]

        def finish():
            """仅撤销已成功登记且确定未发令的拍摄名，保留原始故障。"""
            self.preparing_capture = None
            reserved, self.pending_reserved = self.pending_reserved, False
            if reserved and record["trigger_status"] == "not_issued":
                self.check_guards()
                try:
                    self.marker.unlink()
                    self.forget_pending()
                except OSError as error:
                    raise DeviceFault("无法撤销未发令的拍摄记录") from error

        with cleanup(finish, "capture_guard"):
            yield

    def forget_pending(self):
        """删除本拍记录后仅保留参数文件的核对依据。"""
        del self.guard_files[1:]

    def reserve_pending(self, capture_id: str) -> None:
        """已有独立参数记录时，每次后续拍摄均重新登记并核对本拍文件。"""
        if not self.guard_files:
            mark_pending(self.marker, capture_id, self.generation)
            return
        self.check_guards()
        files = []
        write_guard(
            self.marker,
            {"capture_id": capture_id, "generation": self.generation},
            evidence=files,
        )
        self.guard_files.extend(files)
        self.check_guards()

    def check_guards(self):
        """软件命令前和撤销前核对独立文件或同一文件的两个名称。"""
        if self.guard_files:
            for guard in self.guard_files:
                guard.verify()
            return
        try:
            if self.marker.samefile(self.settings_marker):
                return
        except OSError as error:
            raise DeviceFault("无法核对未决拍摄记录") from error
        raise DeviceFault("未决拍摄记录已变化，需现场核对")

    def reserve_settings(self, name: str) -> None:
        """首次可能改变相机参数之前记录恢复责任，防止进程被强退后继承脏参数。"""
        self.check_connection()
        if not self.settings_reserved:
            payload = {
                "format_id": "amvar.hikrobot.settings-guard.v1",
                "connection_id": self.connection_id,
                "generation": self.generation,
                "first_feature": name,
            }
            if self.preparing_capture is not None:
                payload["capture_id"] = self.preparing_capture
            pending = self.marker if self.preparing_capture is not None else None
            if pending is not None and SEPARATE_GUARDS:
                # Windows 每拍建立硬链接有长尾。两份记录均刷盘后才允许首次改参。
                files = []
                write_guard(self.settings_marker, payload, evidence=files)
                write_guard(pending, payload, evidence=files)
                self.guard_files = files
                self.pending_reserved = True
            else:
                self.pending_reserved = write_guard(
                    self.settings_marker, payload, pending=pending
                )
            self.settings_reserved = True

    @property
    def key(self):
        """作用域内部登记键。"""
        return self.session_id

    def reference(self) -> dict:
        """生成不包含设备、序列号、指针或本机路径的引用。"""
        return {
            "session_id": self.session_id,
            "generation": self.generation,
            "sequence": self.sequence,
        }

    def reserve_output(self, line: str) -> None:
        """第一次配置输出前刷盘，覆盖设置节点与启流之间的空档，在线改参不重复写盘。"""
        if not self.output_reserved:
            mark_pending(
                self.output_marker, line, self.generation, field="first_strobe_line"
            )
            self.output_reserved = True

    def restore_settings(self) -> None:
        """恢复失败时即使历史已被局部清理清空，也不能再次借用。"""
        if self.slot is None:
            return self._restore()
        try:
            # 即使管理器已停止准入或监督器已超期，也要在原设备线程上恢复。
            self.slot.call(self._restore)
        except BaseException as error:
            self.slot.record_failure("restore", error)
            raise

    def _restore(self) -> None:
        """设备线程恢复基线，所有写入已确认恢复后才解除相应保护。"""
        had_writes = bool(self.settings.history)
        self.settings.restore()
        if self.slot is not None:
            if self.settings.restore_failed or self.device.cleanup_failed:
                raise DeviceFault("相机存在未确认的参数、取流或缓冲回收")
            if had_writes:
                self.device.require_connected()
                self.slot.signal.check()
            elif not self.slot.invalid:
                try:
                    self.device.require_connected()
                except DeviceFault as error:
                    # 没有待恢复写入时，掉线属于可恢复的连接故障，不能误报资源泄漏。
                    if not error.details.get("disconnected"):
                        raise
                    self.slot.record_failure("release", error)
            if self.settings_reserved:
                for guard in self.guard_files:
                    guard.verify()
                try:
                    self.settings_marker.unlink()
                except OSError as exc:
                    raise DeviceFault("无法清除参数恢复记录，需现场核对") from exc
                self.settings_reserved = False
        if self.output_reserved and not self.settings.restore_failed:
            try:
                self.output_marker.unlink()
            except OSError as exc:
                raise DeviceFault("无法清除频闪输出未决记录，需现场核对") from exc
            self.output_reserved = False

    def finish(self) -> None:
        """与正在进行的操作互斥。参数恢复失败仍会关闭设备并释放锁。"""
        with self.lock:
            self.active = False
            if self.slot is None:
                self.stack.close()
                return
            # 监督器拒绝已超期的操作时，仍须执行整个清理栈，不能遗留借用。
            with ExitStack() as bounds, self.stack:
                bounds.enter_context(
                    self.manager.watch.operation("hikrobot.session.release", 10.0)
                )


def index(scope: Invocation) -> dict:
    """只在作用域锁内创建轻量索引，设备操作在锁外进行。"""
    return scope.run_resource(SESSION, dict, dict.clear)


def open_session(
    scope: Invocation,
    sdk_factory,
    p: dict,
    request_ids: dict,
    control,
    *,
    manager: RuntimeConnections | None = None,
    production: bool = False,
) -> Session:
    """本次执行持有逻辑会话，物理栈交给短连接会话或常连接管理器。"""
    sessions = index(scope)
    session = Session(request_ids, manager)
    scope.devices.register(session.key, session, Session.finish)
    try:
        with session.lock:
            if not session.active:
                raise DeviceInputError("相机会话已结束")
            session.initialize(sdk_factory, p, control, production=production)
            sessions[session.session_id] = session
            session.stack.callback(sessions.pop, session.session_id, None)
        return session
    except BaseException as error:
        errors = scope.devices.close_resource(session.key)
        if errors and isinstance(error, DeviceError):
            error.details["session_cleanup"] = errors
        raise


def close_session(scope: Invocation, s: Session) -> None:
    """检查作用域返回的关闭错误，失败时拒绝报告成功。"""
    errors = scope.devices.close_resource(s.key)
    if errors:
        raise DeviceFault("MVS 会话回收失败", details={"errors": errors})


@contextmanager
def consume(scope: Invocation, ref: dict, *, closing: bool):
    """核对所有权和顺序，拒绝重放、并发、跨运行与已失效引用。"""
    if (
        not isinstance(ref, dict)
        or not isinstance(ref.get("session_id"), str)
        or type(ref.get("sequence")) is not int
    ):
        raise DeviceInputError("需要有效的 MVS 会话连线")
    session = index(scope).get(ref["session_id"])
    if session is None:
        raise DeviceInputError("MVS 会话不属于本次运行或已关闭")
    if not session.lock.acquire(blocking=False):
        raise DeviceBusy("MVS 会话正被其他节点占用")
    failure = None
    try:
        if not session.active or session.reference() != ref:
            raise DeviceInputError("MVS 会话引用已失效或重复使用")
        try:
            session.check_connection()
            yield session
            session.check_connection()
            session.sequence += 1
            session.active = not closing
        except BaseException as exc:
            failure = exc
            session.active = False
            raise
    finally:
        session.lock.release()
        # 不在会话锁内获取作用域清理锁，避免和全图回收互相等待。
        if failure is not None:
            errors = scope.devices.close_resource(session.key)
            if errors and isinstance(failure, DeviceError):
                failure.details["session_cleanup"] = errors
    if closing:
        close_session(scope, session)
