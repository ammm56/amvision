"""受管后台服务作者接口，工厂签名为 factory(context, config)。"""

from typing import Protocol


class ServiceContext(Protocol):
    """当前项目、实例与运行代次，跨代次不得复用。"""

    project_id: str
    instance_id: str
    generation: int

    def cancelled(self) -> bool:
        """停止接收时返回 True。"""
        ...

    def call(self, capability: str, request_id: str, payload: dict) -> dict:
        """按已批准能力提交带稳定业务编号的请求，失败抛 RuntimeError。"""
        ...


class Service(Protocol):
    """受管服务生命周期。"""

    def start(self) -> None:
        """实际绑定监听或打开设备，失败时抛异常。"""
        ...

    def get_health(self) -> bool:
        """仅在资源已取得且可工作时返回 True。"""
        ...

    def stop(self) -> None:
        """停止接收，等待在途操作，确认资源释放。"""
        ...
