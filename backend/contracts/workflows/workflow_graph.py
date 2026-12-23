"""工作流节点、payload 规则和流程应用 JSON 规则。"""

from __future__ import annotations

import math
from collections import deque

from backend.contracts.workflows.node_roles import is_image_display
from typing import Literal

from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.version import BACKEND_VERSION


WORKFLOW_PAYLOAD_CONTRACT_FORMAT = "amvision.workflow-payload-contract.v1"
NODE_DEFINITION_FORMAT = "amvision.node-definition.v1"
WORKFLOW_GRAPH_TEMPLATE_FORMAT = "amvision.workflow-graph-template.v1"
FLOW_APPLICATION_FORMAT = "amvision.flow-application.v1"

NODE_IMPLEMENTATION_CORE = "core-node"
NODE_IMPLEMENTATION_CUSTOM = "custom-node"

NODE_RUNTIME_PYTHON_CALLABLE = "python-callable"
NODE_RUNTIME_WORKER_TASK = "worker-task"
NODE_RUNTIME_SERVICE_CALL = "service-call"

NODE_CONCURRENCY_THREAD_SAFE = "thread-safe"
NODE_CONCURRENCY_SERIALIZED = "serialized"
NODE_CONCURRENCY_EXCLUSIVE = "exclusive"
NODE_CONCURRENCY_UNSUPPORTED_IN_PARALLEL = "unsupported-in-parallel"

FLOW_APPLICATION_RUNTIME_PYTHON_JSON = "python-json-workflow"
FLOW_BINDING_DIRECTION_INPUT = "input"
FLOW_BINDING_DIRECTION_OUTPUT = "output"
FLOW_BINDING_KIND_API_REQUEST = "api-request"
FLOW_BINDING_KIND_HTTP_RESPONSE = "http-response"

CPU_CORE_POLICY_NODE = "core.logic.cpu-core-policy"
WORKFLOW_GRAPH_NOTE_MAX_COUNT = 128
WORKFLOW_GRAPH_NOTE_MAX_CONTENT_BYTES = 64 * 1024
WORKFLOW_GRAPH_NOTE_MAX_TOTAL_CONTENT_BYTES = 1024 * 1024
WORKFLOW_GRAPH_NOTE_MIN_WIDTH = 220
WORKFLOW_GRAPH_NOTE_MIN_HEIGHT = 120
WORKFLOW_GRAPH_NOTE_MAX_WIDTH = 1600
WORKFLOW_GRAPH_NOTE_MAX_HEIGHT = 1200


class WorkflowCpuCorePolicy(BaseModel):
    """App 的 CPU 核心声明；不指定时保留操作系统的调度策略。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    core_type: Literal["auto", "performance", "efficiency", "low-power-efficiency"] = Field(
        default="auto", title="CPU 核心类型",
        description="在预览和发布执行前应用。指定的核心不可用时拒绝执行。",
        json_schema_extra={"x-amvision-ui": {"enum_labels": {
            "auto": "自动（系统调度）", "performance": "性能核（P-core）",
            "efficiency": "能效核（E-core）", "low-power-efficiency": "低功耗能效核（LP E-core）",
        }}},
    )


def _require_stripped_text(value: str, field_name: str) -> str:
    """校验字符串字段非空且去除两端空白后仍然有效。

    参数：
    - value：待校验的字符串值。
    - field_name：字段名称。

    返回：
    - str：去除两端空白后的结果。
    """

    normalized_value = value.strip()
    if not normalized_value:
        raise ValueError(f"{field_name} 不能为空")
    return normalized_value


def _ensure_unique_names(names: tuple[str, ...], context: str) -> None:
    """校验给定名称集合中不存在重复值。

    参数：
    - names：待校验的名称列表。
    - context：当前名称集合所属上下文。
    """

    seen: set[str] = set()
    duplicated_names: set[str] = set()
    for name in names:
        if name in seen:
            duplicated_names.add(name)
        else:
            seen.add(name)
    if duplicated_names:
        duplicates_text = ", ".join(sorted(duplicated_names))
        raise ValueError(f"{context} 存在重复名称: {duplicates_text}")


def _build_port_index(
    *,
    ports: tuple[NodePortDefinition, ...],
    direction: str,
    node_type_id: str,
) -> dict[str, NodePortDefinition]:
    """把节点端口列表转换为按端口名索引的字典。

    参数：
    - ports：端口列表。
    - direction：端口方向，通常为 input 或 output。
    - node_type_id：当前节点类型 id。

    返回：
    - dict[str, NodePortDefinition]：按端口名建立的索引。
    """

    _ensure_unique_names(tuple(port.name for port in ports), f"节点 {node_type_id} 的 {direction} 端口")
    return {port.name: port for port in ports}


class WorkflowPayloadContract(BaseModel):
    """描述节点之间传递的一类稳定 payload 规则。

    字段：
    - format_id：当前 payload 规则的 JSON 格式版本。
    - payload_type_id：稳定 payload 类型 id。
    - display_name：显示名称。
    - transport_kind：传输方式，例如 inline-json、artifact-ref 或 hybrid。
    - json_schema：当前 payload 的 JSON schema 摘要。
    - artifact_kinds：当前 payload 依赖或产生的 artifact 类型列表。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    format_id: Literal[WORKFLOW_PAYLOAD_CONTRACT_FORMAT] = WORKFLOW_PAYLOAD_CONTRACT_FORMAT
    payload_type_id: str
    display_name: str
    transport_kind: str
    json_schema: dict[str, object] = Field(default_factory=dict)
    artifact_kinds: tuple[str, ...] = ()
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_contract(self) -> WorkflowPayloadContract:
        """校验 payload 规则的关键字段。"""

        _require_stripped_text(self.payload_type_id, "payload_type_id")
        _require_stripped_text(self.display_name, "display_name")
        _require_stripped_text(self.transport_kind, "transport_kind")
        return self


class NodePortDefinition(BaseModel):
    """描述 NodeDefinition 中的单个输入或输出端口。

    字段：
    - name：端口稳定名称。
    - display_name：前端显示名称。
    - payload_type_id：端口传输的 payload 类型 id。
    - description：端口说明。
    - required：当前端口是否必填。
    - multiple：当前端口是否允许多个上游输入。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    display_name: str
    payload_type_id: str
    description: str = ""
    required: bool = True
    multiple: bool = False
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_port(self) -> NodePortDefinition:
        """校验端口定义字段。"""

        _require_stripped_text(self.name, "name")
        _require_stripped_text(self.display_name, "display_name")
        _require_stripped_text(self.payload_type_id, "payload_type_id")
        return self


class NodeParameterInputBinding(BaseModel):
    """把节点参数显式绑定到一个可选的 ``value.v1`` 输入端口。

    字段：
    - parameter_name：``parameter_schema.properties`` 中的参数名称。
    - input_port_name：为当前参数提供运行时覆盖值的输入端口名称。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    parameter_name: str
    input_port_name: str

    @model_validator(mode="after")
    def validate_binding(self) -> NodeParameterInputBinding:
        """校验绑定名称非空且不包含两端空白。"""

        parameter_name = _require_stripped_text(
            self.parameter_name,
            "parameter_name",
        )
        input_port_name = _require_stripped_text(
            self.input_port_name,
            "input_port_name",
        )
        if parameter_name != self.parameter_name:
            raise ValueError("parameter_name 不能包含两端空白")
        if input_port_name != self.input_port_name:
            raise ValueError("input_port_name 不能包含两端空白")
        return self


class NodeParameterUiGroup(BaseModel):
    """描述节点参数编辑器中的一个稳定分组。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    display_name: str
    description: str = ""
    order: int = 0

    @model_validator(mode="after")
    def validate_group(self) -> NodeParameterUiGroup:
        """校验参数分组定义。"""

        _require_stripped_text(self.group_id, "group_id")
        _require_stripped_text(self.display_name, "display_name")
        return self


class NodeParameterUiEnumOption(BaseModel):
    """描述节点参数枚举值在编辑器中的展示文本。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: object | None = None
    label: str

    @model_validator(mode="after")
    def validate_option(self) -> NodeParameterUiEnumOption:
        """校验枚举选项展示定义。"""

        _require_stripped_text(self.label, "label")
        return self


class NodeParameterUiField(BaseModel):
    """描述节点参数在编辑器中的稳定渲染约束。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    parameter_name: str
    display_name: str
    description: str = ""
    group_id: str = "default"
    order: int = 0
    required: bool = False
    hidden: bool = False
    readonly: bool = False
    default_value: object | None = None
    enum_options: tuple[NodeParameterUiEnumOption, ...] = ()
    widget: Literal["auto", "color-map"] = "auto"
    json_schema: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_field(self) -> NodeParameterUiField:
        """校验参数渲染约束字段。"""

        _require_stripped_text(self.parameter_name, "parameter_name")
        _require_stripped_text(self.display_name, "display_name")
        _require_stripped_text(self.group_id, "group_id")
        return self


class NodeParameterUiSchema(BaseModel):
    """描述节点参数编辑器可以直接消费的稳定 UI 规则。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    groups: tuple[NodeParameterUiGroup, ...] = ()
    fields: tuple[NodeParameterUiField, ...] = ()

    @model_validator(mode="after")
    def validate_schema(self) -> NodeParameterUiSchema:
        """校验参数 UI 规则内部唯一性。"""

        _ensure_unique_names(tuple(item.group_id for item in self.groups), "节点参数分组")
        _ensure_unique_names(tuple(item.parameter_name for item in self.fields), "节点参数字段")
        return self


class NodeDefinition(BaseModel):
    """描述一个可注册到节点目录中的稳定节点定义。

    字段：
    - format_id：当前 NodeDefinition 的 JSON 格式版本。
    - node_type_id：稳定节点类型 id。
    - display_name：节点显示名称。
    - category：节点分类。Core 与 OpenCV 使用 namespace、一级分类、二级分类三段 key，
      例如 core.model.inference、opencv.image.color。
    - description：节点职责说明。
    - implementation_kind：实现来源，支持 core-node 或 custom-node。
    - runtime_kind：运行方式，支持 python-callable、worker-task 或 service-call。
    - version：当前单节点实现版本；与整包 node_pack_version 分开管理。
    - concurrency_policy：节点进入 Parallel 分支时的线程安全策略。
    - input_ports：输入端口列表。
    - output_ports：输出端口列表。
    - parameter_schema：参数 schema。
    - parameter_input_bindings：允许 ``value.v1`` 输入在运行时覆盖参数的显式绑定。
    - parameter_ui_schema：参数编辑器稳定 UI 规则。
    - capability_tags：能力标签列表。
    - runtime_requirements：运行依赖，例如 opencv-python、numpy 或特定 worker profile。
    - node_pack_id：当节点来自节点包时，对应节点包 id。
    - node_pack_version：当节点来自节点包时，对应节点包版本。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    format_id: Literal[NODE_DEFINITION_FORMAT] = NODE_DEFINITION_FORMAT
    node_type_id: str
    display_name: str
    category: str
    description: str = ""
    implementation_kind: Literal[NODE_IMPLEMENTATION_CORE, NODE_IMPLEMENTATION_CUSTOM]
    runtime_kind: Literal[
        NODE_RUNTIME_PYTHON_CALLABLE,
        NODE_RUNTIME_WORKER_TASK,
        NODE_RUNTIME_SERVICE_CALL,
    ]
    version: str = BACKEND_VERSION
    concurrency_policy: Literal[
        "thread-safe",
        "serialized",
        "exclusive",
        "unsupported-in-parallel",
    ] = NODE_CONCURRENCY_SERIALIZED
    input_ports: tuple[NodePortDefinition, ...] = ()
    output_ports: tuple[NodePortDefinition, ...] = ()
    parameter_schema: dict[str, object] = Field(default_factory=dict)
    parameter_input_bindings: tuple[NodeParameterInputBinding, ...] = Field(
        default=(),
        exclude_if=lambda value: not value,
    )
    parameter_ui_schema: NodeParameterUiSchema | None = None
    capability_tags: tuple[str, ...] = ()
    runtime_requirements: dict[str, object] = Field(default_factory=dict)
    node_pack_id: str | None = None
    node_pack_version: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def require_explicit_custom_node_version(cls, value: object) -> object:
        """要求 custom node 在目录源中显式声明单节点实现版本。"""

        if (
            isinstance(value, dict)
            and value.get("implementation_kind") == NODE_IMPLEMENTATION_CUSTOM
            and "version" not in value
        ):
            raise ValueError("custom-node 必须显式声明 version")
        return value

    @model_validator(mode="after")
    def validate_definition(self) -> NodeDefinition:
        """校验节点定义字段和节点包边界。"""

        _require_stripped_text(self.node_type_id, "node_type_id")
        _require_stripped_text(self.display_name, "display_name")
        normalized_version = _require_stripped_text(self.version, "version")
        try:
            Version(normalized_version)
        except InvalidVersion as exc:
            raise ValueError("version 不是有效的节点版本") from exc
        normalized_category = _require_stripped_text(self.category, "category")
        if "/" in normalized_category:
            raise ValueError("category 不能包含 /，分类层级统一使用 . 分隔")
        input_port_index = _build_port_index(
            ports=self.input_ports,
            direction="input",
            node_type_id=self.node_type_id,
        )
        _build_port_index(
            ports=self.output_ports,
            direction="output",
            node_type_id=self.node_type_id,
        )
        self._validate_parameter_input_bindings(input_port_index=input_port_index)
        if self.implementation_kind == NODE_IMPLEMENTATION_CUSTOM:
            if self.node_pack_id is None or self.node_pack_version is None:
                raise ValueError("custom-node 必须声明 node_pack_id 和 node_pack_version")
            _require_stripped_text(self.node_pack_id, "node_pack_id")
            normalized_pack_version = _require_stripped_text(
                self.node_pack_version,
                "node_pack_version",
            )
            try:
                Version(normalized_pack_version)
            except InvalidVersion as exc:
                raise ValueError("node_pack_version 不是有效的版本") from exc
        if self.implementation_kind == NODE_IMPLEMENTATION_CORE:
            if self.node_pack_id is not None or self.node_pack_version is not None:
                raise ValueError("core-node 不能声明 node_pack_id 或 node_pack_version")
        return self

    def _validate_parameter_input_bindings(
        self,
        *,
        input_port_index: dict[str, NodePortDefinition],
    ) -> None:
        """校验动态参数绑定只引用明确的参数和可选 ``value.v1`` 端口。"""

        if not self.parameter_input_bindings:
            return
        raw_properties = self.parameter_schema.get("properties")
        if not isinstance(raw_properties, dict):
            raise ValueError(
                f"节点 {self.node_type_id} 声明 parameter_input_bindings 时 "
                "parameter_schema.properties 必须是对象"
            )
        parameter_names = tuple(
            binding.parameter_name for binding in self.parameter_input_bindings
        )
        input_port_names = tuple(
            binding.input_port_name for binding in self.parameter_input_bindings
        )
        _ensure_unique_names(
            parameter_names,
            f"节点 {self.node_type_id} 的动态参数绑定参数",
        )
        _ensure_unique_names(
            input_port_names,
            f"节点 {self.node_type_id} 的动态参数绑定端口",
        )
        for binding in self.parameter_input_bindings:
            if binding.parameter_name not in raw_properties:
                raise ValueError(
                    f"节点 {self.node_type_id} 的动态参数绑定引用了不存在的参数 "
                    f"{binding.parameter_name}"
                )
            port = input_port_index.get(binding.input_port_name)
            if port is None:
                raise ValueError(
                    f"节点 {self.node_type_id} 的动态参数绑定引用了不存在的输入端口 "
                    f"{binding.input_port_name}"
                )
            if port.required:
                raise ValueError(
                    f"节点 {self.node_type_id} 的动态参数输入端口 "
                    f"{binding.input_port_name} 必须是可选端口"
                )
            if port.multiple:
                raise ValueError(
                    f"节点 {self.node_type_id} 的动态参数输入端口 "
                    f"{binding.input_port_name} 不允许 multiple"
                )
            if port.payload_type_id != "value.v1":
                raise ValueError(
                    f"节点 {self.node_type_id} 的动态参数输入端口 "
                    f"{binding.input_port_name} 必须使用 value.v1"
                )


class WorkflowGraphNode(BaseModel):
    """描述图模板中的单个节点实例。

    字段：
    - node_id：模板内节点实例 id。
    - node_type_id：引用的 NodeDefinition id。
    - parameters：当前节点实例的参数状态。
    - enabled：是否参与正式执行；禁用节点保留在图里但不会被执行。
    - ui_state：节点编辑器状态，例如位置、折叠状态和颜色标记。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    node_id: str
    node_type_id: str
    parameters: dict[str, object] = Field(default_factory=dict)
    enabled: bool = True
    ui_state: dict[str, object] = Field(default_factory=dict)
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_graph_node(self) -> WorkflowGraphNode:
        """校验图模板中的节点实例字段。"""

        _require_stripped_text(self.node_id, "node_id")
        _require_stripped_text(self.node_type_id, "node_type_id")
        return self


class WorkflowGraphEdge(BaseModel):
    """描述图模板中的一条有向连接。

    字段：
    - edge_id：边 id。
    - source_node_id：源节点实例 id。
    - source_port：源输出端口名称。
    - target_node_id：目标节点实例 id。
    - target_port：目标输入端口名称。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    edge_id: str
    source_node_id: str
    source_port: str
    target_node_id: str
    target_port: str
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_graph_edge(self) -> WorkflowGraphEdge:
        """校验图模板中的边定义字段。"""

        _require_stripped_text(self.edge_id, "edge_id")
        _require_stripped_text(self.source_node_id, "source_node_id")
        _require_stripped_text(self.source_port, "source_port")
        _require_stripped_text(self.target_node_id, "target_node_id")
        _require_stripped_text(self.target_port, "target_port")
        return self


class WorkflowGraphInput(BaseModel):
    """描述图模板暴露给流程应用绑定的逻辑输入。

    字段：
    - input_id：模板输入 id。
    - display_name：显示名称。
    - payload_type_id：输入 payload 类型 id。
    - target_node_id：绑定到的目标节点实例 id。
    - target_port：绑定到的目标节点输入端口名称。
    - required：当前模板输入是否必须在执行时提供。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_id: str
    display_name: str
    payload_type_id: str
    target_node_id: str
    target_port: str
    required: bool = True
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_graph_input(self) -> WorkflowGraphInput:
        """校验图模板逻辑输入定义。"""

        _require_stripped_text(self.input_id, "input_id")
        _require_stripped_text(self.display_name, "display_name")
        _require_stripped_text(self.payload_type_id, "payload_type_id")
        _require_stripped_text(self.target_node_id, "target_node_id")
        _require_stripped_text(self.target_port, "target_port")
        return self


class WorkflowGraphOutput(BaseModel):
    """描述图模板暴露给流程应用绑定的逻辑输出。

    字段：
    - output_id：模板输出 id。
    - display_name：显示名称。
    - payload_type_id：输出 payload 类型 id。
    - source_node_id：绑定到的源节点实例 id。
    - source_port：绑定到的源节点输出端口名称。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    output_id: str
    display_name: str
    payload_type_id: str
    source_node_id: str
    source_port: str
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_graph_output(self) -> WorkflowGraphOutput:
        """校验图模板逻辑输出定义。"""

        _require_stripped_text(self.output_id, "output_id")
        _require_stripped_text(self.display_name, "display_name")
        _require_stripped_text(self.payload_type_id, "payload_type_id")
        _require_stripped_text(self.source_node_id, "source_node_id")
        _require_stripped_text(self.source_port, "source_port")
        return self


class WorkflowGraphGroupRect(BaseModel):
    """描述 workflow editor 节点组在画布中的矩形区域。

    字段：
    - x：组框左上角画布 x 坐标。
    - y：组框左上角画布 y 坐标。
    - width：组框宽度，必须大于 0。
    - height：组框高度，必须大于 0。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    x: float
    y: float
    width: float
    height: float

    @model_validator(mode="after")
    def validate_group_rect(self) -> WorkflowGraphGroupRect:
        """校验节点组矩形尺寸，避免保存不可见或不可操作的组。"""

        for field_name in ("x", "y", "width", "height"):
            field_value = getattr(self, field_name)
            if not math.isfinite(field_value):
                raise ValueError(f"节点组 rect.{field_name} 必须是有限数值")
        if self.width <= 0:
            raise ValueError("节点组 rect.width 必须大于 0")
        if self.height <= 0:
            raise ValueError("节点组 rect.height 必须大于 0")
        return self


class WorkflowGraphNoteRect(BaseModel):
    """描述 workflow editor 说明节点在画布中的矩形区域。

    字段：
    - x：说明节点左上角画布 x 坐标。
    - y：说明节点左上角画布 y 坐标。
    - width：说明节点宽度。
    - height：说明节点高度。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    x: float
    y: float
    width: float
    height: float

    @model_validator(mode="after")
    def validate_note_rect(self) -> WorkflowGraphNoteRect:
        """校验说明节点矩形有限且处于可操作尺寸范围。"""

        for field_name in ("x", "y", "width", "height"):
            field_value = getattr(self, field_name)
            if not math.isfinite(field_value):
                raise ValueError(f"说明节点 rect.{field_name} 必须是有限数值")
        if not WORKFLOW_GRAPH_NOTE_MIN_WIDTH <= self.width <= WORKFLOW_GRAPH_NOTE_MAX_WIDTH:
            raise ValueError(
                "说明节点 rect.width 必须处于 "
                f"{WORKFLOW_GRAPH_NOTE_MIN_WIDTH} 到 {WORKFLOW_GRAPH_NOTE_MAX_WIDTH}"
            )
        if not WORKFLOW_GRAPH_NOTE_MIN_HEIGHT <= self.height <= WORKFLOW_GRAPH_NOTE_MAX_HEIGHT:
            raise ValueError(
                "说明节点 rect.height 必须处于 "
                f"{WORKFLOW_GRAPH_NOTE_MIN_HEIGHT} 到 {WORKFLOW_GRAPH_NOTE_MAX_HEIGHT}"
            )
        return self


class WorkflowGraphNote(BaseModel):
    """描述 workflow editor 中只用于文档说明的虚拟节点。

    说明节点不是可执行 WorkflowGraphNode，不引用 NodeDefinition，也不参与 DAG。

    字段：
    - note_id：模板内唯一说明节点 id。
    - title：说明标题。
    - content：原始 Markdown 正文。
    - content_format：正文格式，当前固定为 markdown。
    - rect：说明节点画布矩形。
    - tone：受控显示色调。
    - collapsed：是否折叠显示。
    - locked：是否锁定编辑、拖动和缩放。
    - metadata：附加编辑器元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    note_id: str
    title: str
    content: str = ""
    content_format: Literal["markdown"] = "markdown"
    rect: WorkflowGraphNoteRect
    tone: Literal["neutral", "info", "success", "warning", "danger"] = "neutral"
    collapsed: bool = False
    locked: bool = False
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_graph_note(self) -> WorkflowGraphNote:
        """校验说明节点标识、标题和正文大小。"""

        _require_stripped_text(self.note_id, "note_id")
        normalized_title = _require_stripped_text(self.title, "title")
        if len(normalized_title) > 128:
            raise ValueError("说明节点 title 不能超过 128 个字符")
        content_size = len(self.content.encode("utf-8"))
        if content_size > WORKFLOW_GRAPH_NOTE_MAX_CONTENT_BYTES:
            raise ValueError(
                "说明节点 content 不能超过 "
                f"{WORKFLOW_GRAPH_NOTE_MAX_CONTENT_BYTES} 字节"
            )
        return self


class WorkflowGraphGroup(BaseModel):
    """描述 workflow editor 节点组。

    节点组是编辑器 artifact，不是 runtime node。它只用于画布整理、分支调试和批量
    写入成员节点 enabled 状态，不参与 DAG、执行器或 node record。

    字段：
    - group_id：模板内唯一组 id。
    - name：组显示名称。
    - enabled：组目标启用状态。
    - rect：组框矩形区域。
    - member_node_ids：组成员节点 id。
    - member_note_ids：组成员说明节点 id。
    - membership_policy：成员判定策略，当前固定为 full-containment。
    - color：组框颜色。
    - collapsed：是否折叠显示。
    - locked：是否锁定编辑。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    name: str
    enabled: bool = True
    rect: WorkflowGraphGroupRect
    member_node_ids: tuple[str, ...] = ()
    member_note_ids: tuple[str, ...] = ()
    membership_policy: Literal["full-containment"] = "full-containment"
    color: str | None = None
    collapsed: bool = False
    locked: bool = False
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_graph_group(self) -> WorkflowGraphGroup:
        """校验节点组基础字段。"""

        _require_stripped_text(self.group_id, "group_id")
        _require_stripped_text(self.name, "name")
        _ensure_unique_names(self.member_node_ids, f"节点组 {self.group_id} 成员")
        _ensure_unique_names(self.member_note_ids, f"节点组 {self.group_id} 说明成员")
        return self


class WorkflowGraphTemplate(BaseModel):
    """描述可保存、可加载、可复用的工作流图模板。

    字段：
    - format_id：当前图模板的 JSON 格式版本。
    - template_id：模板 id。
    - template_version：模板版本。
    - display_name：模板显示名称。
    - description：模板说明。
    - nodes：节点实例列表。
    - edges：边列表。
    - template_inputs：对外暴露的逻辑输入列表。
    - template_outputs：对外暴露的逻辑输出列表。
    - groups：编辑器节点组列表，只用于画布组织和批量 enabled 状态操作。
    - notes：编辑器说明节点列表，只用于画布内文档，不参与执行。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    format_id: Literal[WORKFLOW_GRAPH_TEMPLATE_FORMAT] = WORKFLOW_GRAPH_TEMPLATE_FORMAT
    template_id: str
    template_version: str
    display_name: str
    description: str = ""
    nodes: tuple[WorkflowGraphNode, ...]
    edges: tuple[WorkflowGraphEdge, ...] = ()
    template_inputs: tuple[WorkflowGraphInput, ...] = ()
    template_outputs: tuple[WorkflowGraphOutput, ...] = ()
    groups: tuple[WorkflowGraphGroup, ...] = ()
    notes: tuple[WorkflowGraphNote, ...] = ()
    metadata: dict[str, object] = Field(default_factory=dict)

    def cpu_core_policy(self) -> WorkflowCpuCorePolicy:
        """在完整图上解析唯一启用的声明，不依赖边、画布位置或 Preview 目标。"""
        policies = [node for node in self.nodes if node.enabled and node.node_type_id == CPU_CORE_POLICY_NODE]
        if len(policies) > 1:
            raise ValueError("每个 Workflow App 只能启用一个 CPU 核心策略节点：" + ", ".join(n.node_id for n in policies))
        return WorkflowCpuCorePolicy.model_validate(policies[0].parameters if policies else {})

    @model_validator(mode="after")
    def validate_template(self) -> WorkflowGraphTemplate:
        """校验图模板内部引用关系。"""

        _require_stripped_text(self.template_id, "template_id")
        _require_stripped_text(self.template_version, "template_version")
        _require_stripped_text(self.display_name, "display_name")
        if not self.nodes:
            raise ValueError("图模板至少需要一个节点")
        _ensure_unique_names(tuple(node.node_id for node in self.nodes), "图模板节点")
        self.cpu_core_policy()
        _ensure_unique_names(tuple(edge.edge_id for edge in self.edges), "图模板边")
        _ensure_unique_names(tuple(item.input_id for item in self.template_inputs), "图模板输入")
        _ensure_unique_names(tuple(item.output_id for item in self.template_outputs), "图模板输出")
        _ensure_unique_names(tuple(group.group_id for group in self.groups), "图模板节点组")
        _ensure_unique_names(tuple(note.note_id for note in self.notes), "图模板说明节点")
        if len(self.notes) > WORKFLOW_GRAPH_NOTE_MAX_COUNT:
            raise ValueError(
                f"图模板说明节点不能超过 {WORKFLOW_GRAPH_NOTE_MAX_COUNT} 个"
            )
        total_note_content_size = sum(
            len(note.content.encode("utf-8")) for note in self.notes
        )
        if total_note_content_size > WORKFLOW_GRAPH_NOTE_MAX_TOTAL_CONTENT_BYTES:
            raise ValueError(
                "图模板说明正文总量不能超过 "
                f"{WORKFLOW_GRAPH_NOTE_MAX_TOTAL_CONTENT_BYTES} 字节"
            )

        node_ids = {node.node_id for node in self.nodes}
        note_ids = {note.note_id for note in self.notes}
        for edge in self.edges:
            if edge.source_node_id not in node_ids:
                raise ValueError(f"边 {edge.edge_id} 引用了不存在的 source_node_id")
            if edge.target_node_id not in node_ids:
                raise ValueError(f"边 {edge.edge_id} 引用了不存在的 target_node_id")
        for item in self.template_inputs:
            if item.target_node_id not in node_ids:
                raise ValueError(f"模板输入 {item.input_id} 引用了不存在的 target_node_id")
        for item in self.template_outputs:
            if item.source_node_id not in node_ids:
                raise ValueError(f"模板输出 {item.output_id} 引用了不存在的 source_node_id")
        for group in self.groups:
            for member_node_id in group.member_node_ids:
                if member_node_id not in node_ids:
                    raise ValueError(f"节点组 {group.group_id} 引用了不存在的 member_node_id")
            for member_note_id in group.member_note_ids:
                if member_note_id not in note_ids:
                    raise ValueError(f"节点组 {group.group_id} 引用了不存在的 member_note_id")
        return self


class FlowTemplateReference(BaseModel):
    """描述流程应用引用哪一份图模板。

    字段：
    - template_id：引用的模板 id。
    - template_version：引用的模板版本。
    - source_kind：模板来源，当前支持 json-file、registry 或 embedded。
    - source_uri：模板文件路径或注册表定位符。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    template_id: str
    template_version: str
    source_kind: Literal["json-file", "registry", "embedded"] = "json-file"
    source_uri: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_reference(self) -> FlowTemplateReference:
        """校验模板引用字段。"""

        _require_stripped_text(self.template_id, "template_id")
        _require_stripped_text(self.template_version, "template_version")
        if self.source_kind == "json-file":
            if self.source_uri is None:
                raise ValueError("json-file 模式必须声明 source_uri")
            _require_stripped_text(self.source_uri, "source_uri")
        if self.source_uri is not None:
            _require_stripped_text(self.source_uri, "source_uri")
        return self


class FlowApplicationBinding(BaseModel):
    """描述流程应用把模板逻辑输入输出绑定到现场端点的规则。

    字段：
    - binding_id：绑定规则 id。
    - direction：绑定方向，支持 input 或 output。
    - template_port_id：引用的模板输入或输出 id。
    - binding_kind：端点类型，例如 api-request、http-response、zeromq-publish、plc-write。
    - required：当前输入绑定是否必须在调用时提供；输出绑定按固定必选处理。
    - config：端点配置。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    binding_id: str
    direction: Literal[FLOW_BINDING_DIRECTION_INPUT, FLOW_BINDING_DIRECTION_OUTPUT]
    template_port_id: str
    binding_kind: str
    required: bool = True
    config: dict[str, object] = Field(default_factory=dict)
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_binding(self) -> FlowApplicationBinding:
        """校验流程应用绑定规则字段。"""

        _require_stripped_text(self.binding_id, "binding_id")
        _require_stripped_text(self.template_port_id, "template_port_id")
        _require_stripped_text(self.binding_kind, "binding_kind")
        return self


class FlowApplication(BaseModel):
    """描述一份可在 Python 运行环境中直接加载执行的流程应用配置。

    字段：
    - format_id：当前流程应用的 JSON 格式版本。
    - application_id：流程应用 id。
    - display_name：流程应用显示名称。
    - template_ref：图模板引用。
    - runtime_mode：运行模式，当前固定为 python-json-workflow。
    - description：流程应用说明。
    - bindings：输入输出绑定列表。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    format_id: Literal[FLOW_APPLICATION_FORMAT] = FLOW_APPLICATION_FORMAT
    application_id: str
    display_name: str
    template_ref: FlowTemplateReference
    runtime_mode: Literal[FLOW_APPLICATION_RUNTIME_PYTHON_JSON] = FLOW_APPLICATION_RUNTIME_PYTHON_JSON
    description: str = ""
    bindings: tuple[FlowApplicationBinding, ...] = ()
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_application(self) -> FlowApplication:
        """校验流程应用字段和绑定 id 唯一性。"""

        _require_stripped_text(self.application_id, "application_id")
        _require_stripped_text(self.display_name, "display_name")
        _ensure_unique_names(tuple(binding.binding_id for binding in self.bindings), "流程应用绑定")
        return self


def validate_node_definition_catalog(
    *,
    node_definitions: tuple[NodeDefinition, ...],
    payload_contracts: tuple[WorkflowPayloadContract, ...],
) -> None:
    """校验节点目录与 payload 规则 目录之间的引用关系。

    参数：
    - node_definitions：待校验的节点定义列表。
    - payload_contracts：待校验的 payload 规则 列表。
    """

    _ensure_unique_names(
        tuple(contract.payload_type_id for contract in payload_contracts),
        "payload 规则",
    )
    _ensure_unique_names(
        tuple(definition.node_type_id for definition in node_definitions),
        "NodeDefinition",
    )
    payload_index = {contract.payload_type_id: contract for contract in payload_contracts}
    for definition in node_definitions:
        for port in definition.input_ports + definition.output_ports:
            if port.payload_type_id not in payload_index:
                raise ValueError(
                    f"节点 {definition.node_type_id} 的端口 {port.name} 引用了不存在的 payload_type_id"
                )


def validate_workflow_graph_template(
    *,
    template: WorkflowGraphTemplate,
    node_definitions: tuple[NodeDefinition, ...],
    entry_graph: WorkflowGraphTemplate | None = None,
) -> None:
    """校验图模板是否满足节点目录和 DAG 约束。

    参数：
    - template：待校验的图模板。
    - node_definitions：可用节点定义列表。
    """

    from .entries import graph_entries

    # 任务来源在另一个入口。只在完整图校验跨入口引用，端口和 DAG 仍检查本次执行范围。
    graph_entries(entry_graph if entry_graph is not None else template)
    _ensure_unique_names(
        tuple(definition.node_type_id for definition in node_definitions),
        "NodeDefinition",
    )
    definition_index = {definition.node_type_id: definition for definition in node_definitions}
    node_instances = {node.node_id: node for node in template.nodes}
    inbound_counts: dict[tuple[str, str], int] = {}
    adjacency: dict[str, list[str]] = {node.node_id: [] for node in template.nodes}
    indegree: dict[str, int] = {node.node_id: 0 for node in template.nodes}

    for node in template.nodes:
        if node.node_type_id not in definition_index:
            raise ValueError(f"节点实例 {node.node_id} 引用了不存在的 node_type_id")

    from .device_profiles import validate_device_graph

    validate_device_graph(template, definition_index)

    for edge in template.edges:
        source_definition = definition_index[node_instances[edge.source_node_id].node_type_id]
        target_definition = definition_index[node_instances[edge.target_node_id].node_type_id]
        source_ports = _build_port_index(
            ports=source_definition.output_ports,
            direction="output",
            node_type_id=source_definition.node_type_id,
        )
        target_ports = _build_port_index(
            ports=target_definition.input_ports,
            direction="input",
            node_type_id=target_definition.node_type_id,
        )
        if edge.source_port not in source_ports:
            raise ValueError(f"边 {edge.edge_id} 引用了不存在的源输出端口")
        if edge.target_port not in target_ports:
            raise ValueError(f"边 {edge.edge_id} 引用了不存在的目标输入端口")
        source_port = source_ports[edge.source_port]
        target_port = target_ports[edge.target_port]
        if source_port.payload_type_id != target_port.payload_type_id:
            raise ValueError(f"边 {edge.edge_id} 的 payload_type_id 不匹配")
        # 可选显示端口允许不连线，但明确连接后不能忽略已禁用的来源。
        if (is_image_display(target_definition.node_type_id)
                and edge.target_port == "presentation"
                and node_instances[edge.target_node_id].enabled
                and not node_instances[edge.source_node_id].enabled):
            raise ValueError(f"节点 {edge.target_node_id} 的 Presentation 来源 {edge.source_node_id} 已禁用")
        target_key = (edge.target_node_id, edge.target_port)
        inbound_counts[target_key] = inbound_counts.get(target_key, 0) + 1
        if inbound_counts[target_key] > 1 and target_port.multiple is not True:
            raise ValueError(f"端口 {edge.target_node_id}.{edge.target_port} 不允许多个上游输入")
        adjacency[edge.source_node_id].append(edge.target_node_id)
        indegree[edge.target_node_id] += 1

    for item in template.template_inputs:
        target_definition = definition_index[node_instances[item.target_node_id].node_type_id]
        target_ports = _build_port_index(
            ports=target_definition.input_ports,
            direction="input",
            node_type_id=target_definition.node_type_id,
        )
        if item.target_port not in target_ports:
            raise ValueError(f"模板输入 {item.input_id} 引用了不存在的目标输入端口")
        target_port = target_ports[item.target_port]
        if item.payload_type_id != target_port.payload_type_id:
            raise ValueError(f"模板输入 {item.input_id} 的 payload_type_id 与目标端口不匹配")
        target_key = (item.target_node_id, item.target_port)
        inbound_counts[target_key] = inbound_counts.get(target_key, 0) + 1
        if inbound_counts[target_key] > 1 and target_port.multiple is not True:
            raise ValueError(f"端口 {item.target_node_id}.{item.target_port} 不允许多个模板输入或上游输入")

    for item in template.template_outputs:
        source_definition = definition_index[node_instances[item.source_node_id].node_type_id]
        source_ports = _build_port_index(
            ports=source_definition.output_ports,
            direction="output",
            node_type_id=source_definition.node_type_id,
        )
        if item.source_port not in source_ports:
            raise ValueError(f"模板输出 {item.output_id} 引用了不存在的源输出端口")
        source_port = source_ports[item.source_port]
        if item.payload_type_id != source_port.payload_type_id:
            raise ValueError(f"模板输出 {item.output_id} 的 payload_type_id 与源端口不匹配")

    _validate_template_dag(adjacency=adjacency, indegree=indegree)


def validate_flow_application_bindings(
    *,
    template: WorkflowGraphTemplate,
    application: FlowApplication,
) -> None:
    """校验流程应用与图模板之间的绑定关系。

    参数：
    - template：被引用的图模板。
    - application：待校验的流程应用配置。
    """

    if application.template_ref.template_id != template.template_id:
        raise ValueError("流程应用引用的 template_id 与图模板不一致")
    if application.template_ref.template_version != template.template_version:
        raise ValueError("流程应用引用的 template_version 与图模板不一致")

    template_input_ids = {item.input_id for item in template.template_inputs}
    template_input_index = {item.input_id: item for item in template.template_inputs}
    template_output_ids = {item.output_id for item in template.template_outputs}
    input_binding_counts: dict[str, int] = {item.input_id: 0 for item in template.template_inputs}
    output_binding_counts: dict[str, int] = {item.output_id: 0 for item in template.template_outputs}

    for binding in application.bindings:
        if binding.direction == FLOW_BINDING_DIRECTION_INPUT:
            if binding.template_port_id not in template_input_ids:
                raise ValueError(f"输入绑定 {binding.binding_id} 引用了不存在的模板输入")
            input_binding_counts[binding.template_port_id] += 1
            if input_binding_counts[binding.template_port_id] > 1:
                raise ValueError(f"模板输入 {binding.template_port_id} 只能绑定一个输入端点")
            if template_input_index[binding.template_port_id].required and not binding.required:
                raise ValueError(
                    f"输入绑定 {binding.binding_id} 不能把必需模板输入 {binding.template_port_id} 标记为可选"
                )
        if binding.direction == FLOW_BINDING_DIRECTION_OUTPUT:
            if binding.template_port_id not in template_output_ids:
                raise ValueError(f"输出绑定 {binding.binding_id} 引用了不存在的模板输出")
            output_binding_counts[binding.template_port_id] += 1

    missing_inputs = [port_id for port_id, count in input_binding_counts.items() if count == 0]
    if missing_inputs:
        missing_inputs_text = ", ".join(sorted(missing_inputs))
        raise ValueError(f"流程应用缺少模板输入绑定: {missing_inputs_text}")

    missing_outputs = [port_id for port_id, count in output_binding_counts.items() if count == 0]
    if missing_outputs:
        missing_outputs_text = ", ".join(sorted(missing_outputs))
        raise ValueError(f"流程应用缺少模板输出绑定: {missing_outputs_text}")


def synchronize_flow_application_bindings(
    *,
    template: WorkflowGraphTemplate,
    application: FlowApplication,
) -> FlowApplication:
    """按当前图模板同步流程应用绑定。

    参数：
    - template：当前图模板，作为公开输入输出的唯一来源。
    - application：需要同步的流程应用。

    返回：
    - FlowApplication：移除失效绑定并补齐缺失绑定后的流程应用。
    """

    template_input_index = {item.input_id: item for item in template.template_inputs}
    template_output_index = {item.output_id: item for item in template.template_outputs}
    synchronized_bindings: list[FlowApplicationBinding] = []
    seen_binding_ids: set[str] = set()
    seen_input_port_ids: set[str] = set()
    seen_output_port_ids: set[str] = set()

    for binding in application.bindings:
        if binding.direction == FLOW_BINDING_DIRECTION_INPUT:
            template_input = template_input_index.get(binding.template_port_id)
            if template_input is None or binding.template_port_id in seen_input_port_ids:
                continue
            next_binding = _normalize_flow_application_binding(
                binding=binding,
                payload_type_id=template_input.payload_type_id,
                display_name=template_input.display_name,
                required=template_input.required,
            )
            synchronized_bindings.append(next_binding)
            seen_binding_ids.add(next_binding.binding_id)
            seen_input_port_ids.add(next_binding.template_port_id)
            continue

        if binding.direction == FLOW_BINDING_DIRECTION_OUTPUT:
            template_output = template_output_index.get(binding.template_port_id)
            if template_output is None or binding.template_port_id in seen_output_port_ids:
                continue
            next_binding = _normalize_flow_application_binding(
                binding=binding,
                payload_type_id=template_output.payload_type_id,
                display_name=template_output.display_name,
                required=True,
            )
            synchronized_bindings.append(next_binding)
            seen_binding_ids.add(next_binding.binding_id)
            seen_output_port_ids.add(next_binding.template_port_id)

    for template_input in template.template_inputs:
        if template_input.input_id in seen_input_port_ids:
            continue
        binding = _build_default_flow_application_binding(
            binding_id=_build_unique_binding_id(template_input.input_id, seen_binding_ids),
            direction=FLOW_BINDING_DIRECTION_INPUT,
            template_port_id=template_input.input_id,
            binding_kind=FLOW_BINDING_KIND_API_REQUEST,
            payload_type_id=template_input.payload_type_id,
            display_name=template_input.display_name,
            required=template_input.required,
        )
        synchronized_bindings.append(binding)
        seen_binding_ids.add(binding.binding_id)
        seen_input_port_ids.add(binding.template_port_id)

    for template_output in template.template_outputs:
        if template_output.output_id in seen_output_port_ids:
            continue
        binding = _build_default_flow_application_binding(
            binding_id=_build_unique_binding_id(template_output.output_id, seen_binding_ids),
            direction=FLOW_BINDING_DIRECTION_OUTPUT,
            template_port_id=template_output.output_id,
            binding_kind=FLOW_BINDING_KIND_HTTP_RESPONSE,
            payload_type_id=template_output.payload_type_id,
            display_name=template_output.display_name,
            required=True,
        )
        synchronized_bindings.append(binding)
        seen_binding_ids.add(binding.binding_id)
        seen_output_port_ids.add(binding.template_port_id)

    synchronized_bindings_tuple = tuple(synchronized_bindings)
    if synchronized_bindings_tuple == application.bindings:
        return application
    return application.model_copy(update={"bindings": synchronized_bindings_tuple})


def _normalize_flow_application_binding(
    *,
    binding: FlowApplicationBinding,
    payload_type_id: str,
    display_name: str,
    required: bool,
) -> FlowApplicationBinding:
    """同步单条绑定的 payload 元数据。"""

    next_config = dict(binding.config)
    next_config["payload_type_id"] = payload_type_id
    next_metadata = dict(binding.metadata)
    next_metadata["payload_type_id"] = payload_type_id
    next_metadata.setdefault("display_name", display_name)
    return binding.model_copy(
        update={
            "required": required,
            "config": next_config,
            "metadata": next_metadata,
        }
    )


def _build_default_flow_application_binding(
    *,
    binding_id: str,
    direction: Literal[FLOW_BINDING_DIRECTION_INPUT, FLOW_BINDING_DIRECTION_OUTPUT],
    template_port_id: str,
    binding_kind: str,
    payload_type_id: str,
    display_name: str,
    required: bool,
) -> FlowApplicationBinding:
    """构建模板新增输入输出时使用的默认应用绑定。"""

    return FlowApplicationBinding(
        binding_id=binding_id,
        direction=direction,
        template_port_id=template_port_id,
        binding_kind=binding_kind,
        required=required,
        config={"payload_type_id": payload_type_id},
        metadata={
            "payload_type_id": payload_type_id,
            "display_name": display_name,
            "source": "workflow-template-sync",
        },
    )


def _build_unique_binding_id(candidate_id: str, used_ids: set[str]) -> str:
    """生成不会与现有应用绑定冲突的 binding id。"""

    if candidate_id not in used_ids:
        return candidate_id
    suffix = 2
    while f"{candidate_id}_{suffix}" in used_ids:
        suffix += 1
    return f"{candidate_id}_{suffix}"


def _validate_template_dag(*, adjacency: dict[str, list[str]], indegree: dict[str, int]) -> None:
    """校验节点连接关系是否构成 DAG。

    参数：
    - adjacency：邻接表。
    - indegree：每个节点的入度统计。
    """

    working_indegree = dict(indegree)
    ready_nodes = deque(node_id for node_id, degree in working_indegree.items() if degree == 0)
    visited_count = 0

    while ready_nodes:
        node_id = ready_nodes.popleft()
        visited_count += 1
        for target_node_id in adjacency[node_id]:
            working_indegree[target_node_id] -= 1
            if working_indegree[target_node_id] == 0:
                ready_nodes.append(target_node_id)

    if visited_count != len(adjacency):
        raise ValueError("图模板存在环路，当前阶段只支持 DAG")
