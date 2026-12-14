"""以有界并发启动 Worker Profile；进程所有权始终由调用方登记。"""

from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from threading import Event
from typing import TypeVar

ProfileT = TypeVar("ProfileT")
WorkerT = TypeVar("WorkerT")


def start_worker_profiles(
    profiles: Iterable[ProfileT],
    *,
    launch: Callable[[ProfileT], WorkerT],
    wait_ready: Callable[[WorkerT, Event], None],
    check_shutdown: Callable[[], None],
    parallelism: int = 2,
) -> None:
    """按 parallelism 限制同时初始化的 Profile 数。主线程创建进程并登记，等待线程只检查就绪。"""

    queued = iter(profiles)
    pending: set[Future[None]] = set()
    cancelled = Event()
    with ThreadPoolExecutor(max_workers=parallelism, thread_name_prefix="worker-startup") as pool:
        try:
            def submit_next() -> None:
                """完成一个 Profile 后补位，保持启动配置原有的顺序。"""

                check_shutdown()
                profile = next(queued, None)
                if profile is not None:
                    pending.add(pool.submit(wait_ready, launch(profile), cancelled))

            for _ in range(parallelism):
                submit_next()
            while pending:
                check_shutdown()
                completed, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                for future in completed:
                    future.result()
                for _ in completed:
                    submit_next()
        finally:
            cancelled.set()
