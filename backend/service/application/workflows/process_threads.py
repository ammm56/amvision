"""Workflow 子进程内部数值库线程配置。"""

from __future__ import annotations

import importlib.abc
import importlib.util
import os
import sys

from threadpoolctl import threadpool_limits


_blas_thread_limit: threadpool_limits | None = None
_cv2_thread_limit: int | None = None
_cv2_finder_installed = False


class _PostExecLoader:
    """包装模块加载器，在 cv2 首次按需导入完成后立即应用线程上限。"""

    def __init__(self, wrapped, callback) -> None:
        self._wrapped = wrapped
        self._callback = callback

    def create_module(self, spec):
        create = getattr(self._wrapped, "create_module", None)
        return create(spec) if callable(create) else None

    def exec_module(self, module) -> None:
        self._wrapped.exec_module(module)
        self._callback(module)

    def __getattr__(self, name: str):
        return getattr(self._wrapped, name)


class _Cv2ThreadLimitFinder(importlib.abc.MetaPathFinder):
    """拦截首次按需导入 cv2 的时机以设置线程数，避免纯逻辑/PLC/设备宿主子进程启动期加载 OpenCV。"""

    def __init__(self) -> None:
        self._in_hook = False

    def find_spec(self, fullname: str, path=None, target=None):
        if fullname != "cv2" or self._in_hook:
            return None
        self._in_hook = True
        try:
            spec = importlib.util.find_spec(fullname)
        finally:
            self._in_hook = False
        if spec is None or spec.loader is None:
            return None
        if not hasattr(spec.loader, "exec_module"):
            return spec

        def _apply(module) -> None:
            limit = _cv2_thread_limit
            if limit is not None and hasattr(module, "setNumThreads"):
                try:
                    module.setNumThreads(limit)
                except Exception:  # noqa: BLE001
                    pass

        spec.loader = _PostExecLoader(spec.loader, _apply)
        return spec


def _install_cv2_thread_limit_hook() -> None:
    """登记一次性按需导入钩子，仅在实际导入 cv2 时生效。"""

    global _cv2_finder_installed
    if _cv2_finder_installed:
        return
    sys.meta_path.insert(0, _Cv2ThreadLimitFinder())
    _cv2_finder_installed = True


def configure_workflow_process_threads(operator_thread_count: int) -> None:
    """在 Workflow/设备宿主子进程启动时配置 BLAS 与按需导入的 OpenCV 线程数。"""

    global _blas_thread_limit, _cv2_thread_limit
    thread_count = max(1, int(operator_thread_count))
    os.environ["OMP_NUM_THREADS"] = str(thread_count)
    os.environ["MKL_NUM_THREADS"] = str(thread_count)
    os.environ["OPENBLAS_NUM_THREADS"] = str(thread_count)
    os.environ["NUMEXPR_NUM_THREADS"] = str(thread_count)
    os.environ["OPENCV_FOR_THREADS_NUM"] = str(thread_count)
    # spawn 导入 target 的依赖时可能已加载 NumPy；环境变量只约束后续加载的库。
    # 在进程入口设置常驻限制，不在并发节点中进入/退出临时线程上下文。
    _blas_thread_limit = threadpool_limits(limits=thread_count, user_api="blas")
    _cv2_thread_limit = thread_count
    loaded_cv2 = sys.modules.get("cv2")
    if loaded_cv2 is not None and hasattr(loaded_cv2, "setNumThreads"):
        try:
            loaded_cv2.setNumThreads(thread_count)
        except Exception:  # noqa: BLE001
            pass
    else:
        _install_cv2_thread_limit_hook()
