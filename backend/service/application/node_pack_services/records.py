"""本地服务控制记录。单一控制者持有整机写锁，原子替换版本化 JSON。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend.service.application.errors import ServiceConfigurationError


class Model(BaseModel):
    """拒绝未知字段，避免旧版本静默覆盖新格式。"""

    model_config = ConfigDict(extra="forbid")


class Create(Model):
    """新建请求，操作编号用于丢包重查，默认不启动。"""

    operation_id: UUID
    project_id: str = Field(min_length=1, max_length=128)
    pack_id: str = Field(min_length=1, max_length=128)
    service_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    config: dict = Field(default_factory=dict)
    expected_generation: int | None = Field(default=None, ge=0, strict=True, description="确认时目标节点包的启用代次")


class Change(Model):
    """操作前必须匹配控制版本和配置修订，只有配置操作可修改参数。"""

    operation_id: UUID
    project_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1)
    config_revision: int = Field(ge=1)
    action: Literal["configure", "start", "stop"]
    config: dict | None = None
    capabilities: list[str] = Field(default_factory=list)
    expected_generation: int | None = Field(default=None, ge=0, strict=True, description="确认时目标节点包的启用代次，停机忽略")


class Status(Model):
    """公开状态只包含身份、版本、意图、恢复及退出信息。"""

    instance_id: str
    project_id: str
    name: str
    pack_id: str
    service_id: str
    version: int = 1
    config_revision: int = 1
    generation: int = 0
    desired: bool = False
    state: Literal["stopped", "starting", "running", "stopping", "unconfirmed", "backoff", "blocked"] = "stopped"
    failures: int = 0
    retry_at: float = 0
    last_ready_at: float | None = None
    released_at: float | None = None
    reason: str | None = None


class Instance(Model):
    """私有配置、授权范围、依赖身份和受管组的出生凭证。"""

    status: Status
    config: dict
    schema_version: int
    digests: dict[str, str] = Field(default_factory=dict)
    actor: str = ""
    provider: str = ""
    capabilities: list[str] = Field(default_factory=list)
    scope_path: str | None = None
    group_id: str | None = None


class Receipt(Model):
    """管理操作回执，保留启动或停止受理时的状态。"""

    fingerprint: str
    result: Status
    actor: str
    action: str
    timestamp: float


class Registry(Model):
    """服务实例与管理幂等回执在一个提交点保存。"""

    format_id: Literal["amvar.node-pack-services.v1"] = "amvar.node-pack-services.v1"
    instances: dict[str, Instance] = Field(default_factory=dict)
    operations: dict[str, Receipt] = Field(default_factory=dict)


class BusinessReceipt(Model):
    """跨重启业务去重记录，未确认的调用禁止重发。"""

    fingerprint: str
    capability: str
    request_id: str
    generation: int
    result: dict | None = None


def load(path: Path, model: type[Model]) -> Model | None:
    """首次使用允许缺失，其他解析错误阻断写入。"""
    try:
        return model.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (ValueError, OSError) as exc:
        raise ServiceConfigurationError("后台服务记录不可读") from exc


def save(path: Path, model: Model) -> None:
    """临时文件同目录刷盘，替换失败不覆盖原记录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix("." + uuid4().hex + ".tmp")
    try:
        with staging.open("xb") as stream:
            stream.write(model.model_dump_json().encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staging, path)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        staging.unlink(missing_ok=True)
