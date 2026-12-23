"""Node SDK v1 的宿主操作和应用模式显示声明，离线构建时无需导入后端。"""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Display:
    """声明显示输出与可选的现场控件。

    renderer 指定渲染提示，output 是显示端口。widget 选择声明式控件，
    event_input 是接收独立 SDK 事件的本节点输入端口，不接受目标地址。
    """

    renderer: str
    output: str = "body"
    widget: str = ""
    event_input: str = ""

    def metadata(self) -> dict:
        """生成目录声明。具体渲染器由宿主或受信任工作台扩展提供。"""
        if not self.renderer.strip() or not self.output.strip():
            raise ValueError("显示类型和输出端口不能为空")
        display = {"renderer": self.renderer, "output": self.output}
        if self.widget or self.event_input:
            if self.renderer != "value-preview" or self.widget not in {
                "metric", "indicator", "trend", "button", "number", "text",
            }:
                raise ValueError("无法识别的现场控件声明")
            if bool(self.event_input.strip()) != (self.widget in {"button", "number", "text"}):
                raise ValueError("交互控件需要事件输入端口，显示控件应留空")
            display["widget"] = self.widget
            if self.event_input:
                display["event_input"] = self.event_input.strip()
        return {"display_v1": display}


def bind_operations(registrar, bindings: Mapping[str, str]) -> None:
    """按目录中固定的能力绑定节点。旧宿主应在登记时报告不支持。"""
    if registrar.register_operation is None:
        raise ValueError("宿主不支持 operation_v1")
    for node_id, operation in bindings.items():
        registrar.register_operation(node_id, operation)
