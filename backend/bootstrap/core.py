"""通用 bootstrap 编排抽象。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from threading import RLock
from time import monotonic
from typing import Generic, Protocol, TypeVar


SettingsT = TypeVar("SettingsT")
RuntimeT = TypeVar("RuntimeT")
_phase_output_lock = RLock()


def _write_phase(message: str) -> None:
    """并行启动时保证阶段消息与换行一起写入，供日志逐行解析。"""
    with _phase_output_lock:
        print(message, flush=True)


def report_startup_phase(phase: str, started: float) -> None:
    """按单调时钟记录完成的启动阶段，时间单位为毫秒。"""

    _write_phase(f"startup_phase={phase} elapsed_ms={(monotonic() - started) * 1000:.1f}")


@contextmanager
def startup_phase(phase: str):
    """记录阶段进入、完成或失败，便于定位尚未返回的启动操作。"""

    started = monotonic()
    _write_phase(f"startup_phase_started={phase}")
    try:
        yield
    except BaseException as error:
        # 不输出异常内容，避免把配置值或凭据带入阶段日志；保留原始异常。
        _write_phase(
            f"startup_phase_failed={phase} elapsed_ms={(monotonic() - started) * 1000:.1f} "
            f"error_type={type(error).__name__}"
        )
        raise
    else:
        report_startup_phase(phase, started)


class RuntimeLifecycle:
    """串行化单个服务资源容器的启停；不管理线程、队列或 OS 进程。"""

    def __init__(self) -> None:
        """资源容器关闭后不可复用；失败停止只允许继续清理。"""
        self._lock = RLock()
        self._phase = "new"
        self._drained = False

    @contextmanager
    def starting(self):
        """启动失败也封闭准入，避免复用部分初始化的依赖。"""
        with self._lock:
            if self._phase == "running":
                yield False
                return
            if self._phase != "new":
                raise RuntimeError("运行时已停止或停止未完成，禁止复用资源容器")
            self._phase = "starting"
            try:
                yield True
            except BaseException:
                self._phase = "stop_pending"
                raise
            else:
                self._phase = "running"

    @contextmanager
    def stopping(self, *, final: bool = True):
        """失败保留 stop_pending；只在依赖清理成功后提交阶段。"""
        with self._lock:
            if self._phase == "stopped" or (not final and self._drained):
                yield False
                return
            self._phase = "stopping"
            try:
                yield True
            except BaseException:
                self._phase = "stop_pending"
                raise
            else:
                if not final:
                    self._drained = True
                self._phase = "stopped" if final else "drained"


class BootstrapStep(Protocol[RuntimeT]):
    """描述单个 bootstrap 启动步骤。"""

    def get_step_name(self) -> str:
        """返回当前步骤的稳定名称。

        返回：
        - 当前步骤的稳定名称。
        """

        ...

    def run(self, runtime: RuntimeT) -> None:
        """执行当前步骤。

        参数：
        - runtime：当前启动链使用的运行时资源。
        """

        ...


class BootstrapStepRunner(Generic[RuntimeT]):
    """按固定顺序执行 bootstrap 步骤。"""

    def __init__(self, steps: tuple[BootstrapStep[RuntimeT], ...]) -> None:
        """初始化步骤执行器。

        参数：
        - steps：要按顺序执行的步骤元组。
        """

        self._steps = steps

    def run(self, runtime: RuntimeT) -> None:
        """顺序执行所有 bootstrap 步骤。

        参数：
        - runtime：当前启动链使用的运行时资源。
        """

        for step in self._steps:
            with startup_phase(step.get_step_name()):
                step.run(runtime)


class RuntimeBootstrap(ABC, Generic[SettingsT, RuntimeT]):
    """定义统一的 bootstrap 链模板。"""

    @abstractmethod
    def load_settings(self) -> SettingsT:
        """读取当前启动链所需的统一配置。

        返回：
        - 当前启动链使用的配置对象。
        """

        ...

    @abstractmethod
    def build_runtime(self, settings: SettingsT) -> RuntimeT:
        """根据统一配置构建当前链路的运行时资源。

        参数：
        - settings：当前启动链使用的配置对象。

        返回：
        - 当前启动链绑定的运行时资源。
        """

        ...

    def initialize(self, runtime: RuntimeT) -> None:
        """执行当前 bootstrap 链的步骤集合。

        参数：
        - runtime：当前启动链使用的运行时资源。
        """

        BootstrapStepRunner(self._build_steps()).run(runtime)

    def start_runtime(self, runtime: RuntimeT) -> None:
        """启动当前运行时中的长生命周期资源。

        参数：
        - runtime：当前启动链使用的运行时资源。

        说明：
        - 默认实现不执行任何动作。
        - 如需启动后台线程、任务管理器或其他托管资源，可在子类中覆盖。
        """

        _ = runtime

    def stop_runtime(self, runtime: RuntimeT) -> None:
        """停止当前运行时中的长生命周期资源。

        参数：
        - runtime：当前启动链使用的运行时资源。

        说明：
        - 默认实现不执行任何动作。
        - 如需停止后台线程、释放连接或回收资源，可在子类中覆盖。
        """

        _ = runtime

    def get_step_names(self) -> tuple[str, ...]:
        """返回当前 bootstrap 链的步骤名称。"""

        return tuple(step.get_step_name() for step in self._build_steps())

    @abstractmethod
    def _build_steps(self) -> tuple[BootstrapStep[RuntimeT], ...]:
        """返回当前 bootstrap 链要执行的步骤集合。

        返回：
        - 当前启动链使用的步骤元组。
        """

        ...
