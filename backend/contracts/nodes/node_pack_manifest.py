"""节点包 manifest 与自定义节点目录文件规则。"""

from __future__ import annotations

import platform
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as distribution_version
from typing import Literal

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.contracts.nodes.node_pack_service import NodePackService
from backend.contracts.workflows.workflow_graph import (
    NodeDefinition,
    WorkflowPayloadContract,
)
from backend.host_architecture import host_architecture
from backend.version import BACKEND_VERSION

NODE_PACK_MANIFEST_FORMAT = "amvision.node-pack-manifest.v1"
CUSTOM_NODE_CATALOG_FORMAT = "amvision.custom-node-catalog.v1"


class IncompleteDependency(ValueError):
    """受管依赖缺少调用所需的约束。记录提供包标识，供导入时定位。"""

    def __init__(self, provider: str):
        """provider 为未完整声明的提供包 ID。"""
        self.provider = provider
        super().__init__("受管依赖需要版本范围和公开算法或数据类型")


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


def _normalize_version_range(value: str) -> str:
    """把版本范围文本规范化为 packaging 可解析的 specifier 字符串。

    参数：
    - value：原始版本范围文本。

    返回：
    - str：规范化后的版本范围字符串。
    """

    normalized_value = _require_stripped_text(value, "version_range")
    return ",".join(
        segment.strip()
        for segment in normalized_value.replace(",", " ").split()
        if segment.strip()
    )


class NodePackDependency(BaseModel):
    """描述单个 node pack 对其他节点包的依赖声明。

    字段：
    - node_pack_id：依赖的目标节点包 id。
    - version_range：可选版本范围；未提供时表示接受任意版本。
    """

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    node_pack_id: str = Field(alias="nodePackId")
    version_range: str | None = Field(default=None, alias="versionRange")
    # 算法按 ID 和版本范围请求，数据类型 ID 自带主版本。
    algorithms: dict[str, str] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    payloads: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def validate_dependency(self) -> NodePackDependency:
        """校验依赖声明字段。"""

        _require_stripped_text(self.node_pack_id, "node_pack_id")
        if len(set(self.payloads)) != len(self.payloads):
            raise ValueError("重复请求 payload 类型")
        for name, spec in self.algorithms.items():
            _require_stripped_text(name, "algorithm")
            SpecifierSet(_normalize_version_range(spec))
        if self.version_range is not None:
            try:
                SpecifierSet(_normalize_version_range(self.version_range))
            except InvalidSpecifier as exc:
                raise ValueError("version_range 不是有效的版本范围") from exc
        return self

    def matches_version(self, version: str) -> bool:
        """判断给定版本是否满足当前依赖声明。

        参数：
        - version：待匹配的节点包版本。

        返回：
        - bool：是否满足版本范围。
        """

        try:
            resolved_version = Version(_require_stripped_text(version, "version"))
        except InvalidVersion:
            return False
        if self.version_range is None:
            return True
        return resolved_version in SpecifierSet(
            _normalize_version_range(self.version_range)
        )


class NodePackCompatibility(BaseModel):
    """描述 node pack 对平台 API、Python 和操作系统的兼容范围。"""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    api: str
    runtime: str
    operating_systems: tuple[Literal["windows", "linux", "darwin"], ...] = Field(
        default=(),
        alias="operatingSystems",
    )
    architectures: tuple[str, ...] = ()
    python_distributions: tuple[str, ...] = Field(
        default=(), alias="pythonDistributions"
    )
    platform_python_distributions: dict[
        Literal["windows", "linux", "darwin"], tuple[str, ...]
    ] = Field(
        default_factory=dict,
        alias="platformPythonDistributions",
        exclude_if=lambda value: not value,
    )

    @model_validator(mode="after")
    def validate_compatibility(self) -> NodePackCompatibility:
        """校验兼容范围语法和枚举唯一性。"""

        for field_name, value in (("api", self.api), ("runtime", self.runtime)):
            try:
                SpecifierSet(_normalize_version_range(value))
            except InvalidSpecifier as exc:
                raise ValueError(
                    f"compatibility.{field_name} 不是有效的版本范围"
                ) from exc
        if len(set(self.operating_systems)) != len(self.operating_systems):
            raise ValueError("compatibility.operatingSystems 不能包含重复值")
        normalized_architectures = tuple(
            item.strip().lower() for item in self.architectures
        )
        if any(not item for item in normalized_architectures):
            raise ValueError("compatibility.architectures 不能包含空值")
        if len(set(normalized_architectures)) != len(normalized_architectures):
            raise ValueError("compatibility.architectures 不能包含重复值")
        if self.platform_python_distributions and (
            set(self.platform_python_distributions) != set(self.operating_systems)
            or any(not values for values in self.platform_python_distributions.values())
        ):
            raise ValueError("平台 Python 依赖必须非空并完整覆盖声明的操作系统")
        for values in self.platform_python_distributions.values() or ((),):
            self._validate_distributions((*self.python_distributions, *values))
        return self

    @staticmethod
    def _validate_distributions(values: tuple[str, ...]) -> None:
        """每个平台分别检查唯一包名，不允许条件表达式静默跳过准入。"""
        names = set()
        for value in values:
            try:
                requirement = Requirement(value)
            except InvalidRequirement as error:
                raise ValueError(
                    "compatibility.pythonDistributions 格式无效"
                ) from error
            name = canonicalize_name(requirement.name)
            if (
                not requirement.specifier
                or requirement.url
                or requirement.extras
                or requirement.marker
                or name in names
            ):
                raise ValueError(
                    "pythonDistributions 必须为唯一包名与明确版本范围，不含 URL、extras 或条件"
                )
            names.add(name)

    def distributions_for(self, system: str) -> tuple[str, ...]:
        """按明确目标平台解析唯一依赖集合，装配时不使用宿主平台推断。"""
        if (
            self.platform_python_distributions
            and system not in self.platform_python_distributions
        ):
            raise ValueError(f"节点包没有平台 Python 依赖声明: {system}")
        return self.python_distributions + self.platform_python_distributions.get(
            system, ()
        )

    def current_incompatibilities(self) -> tuple[dict[str, object], ...]:
        """返回当前平台不满足的兼容项；空元组表示兼容。"""

        issues: list[dict[str, object]] = []
        api_specifier = SpecifierSet(_normalize_version_range(self.api))
        if Version(BACKEND_VERSION) not in api_specifier:
            issues.append(
                {
                    "field": "api",
                    "required": self.api,
                    "actual": BACKEND_VERSION,
                }
            )
        python_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        runtime_specifier = SpecifierSet(_normalize_version_range(self.runtime))
        if Version(python_version) not in runtime_specifier:
            issues.append(
                {
                    "field": "runtime",
                    "required": self.runtime,
                    "actual": python_version,
                }
            )
        current_system = platform.system().strip().lower()
        if self.operating_systems and current_system not in self.operating_systems:
            issues.append(
                {
                    "field": "operatingSystems",
                    "required": list(self.operating_systems),
                    "actual": current_system,
                }
            )
        current_architecture = host_architecture()
        normalized_architectures = tuple(
            item.strip().lower() for item in self.architectures
        )
        if (
            normalized_architectures
            and current_architecture not in normalized_architectures
        ):
            issues.append(
                {
                    "field": "architectures",
                    "required": list(normalized_architectures),
                    "actual": current_architecture,
                }
            )
        requirements = self.python_distributions
        if (
            not self.platform_python_distributions
            or current_system in self.platform_python_distributions
        ):
            requirements = self.distributions_for(current_system)
        for value in requirements:
            requirement = Requirement(value)
            try:
                actual = distribution_version(requirement.name)
            except PackageNotFoundError:
                actual = None
            try:
                satisfied = (
                    actual is not None and Version(actual) in requirement.specifier
                )
            except InvalidVersion:
                satisfied = False
            if not satisfied:
                issues.append(
                    {
                        "field": "pythonDistributions",
                        "distribution": requirement.name,
                        "required": str(requirement.specifier),
                        "actual": actual,
                    }
                )
        return tuple(issues)


class NodePackTimeoutPolicy(BaseModel):
    """描述节点包的执行超时与强制终止宽限。"""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    default_seconds: int = Field(alias="defaultSeconds", ge=1, le=86_400)
    max_seconds: int = Field(alias="maxSeconds", ge=1, le=86_400)
    kill_grace_seconds: int = Field(default=2, alias="killGraceSeconds", ge=0, le=30)

    @model_validator(mode="after")
    def validate_timeout(self) -> NodePackTimeoutPolicy:
        """确保默认超时不超过节点包允许的硬上限。"""

        if self.default_seconds > self.max_seconds:
            raise ValueError("timeout.defaultSeconds 不能大于 timeout.maxSeconds")
        return self


class BackendFile(BaseModel):
    """每个后端相对文件的名称、原始字节数和 SHA-256。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    file: str = Field(min_length=1)
    size: int = Field(ge=0)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")


class PublicAlgorithm(BaseModel):
    """公开纯计算接口的包内 ID、实现版本和 JSON 请求响应规则。"""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9._-]*$")
    version: str
    input_schema: dict[str, object] = Field(alias="inputSchema")
    output_schema: dict[str, object] = Field(alias="outputSchema")


class NodePackManifest(BaseModel):
    """描述单个节点包的稳定 manifest。

    字段：
    - format_id：当前节点包 manifest 的格式版本。
    - node_pack_id：节点包稳定唯一标识。
    - version：节点包版本。
    - display_name：节点包显示名称。
    - description：节点包说明。
    - category：节点包主类别。
    - category_root：节点目录中 category 的稳定根路径。
    - implementation_layout：包内实现的目录组织方式。
    - capabilities：节点包能力声明列表。
    - dependencies：当前节点包依赖的其他节点包列表。
    - entrypoints：节点包入口点映射。
    - compatibility：节点包兼容性声明。
    - timeout：节点包默认超时配置。
    - enabled_by_default：当前节点包是否默认启用。
    - custom_node_catalog_path：可选的自定义节点目录文件相对路径。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    format_id: Literal[NODE_PACK_MANIFEST_FORMAT] = NODE_PACK_MANIFEST_FORMAT
    node_pack_id: str = Field(alias="id")
    version: str
    display_name: str = Field(alias="displayName")
    description: str = ""
    category: str
    category_root: str | None = Field(default=None, alias="categoryRoot")
    implementation_layout: Literal[
        "flat",
        "categories",
        "providers",
        "protocols",
        "recipes",
    ] = Field(default="flat", alias="implementationLayout")
    capabilities: tuple[str, ...] = ()
    dependencies: tuple[NodePackDependency, ...] = ()
    entrypoints: dict[str, str] = Field(default_factory=dict)
    # 开发目录只读盘点允许省略。受管制品必须通过 require_sdk。
    module: str | None = Field(default=None, exclude_if=lambda value: value is None)
    sdk: str | None = Field(default=None, exclude_if=lambda value: value is None)
    files: tuple[BackendFile, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    algorithms: tuple[PublicAlgorithm, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    services: tuple[NodePackService, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    # 由 Python 导入根名映射到 compatibility 中的分发名。
    imports: dict[str, str] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    compatibility: NodePackCompatibility
    timeout: NodePackTimeoutPolicy
    enabled_by_default: bool = Field(default=False, alias="enabledByDefault")
    custom_node_catalog_path: str | None = Field(
        default=None, alias="customNodeCatalogPath"
    )
    metadata: dict[str, object] = Field(default_factory=dict)

    def require_sdk(self) -> None:
        """受管后端结构检查，宿主环境和依赖可用性留到启用时判断。"""
        if not self.module or not self.module.isidentifier() or not self.sdk:
            raise ValueError("受管后端需要模块名和作者 SDK 版本范围")
        SpecifierSet(_normalize_version_range(self.sdk))
        names = {item.file for item in self.files}
        if (
            len(names) != len(self.files)
            or not self.custom_node_catalog_path
            or self.custom_node_catalog_path not in names
            or "manifest.json" in names
        ):
            raise ValueError("后端文件重复或缺少节点目录")
        if set(self.entrypoints) != {"backend"}:
            raise ValueError("受管后端只接受一个 backend 注册入口")
        if len({item.service_id for item in self.services}) != len(self.services):
            raise ValueError("服务 ID 重复")
        if len({item.id for item in self.algorithms}) != len(self.algorithms):
            raise ValueError("公开算法 ID 重复")
        for item in self.algorithms:
            Version(item.version)
        for entry in (
            self.entrypoints["backend"],
            *(s.entrypoint for s in self.services),
        ):
            module, _, symbol = entry.partition(":")
            parts = module.split(".")
            if (
                parts[:2] != ["custom_nodes", self.module]
                or not symbol.isidentifier()
                or not all(part.isidentifier() for part in parts)
            ):
                raise ValueError("入口不属于本包")
            stem = "/".join(parts[2:])
            package = f"{stem}/__init__.py" if stem else "__init__.py"
            if int(bool(stem) and f"{stem}.py" in names) + int(package in names) != 1:
                raise ValueError("入口源文件缺失或同名冲突")
        for dep in self.dependencies:
            if not dep.version_range or not (dep.algorithms or dep.payloads):
                raise IncompleteDependency(dep.node_pack_id)

    @model_validator(mode="after")
    def validate_manifest(self) -> NodePackManifest:
        """校验节点包 manifest 的关键字段。"""

        _require_stripped_text(self.node_pack_id, "node_pack_id")
        normalized_version = _require_stripped_text(self.version, "version")
        try:
            Version(normalized_version)
        except InvalidVersion as exc:
            raise ValueError("version 不是有效的版本字符串") from exc
        _require_stripped_text(self.display_name, "display_name")
        _require_stripped_text(self.category, "category")
        if self.category_root is not None:
            _require_stripped_text(self.category_root, "category_root")
        if not self.capabilities:
            raise ValueError("capabilities 不能为空")
        normalized_capabilities = tuple(item.strip() for item in self.capabilities)
        if any(not item for item in normalized_capabilities):
            raise ValueError("capabilities 不能包含空值")
        if len(set(normalized_capabilities)) != len(normalized_capabilities):
            raise ValueError("capabilities 不能包含重复值")
        if self.custom_node_catalog_path is not None:
            _require_stripped_text(
                self.custom_node_catalog_path, "custom_node_catalog_path"
            )
        duplicated_dependency_ids: set[str] = set()
        seen_dependency_ids: set[str] = set()
        for dependency in self.dependencies:
            if dependency.node_pack_id == self.node_pack_id:
                raise ValueError("dependencies 不能依赖自身")
            if dependency.node_pack_id in seen_dependency_ids:
                duplicated_dependency_ids.add(dependency.node_pack_id)
            seen_dependency_ids.add(dependency.node_pack_id)
        if duplicated_dependency_ids:
            duplicated_text = ", ".join(sorted(duplicated_dependency_ids))
            raise ValueError(f"dependencies 存在重复 node_pack_id: {duplicated_text}")
        return self


class CustomNodeCatalogDocument(BaseModel):
    """描述节点包提供的自定义节点目录文件。

    字段：
    - format_id：当前自定义节点目录文件的格式版本。
    - payload_contracts：节点包声明的 payload 规则 列表。
    - node_definitions：节点包声明的 NodeDefinition 列表。
    - metadata：附加元数据。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    format_id: Literal[CUSTOM_NODE_CATALOG_FORMAT] = CUSTOM_NODE_CATALOG_FORMAT
    payload_contracts: tuple[WorkflowPayloadContract, ...] = ()
    node_definitions: tuple[NodeDefinition, ...] = ()
    metadata: dict[str, object] = Field(default_factory=dict)
