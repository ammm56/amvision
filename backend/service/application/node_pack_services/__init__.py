"""节点包后台服务与工作流共用的资源协调入口。"""

from pathlib import Path
from threading import RLock

from backend.service.application.errors import ResourceConflictError

from .controller import Controller
from .records import Registry, load
from .resources import resource_usage

__all__ = ["affected_services", "disable_services", "resource_usage", "start_services", "stop_services"]

_controllers: dict[Path, Controller] = {}
_lock = RLock()


def affected_services(root: Path, affected: set[str], visible_project_ids: tuple[str, ...]) -> dict:
    """检查所有项目的运行意图和未决占用，只向可见项目返回实例标识。"""
    path = root.resolve() / ".amvision-node-packs" / "services" / "instances.json"
    records = load(path, Registry)
    busy = False
    visible = []
    if records:
        for item in records.instances.values():
            status = item.status
            if status.pack_id not in affected and not affected.intersection(item.digests):
                continue
            if status.desired or item.group_id or status.state in {"unconfirmed", "stopping"}:
                busy = True
            if not visible_project_ids or status.project_id in visible_project_ids:
                visible.append(status.model_dump(include={
                    "project_id", "instance_id", "service_id", "name", "state", "desired",
                }))
    return {"busy": busy, "visible": sorted(visible, key=lambda item: item["instance_id"])}


def start_services(app) -> None:
    """只在装配受管根目录的宿主启动控制者。"""
    from backend.service.api.rest.v2.pack_services import HostPlatform

    root = getattr(app.state, "node_pack_root", None)
    if root is None:
        return
    with _lock:
        root = Path(root).resolve()
        if root in _controllers:
            raise ResourceConflictError("节点包服务已有控制者")
        controller = Controller(root, HostPlatform(app))
        _controllers[root] = controller
        app.state.node_pack_services = controller
        controller.thread.start()


def stop_services(app) -> None:
    """关机等待本宿主负责的服务退出。"""
    with _lock:
        controller = getattr(app.state, "node_pack_services", None)
        if controller is not None:
            controller.close()
            _controllers.pop(controller.root, None)
            app.state.node_pack_services = None


def disable_services(root: Path, pack_id: str) -> None:
    """后端停用或卸载前撤销服务意图，其他控制者未完成交接时拒绝提交。"""
    with _lock:
        root = root.resolve()
        controller = _controllers.get(root)
        if controller is not None:
            controller.drain(pack_id)
        elif (root / ".amvision-node-packs" / "services" / "instances.json").exists():
            # 离线管理只核对旧组和撤销意图，不启动任何进程。
            offline = Controller(root, None)
            try:
                offline.drain(pack_id)
            finally:
                offline.owner.close()
