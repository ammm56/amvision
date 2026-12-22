"""运行时 launcher 共用辅助。"""

from __future__ import annotations

import json
import contextlib
import os
import subprocess
import sys
import time
from collections import deque
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from threading import Lock, Thread
from typing import BinaryIO, Callable, Mapping, Sequence


WINDOWS_SYSTEM_CONFIGURATION_REQUIRED_EXIT_CODE = 78


@contextlib.contextmanager
def full_state_guard(state_file: Path):
    """串行化 full 状态写入和条件清理；state_file 为同一安装的状态路径。"""

    state_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_file.with_suffix(".lock")
    with lock_path.open("a+b") as handle:
        if lock_path.stat().st_size == 0:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + 10
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待 full 状态文件锁超时") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def write_full_json(path: Path, payload: Mapping[str, object]) -> None:
    """原子写入 full 状态对象；调用方负责持有对应 state guard。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _retry_full_state_file_operation(lambda: temporary.replace(path))
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()


def _retry_full_state_file_operation(operation: Callable[[], object]) -> None:
    """Windows 状态读取者短暂占用文件时限时重试；永久错误仍向调用方报告。"""

    deadline = time.monotonic() + 5.0
    while True:
        try:
            operation()
            return
        except PermissionError as error:
            if getattr(error, "winerror", None) not in {5, 32, 33} or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def clear_full_state(state_file: Path, root_identity: object) -> None:
    """仅清理预期 root 的记录；故障摘要保留用于退出后诊断。"""

    paths = (state_file, state_file.with_name(f"{state_file.stem}.shutdown-request.json"), state_file.with_name("launcher-status.json"))
    with full_state_guard(state_file):
        for path in paths:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                continue
            if payload.get("root_process") == root_identity and payload.get("state") != "failed":
                _retry_full_state_file_operation(lambda: path.unlink(missing_ok=True))


class DailyAppendLogCapture:
    """把子进程输出按本地日期追加到独立日志文件。"""

    def __init__(
        self,
        *,
        logs_dir: Path,
        component_name: str,
        clock: Callable[[], datetime] = datetime.now,
        tail_capacity_bytes: int = 64 * 1024,
    ) -> None:
        """初始化按日日志捕获器。"""

        self.logs_dir = logs_dir
        self.component_name = _normalize_log_component_name(component_name)
        self.clock = clock
        self.tail_capacity_bytes = max(4096, tail_capacity_bytes)
        self._stream: BinaryIO | None = None
        self._thread: Thread | None = None
        self._error: BaseException | None = None
        self._lock = Lock()
        self._tail_chunks: deque[bytes] = deque()
        self._tail_size = 0
        self._current_log_path: Path | None = None
        self._current_log_file: BinaryIO | None = None
        self._closing = False

    @property
    def log_pattern(self) -> str:
        """返回用于状态文件展示的日志文件名模式。"""

        return f"{self.component_name}-YYYYMMDD.log"

    @property
    def current_log_path(self) -> Path:
        """返回当前本地日期对应的日志文件路径。"""

        with self._lock:
            current = self._current_log_path
        return current or self._resolve_log_path(self.clock())

    def start(self, stream: BinaryIO) -> None:
        """接管子进程 stdout pipe 并启动复制线程。"""

        if self._thread is not None:
            raise RuntimeError("按日日志捕获线程已经启动")
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        initial_path = self._resolve_log_path(self.clock())
        initial_path.touch(exist_ok=True)
        with self._lock:
            self._stream = stream
            self._current_log_path = initial_path
            self._error = None
            self._closing = False
        self._thread = Thread(
            target=self._run,
            name=f"daily-log-capture-{self.component_name}",
            daemon=True,
        )
        self._thread.start()

    def append(self, payload: bytes, *, now: datetime | None = None) -> Path:
        """把一段输出追加到其产生日期对应的日志文件。"""

        if not payload:
            return self.current_log_path
        log_path = self._resolve_log_path(now or self.clock())
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if self._current_log_file is None or self._current_log_path != log_path:
                if self._current_log_file is not None:
                    self._current_log_file.close()
                self._current_log_file = log_path.open("ab")
            self._current_log_path = log_path
            self._current_log_file.write(payload)
            self._current_log_file.flush()
            self._tail_chunks.append(payload)
            self._tail_size += len(payload)
            while self._tail_chunks and self._tail_size > self.tail_capacity_bytes:
                removed = self._tail_chunks.popleft()
                self._tail_size -= len(removed)
        return log_path

    def tail_text(self) -> str:
        """返回仅包含当前捕获进程输出的内存日志尾部。"""

        with self._lock:
            payload = b"".join(self._tail_chunks)
        return payload[-self.tail_capacity_bytes :].decode("utf-8", errors="replace")

    def assert_healthy(self) -> None:
        """日志复制线程异常时让 Supervisor 明确失败。"""

        with self._lock:
            error = self._error
        if error is not None:
            raise RuntimeError(f"组件日志写入失败: {self.component_name}") from error

    def close(self, *, timeout_seconds: float = 5.0) -> None:
        """关闭 pipe 并等待日志复制线程结束。"""

        with self._lock:
            self._closing = True
            stream = self._stream
            self._stream = None
        if stream is not None:
            stream.close()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=max(0.0, timeout_seconds))
            self._thread = None
        with self._lock:
            log_file = self._current_log_file
            self._current_log_file = None
        if log_file is not None:
            log_file.close()

    def _run(self) -> None:
        """持续把 stdout pipe 复制到按日日志。"""

        try:
            while True:
                with self._lock:
                    stream = self._stream
                if stream is None:
                    return
                read_chunk = getattr(stream, "read1", stream.read)
                payload = read_chunk(64 * 1024)
                if not payload:
                    return
                self.append(payload)
        except BaseException as error:  # noqa: BLE001 - 必须由 Supervisor 感知
            with self._lock:
                if not self._closing:
                    self._error = error

    def _resolve_log_path(self, now: datetime) -> Path:
        """按本地日期解析当前组件日志路径。"""

        return self.logs_dir / f"{self.component_name}-{now.strftime('%Y%m%d')}.log"


def build_daily_log_path(
    logs_dir: Path,
    component_name: str,
    *,
    now: datetime | None = None,
) -> Path:
    """构造一次性命令当前日期对应的 append 日志路径。"""

    component = _normalize_log_component_name(component_name)
    return logs_dir / f"{component}-{(now or datetime.now()).strftime('%Y%m%d')}.log"


def read_process_identity(pid: int) -> dict[str, object]:
    """读取用于防止 PID 复用误操作的完整进程身份。"""

    import psutil
    from backend.runtime.processes.birth_identity import read_process_birth_identity

    process = psutil.Process(pid)
    return {
        "pid": pid,
        "create_time": process.create_time(),
        "birth_identity": read_process_birth_identity(pid),
        "executable": process.exe(),
        "working_directory": process.cwd(),
        "command_line": process.cmdline(),
    }


def process_identity_matches(identity: Mapping[str, object]) -> bool:
    """确认当前 PID 仍对应状态文件记录的同一个进程。"""

    import psutil

    pid = identity.get("pid")
    birth_identity = identity.get("birth_identity")
    executable = identity.get("executable")
    working_directory = identity.get("working_directory")
    command_line = identity.get("command_line")
    if (
        not isinstance(pid, int)
        or not isinstance(birth_identity, str)
        or not isinstance(executable, str)
        or not isinstance(working_directory, str)
        or not isinstance(command_line, list)
        or any(not isinstance(item, str) for item in command_line)
    ):
        return False
    try:
        current = read_process_identity(pid)
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return False
    return (
        current["birth_identity"] == birth_identity
        and _same_runtime_path(str(current["executable"]), executable)
        and _same_runtime_path(str(current["working_directory"]), working_directory)
        and current["command_line"] == command_line
    )


def _normalize_log_component_name(component_name: str) -> str:
    """把组件名称规范成稳定安全的日志文件名前缀。"""

    normalized = "".join(
        char.lower() if char.isalnum() else "-" for char in component_name.strip()
    )
    return "-".join(part for part in normalized.split("-") if part) or "component"


def _same_runtime_path(left: str, right: str) -> bool:
    """按当前平台路径大小写规则比较两个进程路径。"""

    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(
        os.path.abspath(right)
    )


def resolve_app_root(
    *,
    script_file: Path,
    explicit_app_root: str | None = None,
) -> Path:
    """解析当前 launcher 对应的应用根目录。"""

    if explicit_app_root is not None and explicit_app_root.strip():
        return Path(explicit_app_root).resolve()

    resolved_script_file = script_file.resolve()
    for candidate in (resolved_script_file.parent, *resolved_script_file.parents):
        if (candidate / "backend").is_dir() and (candidate / "config").is_dir():
            return candidate
        if (candidate / "app" / "backend").is_dir() and (candidate / "config").is_dir():
            return candidate
    raise FileNotFoundError("无法从当前 launcher 位置解析应用根目录")


def resolve_code_root(app_root: Path) -> Path:
    """解析当前应用可导入 backend 包的代码根目录。"""

    if (app_root / "backend").is_dir():
        return app_root
    bundled_code_root = app_root / "app"
    if (bundled_code_root / "backend").is_dir():
        return bundled_code_root
    raise FileNotFoundError(f"未找到 backend 代码目录: {app_root}")


def resolve_path(app_root: Path, path_value: str) -> Path:
    """把相对或绝对路径解析成绝对路径。"""

    candidate = Path(path_value)
    if candidate.is_absolute():
        return candidate.resolve()
    return (app_root / candidate).resolve()


def ensure_windows_long_paths_enabled(
    *,
    app_root: Path,
    python_executable: str | None = None,
) -> bool:
    """在 Windows 发行包首次启动时检查并提权启用长路径。"""

    if os.name != "nt" or not (app_root / "manifests" / "release-profiles").is_dir():
        return True
    import winreg

    registry_path = r"SYSTEM\CurrentControlSet\Control\FileSystem"
    access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            registry_path,
            0,
            access,
        ) as registry_key:
            value, value_type = winreg.QueryValueEx(registry_key, "LongPathsEnabled")
        if value_type == winreg.REG_DWORD and int(value) == 1:
            return True
    except FileNotFoundError:
        pass

    script_candidates = (
        app_root / "launchers" / "enable_windows_long_paths.py",
        app_root / "runtimes" / "launchers" / "enable_windows_long_paths.py",
    )
    script_path = next((path for path in script_candidates if path.is_file()), None)
    if script_path is None:
        raise FileNotFoundError("发行包缺少 enable_windows_long_paths.py")
    resolved_python = python_executable or str(app_root / "python" / "python.exe")
    completed = subprocess.run(
        [resolved_python, str(script_path)],
        cwd=str(app_root),
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError("Windows 长路径启用失败或 UAC 授权被取消")
    print("Windows 长路径已启用；请重新启动 amvision 使系统策略对所有进程生效。")
    return False


def load_json_file(app_root: Path, path_value: str) -> dict[str, object]:
    """读取相对应用根目录的 JSON 文件。"""

    file_path = resolve_path(app_root, path_value)
    return json.loads(file_path.read_text(encoding="utf-8"))


def json_env_value(value: object) -> str:
    """把复杂环境变量值序列化为 JSON 字符串。"""

    return json.dumps(value, ensure_ascii=False)


def is_pid_alive(pid: int) -> bool:
    """判断指定 pid 当前是否仍然存活。"""

    if pid <= 0:
        return False
    if os.name == "nt":
        return _is_windows_pid_alive(pid)
    return _is_pid_alive_with_signal_check(pid)


def _is_pid_alive_with_signal_check(pid: int) -> bool:
    """用 `os.kill(pid, 0)` 风格的方式判断进程是否存活。"""

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _is_windows_pid_alive(pid: int) -> bool:
    """在 Windows 下直接查询进程句柄，避免依赖受权限和本地化影响的 tasklist。"""

    import ctypes
    from ctypes import wintypes

    process_query_limited_information = 0x1000
    still_active = 259
    error_access_denied = 5
    error_invalid_parameter = 87

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, wintypes.LPDWORD]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    process_handle = kernel32.OpenProcess(
        process_query_limited_information,
        False,
        pid,
    )
    if not process_handle:
        error_code = ctypes.get_last_error()
        if error_code == error_access_denied:
            return True
        if error_code == error_invalid_parameter:
            return False
        return _is_pid_alive_with_signal_check(pid)

    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(process_handle, ctypes.byref(exit_code)):
            return True
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(process_handle)


def resolve_python_executable(app_root: Path, explicit: str | None = None) -> str:
    """解析显式或当前平台随包解释器；发行目录禁止回退系统 Python。"""
    if explicit is not None:
        candidate = Path(os.path.abspath(explicit))
    elif (app_root / "manifests" / "release-profiles").is_dir():
        paths = (
            [app_root / "python" / "python.exe"] if os.name == "nt"
            else [app_root / "python" / "bin" / name for name in ("python3", "python")]
        )
        candidate = next((path for path in paths if path.is_file()), paths[0])
    else:
        candidate = Path(sys.executable)
    if not candidate.is_file():
        raise FileNotFoundError(f"缺少可用 Python 解释器，禁止回退到系统 Python: {candidate}")
    # POSIX venv 的 executable 常为符号链接；不能 resolve 后丢失 pyvenv.cfg 定位。
    return str(candidate.absolute())


def run_python_module(
    *,
    app_root: Path,
    module_name: str,
    module_args: Sequence[str],
    python_executable: str | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> int:
    """用指定 Python 解释器在目标应用根目录启动模块。"""

    runtime_env = build_python_module_environment(app_root, extra_env=extra_env)

    resolved_python_executable = resolve_python_executable(app_root, python_executable)

    command = [resolved_python_executable, "-m", module_name, *module_args]
    code_root = resolve_code_root(app_root)
    if str(code_root) not in sys.path:
        sys.path.insert(0, str(code_root))
    from backend.runtime.processes.ownership import OwnershipScope
    from backend.runtime.processes.bootstrap import execute_python_entrypoint

    # 同解释器且当前进程已由外层建立完整归属时，launcher 只负责配置，
    # 不再留下第二个等待进程。独立入口或不同解释器仍由 ManagedProcess 建组。
    if (
        os.path.normcase(os.path.abspath(resolved_python_executable))
        == os.path.normcase(os.path.abspath(sys.executable))
        and OwnershipScope.current_process_is_group_root()
    ):
        os.environ.clear()
        os.environ.update(runtime_env)
        os.chdir(app_root)
        for path in reversed(runtime_env.get("PYTHONPATH", "").split(os.pathsep)):
            if path and path not in sys.path:
                sys.path.insert(0, path)
        sys.path.insert(0, str(app_root))
        return execute_python_entrypoint(["-m", module_name, *module_args])

    from backend.runtime.processes.managed_process import ManagedProcess
    process = ManagedProcess(command, python_entrypoint=True, cwd=str(app_root), env=runtime_env)
    try:
        # Windows 的无限 WaitForSingleObject 不唤醒 Python 信号处理；受管子组
        # 又默认忽略 Ctrl+C。限时等待让主线程处理中断，停止仍由既有整组入口负责。
        while True:
            try:
                return process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                continue
    except KeyboardInterrupt:
        # 子进程是否接收控制台信号不影响退出；finally 必须确认完整组已停止。
        return 130
    finally:
        process.stop(grace=5, timeout=15)


def release_python_environment() -> dict[str, str]:
    """在启动解释器前隔离开发机配置，避免把用户包或源码目录加载进子进程。"""
    environment = os.environ.copy()
    for name in tuple(environment):
        if name.startswith("CONDA_") or name in {
            "_CE_CONDA", "_CE_M", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE",
            "PYTHONPYCACHEPREFIX", "VIRTUAL_ENV",
        }:
            environment.pop(name)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def build_python_module_environment(
    app_root: Path,
    *,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """构造 launcher 启动 backend 模块所需的完整环境。"""

    code_root = resolve_code_root(app_root)
    runtime_env = (
        release_python_environment()
        if (app_root / "manifests/release-profiles").is_dir()
        else os.environ.copy()
    )
    _prepare_local_runtime_paths(app_root, runtime_env)
    existing_python_path = runtime_env.get("PYTHONPATH")
    runtime_env["PYTHONPATH"] = (
        str(code_root)
        if not existing_python_path
        else os.pathsep.join((str(code_root), existing_python_path))
    )
    if extra_env is not None:
        runtime_env.update(extra_env)
    return runtime_env


def _prepare_local_runtime_paths(app_root: Path, runtime_env: dict[str, str]) -> None:
    """把发布目录或开发目录中的本地运行时加入子进程环境。"""

    native_lib_dir = app_root / "tools/native/lib"
    if sys.platform == "linux" and native_lib_dir.is_dir():
        _prepend_env_path(runtime_env, "LD_LIBRARY_PATH", str(native_lib_dir.resolve()))

    if os.name == "nt":
        # 清除旧版 cuDNN 和 Toolkit 搜索项，仅影响当前应用的子进程。
        runtime_env["PATH"] = os.pathsep.join(
            part for part in runtime_env.get("PATH", "").split(os.pathsep)
            if part and not _legacy_cuda_path(Path(part.strip('"')))
        )
    cudnn_bin_dir = _resolve_cudnn_bin_dir(app_root)
    if cudnn_bin_dir is not None:
        # Windows 的 PyTorch 自带整套 cuDNN。外部新版的可选子库即便排在
        # PATH 末尾也可能被旧版主库加载。仅向独立 TensorRT 工具传递该路径。
        if os.name == "nt":
            runtime_env["PATH"] = os.pathsep.join(
                part for part in runtime_env.get("PATH", "").split(os.pathsep)
                if part and Path(part.strip('"')) != cudnn_bin_dir
            )
        else:
            _prepend_env_path(runtime_env, "PATH", str(cudnn_bin_dir))
        runtime_env["AMVISION_CUDNN_BIN_DIR"] = str(cudnn_bin_dir)
        runtime_env["AMVISION_CUDNN_ROOT_DIR"] = str(_resolve_cudnn_root_dir(cudnn_bin_dir))
        if cudnn_bin_dir.name.lower() == "x64":
            runtime_env["AMVISION_CUDNN_CUDA_VERSION"] = cudnn_bin_dir.parent.name

    tensorrt_bin_dir = _resolve_tensorrt_bin_dir(app_root)
    if tensorrt_bin_dir is not None:
        _prepend_env_path(runtime_env, "PATH", str(tensorrt_bin_dir))
        runtime_env["AMVISION_TENSORRT_BIN_DIR"] = str(tensorrt_bin_dir)
        runtime_env["AMVISION_TENSORRT_ROOT_DIR"] = str(tensorrt_bin_dir.parent)


def _legacy_cuda_path(path: Path) -> bool:
    """识别历史 Toolkit 和 cuDNN 的版本目录，避免探测系统 PATH 上的网络盘。"""
    parts = [part.lower() for part in path.parts]
    return any(
        (parent == "cuda" and child.startswith("v12."))
        or (parent == "bin" and child.startswith("12.") and "cudnn" in str(path).lower())
        for parent, child in pairwise(parts)
    )


def _resolve_tensorrt_bin_dir(app_root: Path) -> Path | None:
    """解析当前应用根目录下的 TensorRT bin 目录。"""

    candidates = [
        app_root / "tools" / "tensorrt" / "bin",
        app_root / "runtimes" / "tensorrt_bin" / "bin",
        app_root / "runtimes" / "third_party" / "tensorrt" / "bin",
    ]
    code_root = resolve_code_root(app_root)
    candidates.extend(
        [
            code_root / "runtimes" / "tensorrt_bin" / "bin",
            code_root / "runtimes" / "third_party" / "tensorrt" / "bin",
        ]
    )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate.resolve()
    return None


def _resolve_cudnn_bin_dir(app_root: Path) -> Path | None:
    """解析当前应用根目录下的 cuDNN DLL 目录。"""

    version = os.getenv("AMVISION_CUDNN_CUDA_VERSION", "13.2")
    candidates: list[Path] = []
    env_bin_dir = os.getenv("AMVISION_CUDNN_BIN_DIR")
    if env_bin_dir and not Path(env_bin_dir).parent.name.startswith("12."):
        candidates.append(Path(env_bin_dir))

    env_root_dir = os.getenv("AMVISION_CUDNN_ROOT_DIR")
    if env_root_dir:
        candidates.extend(
            _build_cudnn_root_candidates(Path(env_root_dir), version=version)
        )

    code_root = resolve_code_root(app_root)
    for root_dir in (
        app_root / "tools" / "cudnn",
        app_root / "runtimes" / "cudnn_dll",
        code_root / "runtimes" / "cudnn_dll",
    ):
        candidates.extend(_build_cudnn_root_candidates(root_dir, version=version))

    for candidate in _dedupe_path_candidates(candidates):
        if candidate.is_dir():
            return candidate.resolve()
    return None


def _build_cudnn_root_candidates(root_dir: Path, *, version: str) -> list[Path]:
    """按 CUDA 版本偏好生成 cuDNN DLL 目录候选。"""

    bin_dir = root_dir / "bin"
    if not version.startswith("13.") or not version[3:].isdigit():
        version = "13.2"
    return [bin_dir / version / "x64", bin_dir / "13.2" / "x64"]


def _resolve_cudnn_root_dir(cudnn_bin_dir: Path) -> Path:
    """从 cuDNN DLL 目录反推出 cuDNN 根目录。"""

    if (
        cudnn_bin_dir.name.lower() == "x64"
        and cudnn_bin_dir.parent.parent.name.lower() == "bin"
    ):
        return cudnn_bin_dir.parent.parent.parent
    if cudnn_bin_dir.name.lower() == "bin":
        return cudnn_bin_dir.parent
    return cudnn_bin_dir


def _dedupe_path_candidates(paths: list[Path]) -> list[Path]:
    """按字符串形式去重并保持原始顺序。"""

    seen: set[str] = set()
    result: list[Path] = []
    for path in paths:
        path_key = str(path)
        if path_key in seen:
            continue
        seen.add(path_key)
        result.append(path)
    return result


def _prepend_env_path(runtime_env: dict[str, str], key: str, path_value: str) -> None:
    """把目录加入环境变量前面。"""

    current_value = runtime_env.get(key, "")
    path_parts = [part for part in current_value.split(os.pathsep) if part]
    remaining = [part for part in path_parts if Path(part.strip('"')) != Path(path_value)]
    runtime_env[key] = os.pathsep.join([path_value, *remaining])
