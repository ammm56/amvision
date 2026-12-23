"""Node SDK v1 的宿主操作和应用模式显示声明，离线构建时无需导入后端。"""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Display:
    """一个输出端口的渲染方式。数据由节点输出，事件由工作台受控扩展发送。"""

    renderer: str
    output: str = "body"

    def metadata(self) -> dict:
        """生成目录声明。具体渲染器由宿主或受信任工作台扩展提供。"""
        if not self.renderer.strip() or not self.output.strip():
            raise ValueError("显示类型和输出端口不能为空")
        return {"display_v1": {"renderer": self.renderer, "output": self.output}}


def bind_operations(registrar, bindings: Mapping[str, str]) -> None:
    """按目录中固定的能力绑定节点。旧宿主应在登记时报告不支持。"""
    if registrar.register_operation is None:
        raise ValueError("宿主不支持 operation_v1")
    for node_id, operation in bindings.items():
        registrar.register_operation(node_id, operation)
