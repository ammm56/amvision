"""每个管理器最多预导入一个空白进程，首次分配后归执行组独占。"""

from contextlib import ExitStack
import logging
import socket
from threading import Lock, Thread
from time import perf_counter

from ..runtime_preview import PreviewDemand
from . import process as worker


def _wait_for_group(receiver, channels, started, ready):
    """只加载通用模块。实例身份、设置、项目管道在分配后才传入。"""
    from backend.nodes.core_catalog import (
        get_core_workflow_node_definitions,
        get_core_workflow_payload_contracts,
    )

    # 提前构造本进程的内建规格。客户包、目录快照、项目权限仍由正式启动路径核验。
    get_core_workflow_node_definitions()
    get_core_workflow_payload_contracts()
    imported = round((perf_counter() - started) * 1000, 3)
    with receiver:
        ready.set()
        try:
            activation = receiver.recv()
        except EOFError:
            return
    activation["runtime_payload"]["reserve_import_ms"] = imported
    worker.run_workflow_runtime_worker_process(**channels, **activation)


class WorkerSlot:
    """一组全新的 IPC 端点，启动后交由现有 handle 回收。"""

    def __init__(self, manager):
        """预留进程与普通进程使用相同的通信通道。"""
        self.context = ctx = manager._context
        self.process = None
        self.sender = None
        self.ready = None
        with ExitStack() as stack:
            self.requests = ctx.Queue()
            stack.callback(self.requests.close)
            self.responses = ctx.Queue()
            stack.callback(self.responses.close)
            self.cancel, self.observed = ctx.Event(), PreviewDemand(ctx)
            self.sockets = socket.socketpair()
            for endpoint in self.sockets:
                stack.callback(endpoint.close)
            self.broker = manager._resolve_local_buffer_broker_event_channel()
            stack.callback(worker.close_local_buffer_broker_channel, self.broker)
            self.gateway = manager._build_published_inference_gateway_channel()
            stack.callback(worker.close_published_inference_gateway_channel, self.gateway)
            self.cleanup = stack.pop_all()

    def channels(self):
        """仅传递 spawn 时必须创建的通道，不绑定设备和节点包。"""
        return dict(request_queue=self.requests, response_queue=self.responses,
                    run_cancellation_event=self.cancel, preview_observed=self.observed,
                    preview_socket=self.sockets[1], local_buffer_broker_event_channel=self.broker,
                    published_inference_gateway_event_channel=self.gateway)

    def start(self):
        """按普通受管进程的归属和启动门规则预导入。"""
        receiver, self.sender = self.context.Pipe(duplex=False)
        with receiver:
            self.ready = self.context.Event()
            process = self.context.Process(
                target=_wait_for_group, args=(receiver, self.channels(), perf_counter(), self.ready),
                name="workflow-recovery-reserve", daemon=False,
            )
            process.start()
            self.process = process
        self.sockets[1].close()

    def activate(self, activation):
        """只分配一次。子进程自行验证当前快照、依赖及身份。"""
        with self.sender:
            self.sender.send(activation)

    def close(self):
        """分配前失败或服务退出，回收未交接的通道和进程组。"""
        if self.sender is not None:
            self.sender.close()
        if self.process is not None:
            self.process.stop_group(timeout=10)
        self.cleanup.close()


class RecoveryReserve:
    """独立组故障恢复共用一个空位，繁忙时仍走正常启动路径。"""

    def __init__(self, manager):
        self.manager = manager
        self.lock = Lock()
        self.slot = None
        self.thread = None

    def prepare(self):
        """后台补充空位，沿用管理器的全局进程创建并发上限。"""
        with self.lock:
            if self.manager._stopping.is_set() or self.slot or (self.thread and self.thread.is_alive()):
                return
            thread = Thread(target=self._fill, name="workflow-prepare-reserve", daemon=True)
            try:
                thread.start()
            except RuntimeError:
                logging.getLogger(__name__).exception("无法创建恢复准备线程")
                return
            self.thread = thread

    def _fill(self):
        """预导入失败不影响已启动的组。"""
        try:
            with ExitStack() as cleanup:
                if not self.manager._spawn_slots.acquire(blocking=False):
                    return
                cleanup.callback(self.manager._spawn_slots.release)
                if self.manager._stopping.is_set():
                    return
                slot = WorkerSlot(self.manager)
                with ExitStack() as pending:
                    pending.callback(slot.close)
                    slot.start()
                    with self.lock:
                        if not self.manager._stopping.is_set():
                            self.slot = slot
                            pending.pop_all()
        except Exception:
            logging.getLogger(__name__).exception("未能预导入恢复进程")

    def take(self):
        """原子取走，禁止两个执行组共用同一个 Worker。"""
        with self.lock:
            if self.slot and self.slot.process.is_alive() and not self.slot.ready.is_set():
                # 空位仍在导入时沿用普通启动，不能阻塞向未读管道写入配置。
                return None
            slot, self.slot = self.slot, None
        if slot and not slot.process.is_alive():
            slot.close()
            return None
        return slot

    def close(self):
        """在管理器关闭准入后等待创建结束并回收空位。"""
        with self.lock:
            thread = self.thread
        if thread:
            thread.join()
        with self.lock:
            slot, self.slot = self.slot, None
        if slot:
            slot.close()
