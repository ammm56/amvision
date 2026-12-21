"""节点包的不可变制品、活动组合和原子提交指针。读取过程不导入扩展代码。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.service.application.errors import ServiceConfigurationError

Digest = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Part = Literal["backend", "ui"]


def fingerprint(value: object) -> str:
    """给稳定的 JSON 表示计算内容身份。"""
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()


class _Record(BaseModel):
    """持久化结构按版本严格读取，遇到新字段不得覆盖。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class Artifact(_Record):
    """制品的归档身份及静态索引。目录只用摘要定位，不拼接外部包 ID。"""

    digest: Digest
    archive_sha256: Digest
    module: str = ""
    node_types: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)

    def directory(self, root: Path, part: Part) -> Path:
        """从持久根目录解析实际文件，禁止链接逃逸。"""
        base = root / ".amvision-node-packs" / "versions" / part / self.digest
        if part == "backend":
            if not self.module.isidentifier():
                raise ServiceConfigurationError("无效的节点包模块目录")
            base = base / "custom_nodes" / self.module
        if base.resolve() != base or not base.is_relative_to(root):
            raise ServiceConfigurationError("节点包归档目录不允许重定向")
        return base


class Selection(_Record):
    """分别保留安装版本、请求启用状态和可回滚的历史。"""

    version: str | None = None
    enabled: bool = False
    versions: dict[str, Artifact] = Field(default_factory=dict)

    @property
    def current(self) -> Artifact | None:
        """取得选中制品，卸载时返回空值。"""
        return self.versions[self.version] if self.version is not None else None

    @model_validator(mode="after")
    def check_selection(self) -> Selection:
        """拒绝无法定位的选中版本。"""
        if (self.version is None and self.enabled) or (
            self.version is not None and self.version not in self.versions
        ):
            raise ValueError("节点包选中版本缺失")
        return self


class Release(_Record):
    """本机接收的原始发布物，分别登记实际附带及获准下载的部分。"""

    archive_sha256: Digest
    versions: dict[Part, str]
    digests: dict[Part, Digest]
    installed_parts: list[Part] = Field(default_factory=list)
    installed_by: str
    installed_at: str
    source: Literal["local"] = "local"


class Package(_Record):
    """后端和界面可独立启停，界面额外要求已验证配对。"""

    backend: Selection = Field(default_factory=Selection)
    ui: Selection = Field(default_factory=Selection)
    bound: bool = False
    publisher_id: str = ""
    releases: dict[str, Release] = Field(default_factory=dict)
    owned_nodes: list[str] = Field(default_factory=list)
    # 最近一次实际生效组合切换的代次。旧快照缺省为 0，序列化时省略以保留校验值。
    activation: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)

    def select(self, part: Part) -> Selection:
        """定位指定部分。"""
        return self.backend if part == "backend" else self.ui

    @property
    def runtime(self) -> Artifact | None:
        """停用或移除的后端不贡献任何节点。"""
        return self.backend.current if self.backend.enabled else None

    @property
    def extension(self) -> Artifact | None:
        """运行时只暴露有效授权和匹配的界面。"""
        return self.ui.current if self.ui.enabled and self.bound and self.runtime else None


class Snapshot(_Record):
    """一次提交涉及的所有包，包含卸载后的归属和版本记录。"""

    format_id: Literal["amvision.installed-node-packs.v1"] = "amvision.installed-node-packs.v1"
    generation: int = Field(default=0, ge=0)
    packages: dict[str, Package] = Field(default_factory=dict)

    def digests(self) -> dict[str, str]:
        """有效后端指纹与 UI、未启用版本及归档历史无关。"""
        return {key: part.digest for key, pack in self.packages.items() if (part := pack.runtime)}

    def affected(self, pack_id: str) -> set[str]:
        """返回当前有效的反向依赖闭包，含目标本身。"""
        result = {pack_id}
        while True:
            more = {
                key for key, pack in self.packages.items()
                if pack.runtime and result.intersection(pack.runtime.dependencies)
            } - result
            if not more:
                return result
            result.update(more)


class Pointer(_Record):
    """单一提交点。小文件独立于版本库大小，供跨进程核对。"""

    generation: int = Field(ge=0)
    snapshot: Digest
    runtime: Digest

    @classmethod
    def read(cls, root: Path) -> Pointer | None:
        """缺少初次初始化记录时返回空值，损坏时禁止回退到目录扫描。"""
        try:
            return cls.model_validate_json((root / ".amvision-node-packs" / "active.json").read_bytes())
        except FileNotFoundError:
            return None
        except (ValueError, OSError) as error:
            raise ServiceConfigurationError("节点包生效指针损坏或不可读") from error

    @classmethod
    def of(cls, state: Snapshot) -> Pointer:
        """绑定完整组合和后端集合。"""
        return cls(generation=state.generation, snapshot=fingerprint(state.model_dump()),
                   runtime=fingerprint(state.digests()))

    def path(self, root: Path) -> Path:
        """不可变快照地址。"""
        return root / ".amvision-node-packs" / "generations" / (self.snapshot + ".json")

    def load(self, root: Path) -> Snapshot:
        """核对指针和快照，损坏时禁止继续提交或装载。"""
        try:
            state = Snapshot.model_validate_json(self.path(root).read_bytes())
            if self != Pointer.of(state):
                raise ValueError("快照校验失败")
            return state
        except (OSError, ValueError) as error:
            raise ServiceConfigurationError("节点包生效快照损坏或不可读") from error
