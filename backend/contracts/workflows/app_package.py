"""完整应用包 v2。包内使用局部编号，目标项目重新分配资源身份。"""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .cloud_package import WorkflowAppDocument
from .devices import DeviceSettings


class PackageModel(BaseModel):
    """未知字段不得被静默舍弃。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class PackageSample(PackageModel):
    """显式样本的查找条件和内容摘要，不保存原库主键或本机路径。"""

    file_name: str
    split: str
    sha256: str = Field(pattern="^[0-9a-f]{64}$")


class DatasetExportScopeV1(PackageModel):
    """各草稿、发布版本内按节点保存的导出范围。"""

    node_id: str
    categories: dict[str, str]
    splits: list[Literal["train", "val", "test"]]
    pose: str
    samples: dict[str, PackageSample] = Field(max_length=1000)
    options_sha256: str = Field(pattern="^[0-9a-f]{64}$")


class PackageVersion(PackageModel):
    """发布快照以及还原时需要核对的公开契约。"""

    key: str
    display_version: str = Field(min_length=1, max_length=128)
    release_notes: str = Field(max_length=4096)
    document: WorkflowAppDocument
    contract: dict[str, Any]


class PackageRuntime(PackageModel):
    """实例指向包内的版本，策略在目标项目重新匹配。"""

    key: str
    version: str
    display_name: str
    request_timeout_seconds: int = Field(gt=0)
    heartbeat_interval_seconds: int = Field(gt=0)
    heartbeat_timeout_seconds: int = Field(gt=0)
    execution_policy_id: str | None = None


class PackageTrigger(PackageModel):
    """仅保存触发的声明配置，不接受启停状态或进度。"""

    key: str
    runtime: str
    entry_id: str | None = Field(min_length=1, max_length=256)
    display_name: str
    trigger_kind: str
    submit_mode: Literal["sync", "async"]
    transport_config: dict
    match_rule: dict
    input_binding_mapping: dict
    result_mapping: dict
    default_execution_metadata: dict
    ack_policy: str
    result_mode: str
    reply_timeout_seconds: int | None
    debounce_window_ms: int | None
    idempotency_key_path: str | None


class AppPackage(PackageModel):
    """完整文档树。每种成员的列表序号同时决定文件名和引用键。"""

    application: WorkflowAppDocument
    versions: list[PackageVersion]
    runtimes: list[PackageRuntime]
    triggers: list[PackageTrigger]
    dependencies: dict[str, list[dict]]

    @model_validator(mode="after")
    def validate_links(self) -> Self:
        """拒绝重复编号、跨包引用和孤立入口。"""
        for kind in ("version", "runtime", "trigger"):
            for index, item in enumerate(getattr(self, kind + "s"), 1):
                if item.key != f"{kind}-{index}":
                    raise ValueError("应用包成员编号不连续")
        versions = {item.key for item in self.versions}
        runtimes = {item.key for item in self.runtimes}
        if any(item.version not in versions for item in self.runtimes):
            raise ValueError("运行实例引用的发布版本缺失")
        if any(item.runtime not in runtimes for item in self.triggers):
            raise ValueError("触发入口引用的运行实例缺失")
        return self


class ExportSelection(PackageModel):
    """空列表为明确排除，省略时全选。"""

    application_id: str = Field(min_length=1)
    revision: str = Field(min_length=64, max_length=64)
    runtimes: list[str] | None = None
    triggers: list[str] | None = None


class ImportOptions(PackageModel):
    """导入时只接受资源映射、已确认的独立连接与触发配置。"""

    display_name: str = Field(min_length=1, max_length=128)
    mappings: dict[str, str] = Field(default_factory=dict)
    confirmed_devices: dict[str, DeviceSettings] = Field(default_factory=dict)
    triggers: list[PackageTrigger] | None = None
    # 只接受本次检查的完整差异摘要，环境变化需要重新确认。
    accepted_node_changes: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
