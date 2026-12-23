"""工作台界面描述、资产白名单和配对身份。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.contracts.nodes.node_pack_manifest import (
    CustomNodeCatalogDocument,
    NodePackManifest,
    _normalize_version_range,
)
from backend.nodes.node_pack_archive import Identifier, content_digest, read_document
from backend.nodes.node_pack_snapshot import Artifact, Digest, fingerprint
from backend.service.application.errors import ServiceConfigurationError

Capability = Literal[
    "models.deployments.open", "tasks.detail.open", "workflows.editor.open",
    "deployments.select", "resources.select", "resources.read", "images.view", "roi.edit",
    "tasks.progress",
    "preview.start", "preview.control", "preview.cancel", "widget.send",
]

# 扩展声明只能要求平台已定义的精确权限，不接受通配符和任意新权限。
PageScope = Literal[
    "annotations:read", "annotations:write", "annotations:review", "annotations:run",
    "annotations:publish", "annotations:manage", "workflows:read", "workflows:invoke",
    "workflows:write", "projects:files:read", "projects:delete", "models:read", "models:write",
    "datasets:read", "datasets:write", "tasks:read", "tasks:write", "auth:read", "auth:write",
    "system:read", "node-packs:manage",
]
Label = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[^\x00-\x1f\x7f]+$")]


class _Document(BaseModel):
    """不接受未知字段或隐式类型转换。"""

    model_config = ConfigDict(strict=True, extra="forbid")


DeviceState = Literal[
    "connecting", "idle", "leased", "checking", "backoff", "blocked", "released", "stopping", "closed",
]


class StateText(_Document):
    """仅展示可读名称和说明，不改变设备状态。"""

    label: Label
    hint: str = Field(min_length=1, max_length=512)


class MaintenanceAction(StateText):
    """可操作的前置状态、确认文字与预期结束状态。"""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    states: list[DeviceState] = Field(min_length=1, max_length=9)
    resultState: DeviceState
    confirmation: Label


class Maintenance(_Document):
    """专属维护操作必须绑定本包后端声明和本次启用身份。"""

    nodeType: Identifier
    provider: Label
    states: dict[DeviceState, StateText] = Field(default_factory=dict)
    actions: list[MaintenanceAction] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def validate_actions(self) -> Maintenance:
        """同一提供方每种操作只有一个确认流程。"""
        if self.provider.strip() != self.provider or len({a.id for a in self.actions}) != len(self.actions):
            raise ValueError("设备提供方名称或操作声明无效")
        return self


class Pairing(_Document):
    """版本范围和一种明确的后端身份白名单。"""

    versionRange: str
    match: Literal["content", "contract"]
    contentSha256: list[Digest] | None = None
    contractSha256: list[Digest] | None = None

    @model_validator(mode="after")
    def validate_rule(self) -> Pairing:
        """精确内容、接口匹配互斥。"""
        SpecifierSet(_normalize_version_range(self.versionRange))
        content = self.match == "content"
        if (not (self.contentSha256 if content else self.contractSha256)
                or (self.contractSha256 if content else self.contentSha256) is not None):
            raise ValueError("配对规则必须指定唯一的摘要列表")
        return self


class Asset(_Document):
    """工作台只以键访问可执行模块和样式。"""

    key: Literal["entry", "style"]
    file: Identifier
    mediaType: Literal["text/javascript", "text/css"]
    size: int = Field(gt=0, le=8 * 1024 * 1024)
    sha256: Digest


class Contribution(_Document):
    """限定到本包单个节点或参数的界面贡献。"""

    kind: Literal["parameterEditor", "inspector", "previewReview", "previewDisplay", "resultView", "appWidget"]
    nodeType: Identifier
    parameter: Identifier | None = None
    exportId: Identifier

    @model_validator(mode="after")
    def validate_target(self) -> Contribution:
        """参数编辑器必需字段名，其余挂载点属于整节点。"""
        if (self.kind == "parameterEditor") != bool(self.parameter):
            raise ValueError("界面挂载点与参数不匹配")
        return self


class ExtensionPage(_Document):
    """本包命名空间中的页面，使用视图工厂、内嵌面板或显式导航按钮之一。"""

    id: Identifier
    title: Label
    group: Label | None = None
    scopes: list[PageScope] = Field(default_factory=list)
    exportId: Identifier | None = None
    panel: Literal["deployments.select", "resources.select", "images.view", "roi.edit", "tasks.progress"] | None = None
    open: Literal["models.deployments.open", "tasks.detail.open", "workflows.editor.open"] | None = None
    options: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_page(self) -> ExtensionPage:
        """页面必须能唯一解析，不允许隐式执行导航。"""
        if (not self.title.strip() or (self.group is not None and not self.group.strip())
                or len(set(self.scopes)) != len(self.scopes)
                or sum(bool(x) for x in (self.exportId, self.panel, self.open)) != 1):
            raise ValueError("页面名称、权限或入口声明无效")
        return self


class Extension(_Document):
    """独立发布的工作台声明，纯宿主复用可省略资产与脚本。"""

    format_id: Literal["amvision.node-pack-ui.v1"]
    id: Identifier
    version: str
    workbenchApi: str
    hostCapabilities: list[Capability] = Field(default_factory=list)
    backend: Pairing
    assets: list[Asset] = Field(default_factory=list, max_length=2)
    contributions: list[Contribution] = Field(default_factory=list, max_length=1024)
    pages: list[ExtensionPage] = Field(default_factory=list, max_length=64)
    maintenance: Maintenance | None = None

    def validate_assets(self, directory: Path) -> None:
        """校验本地入口格式和重复挂载。脚本仍按管理员授权的受信代码处理。"""
        if Version("1.2") not in SpecifierSet(_normalize_version_range(self.workbenchApi)):
            raise ValueError("工作台版本不兼容")
        slots = {(c.kind, c.nodeType, c.parameter) for c in self.contributions}
        keys = {a.key for a in self.assets}
        widgets = any(item.kind == "appWidget" for item in self.contributions)
        if widgets and self.backend.match != "content":
            raise ValueError("现场控件必须精确匹配后端内容")
        if "widget.send" in self.hostCapabilities and not widgets:
            raise ValueError("发送现场值需要声明现场控件")
        needs_script = self.contributions or any(page.exportId for page in self.pages)
        if self.backend.match != "content" and (self.maintenance or any(
                name.startswith("preview.") for name in self.hostCapabilities)):
            raise ValueError("设备维护与调试控制必须精确匹配后端内容")
        if (len(slots) != len(self.contributions) or len(keys) != len(self.assets)
                or len(set(self.hostCapabilities)) != len(self.hostCapabilities)
                or len({page.id for page in self.pages}) != len(self.pages)
                or any((page.open or page.panel) not in self.hostCapabilities for page in self.pages if not page.exportId)
                or ((needs_script or "style" in keys) and "entry" not in keys)):
            raise ValueError("界面重复注册、能力未声明或缺少入口")
        for asset in self.assets:
            script = asset.key == "entry"
            if (asset.mediaType != ("text/javascript" if script else "text/css")
                    or not asset.file.endswith((".js", ".mjs") if script else ".css")):
                raise ValueError("界面资源格式不符")
            text = (directory / asset.file).read_text(encoding="utf8")
            # Vue 运行时内置的 SVG/MathML 命名空间是标识符，不会访问网络。
            if script:
                for namespace in ("http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink",
                                  "http://www.w3.org/1999/xhtml", "http://www.w3.org/1998/Math/MathML"):
                    for quote in ('"', "'", "`"):
                        text = text.replace(f"{quote}{namespace}{quote}", quote + quote)
                # Vue 生产版本在异常信息中拼接的文档说明，限定完整模板和一个变量。
                text = re.sub(
                    r"`https://vuejs\.org/error-reference/\#runtime-\$\{[A-Za-z_$][A-Za-z0-9_$]*\}`",
                    '""',
                    text,
                )
            # 匹配独立的 url(...)，避免把本地 Blob 的 createObjectURL / revokeObjectURL 当作外部引用。
            if re.search(r"""\bimport\b|\bexport\s*[^;]*?\bfrom\s*['"]|https?:|\burl\s*\(|sourceMappingURL""",
                         text, re.IGNORECASE):
                raise ValueError("界面必须使用单文件离线资源")

    def matches(self, backend: Artifact, directory: Path) -> bool:
        """检查版本、节点和参数归属。强制复核的后端仅接受内容摘要。"""
        if content_digest(directory) != backend.digest:
            raise ServiceConfigurationError("后端文件与登记摘要不匹配")
        manifest = NodePackManifest.model_validate(read_document(directory / "manifest.json"))
        if (self.id != manifest.node_pack_id or
                Version(manifest.version) not in SpecifierSet(_normalize_version_range(self.backend.versionRange))):
            return False
        catalog = CustomNodeCatalogDocument.model_validate(read_document(directory / manifest.custom_node_catalog_path))
        nodes = {node.node_type_id: node for node in catalog.node_definitions}
        interactive = False
        for item in self.contributions:
            node = nodes.get(item.nodeType)
            if not node or (item.parameter and item.parameter not in node.parameter_schema.get("properties", {})):
                return False
            if item.kind == "appWidget":
                display = node.metadata.get("display_v1")
                if not isinstance(display, dict) or not display.get("widget") or "ui.preview" not in node.capability_tags:
                    return False
                interactive |= bool(display.get("event_input"))
        if "widget.send" in self.hostCapabilities and not interactive:
            return False
        if any(name.startswith("preview.") for name in self.hostCapabilities):
            reviewed = {item.nodeType for item in self.contributions if item.kind == "previewReview"}
            targets = {item.nodeType for item in self.contributions if item.kind in {"parameterEditor", "inspector"}}
            if not reviewed.intersection(targets) or any(
                nodes[key].metadata.get("requires_preview_review") is not True
                for key in reviewed.intersection(targets)
            ):
                return False
        if self.maintenance:
            node = nodes.get(self.maintenance.nodeType)
            actions = node.metadata.get("device_actions") if node else None
            if (self.backend.match != "content" or not isinstance(actions, list)
                    or node.metadata.get("device_provider") != self.maintenance.provider
                    or any(a.id not in actions for a in self.maintenance.actions)):
                return False
        if self.backend.match == "content":
            return backend.digest in self.backend.contentSha256
        if any(
            node.metadata.get("requires_execution_review") or node.metadata.get("requires_preview_review")
            for node in nodes.values()
        ):
            return False
        return contract_digest(catalog) in self.backend.contractSha256


def contract_digest(catalog: CustomNodeCatalogDocument) -> str:
    """接口 v1 保留端口、参数、资源和操作策略，排除版本及展示标签。"""
    nodes = {
        node.node_type_id: node.model_dump(mode="json", exclude={
            "display_name", "description", "version", "node_pack_version", "implementation_identity",
        })
        for node in catalog.node_definitions
    }
    return fingerprint({
        "format_id": "amvision.node-pack-ui-contract.v1",
        "nodes": nodes,
        "payloads": sorted([p.model_dump(mode="json") for p in catalog.payload_contracts], key=fingerprint),
    })


def read_extension(directory: Path, artifact: Artifact) -> Extension:
    """每次取界面均核对完整摘要，失配后不继续使用旧入口。"""
    if content_digest(directory) != artifact.digest:
        raise ServiceConfigurationError("界面文件与登记摘要不匹配")
    return Extension.model_validate(read_document(directory / "extension.json"))
