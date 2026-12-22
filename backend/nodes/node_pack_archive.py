"""新版单包原件的静态解析与文件身份。整个过程不导入节点包代码。"""

from __future__ import annotations

import errno
import hashlib
import json
import re
import shutil
import stat
import time
import unicodedata
import zlib
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Annotated, BinaryIO, Literal
from zipfile import BadZipFile, ZipFile

from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field

from backend.contracts.nodes.node_pack_manifest import (
    IncompleteDependency,
    NodePackManifest,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_pack_lifecycle import (
    NODE_PACK_MAX_ARCHIVE_BYTES,
    NODE_PACK_MAX_COMPRESSION_RATIO,
    NODE_PACK_MAX_FILES,
    NODE_PACK_MAX_MEMBER_BYTES,
    NODE_PACK_MAX_MEMBER_PATH_LENGTH,
    NODE_PACK_MAX_UNCOMPRESSED_BYTES,
)
from backend.nodes.node_pack_snapshot import Artifact, Digest, Part, fingerprint
from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
from backend.service.infrastructure.filesystem.atomic_files import rename_path_with_retry

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]
DESCRIPTORS: dict[Part, str] = {"backend": "manifest.json", "ui": "extension.json"}


class Descriptor(BaseModel):
    """单侧版本、描述符相对路径及原始字节摘要。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    version: str
    file: str
    sha256: Digest


class Distribution(BaseModel):
    """发行身份由发布者、包 ID 和发布编号共同约束。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    format_id: Literal["amvision.node-pack-distribution.v1"]
    id: Identifier
    publisherId: Identifier
    releaseId: Identifier
    backend: Descriptor | None = None
    ui: Descriptor | None = None


@dataclass(frozen=True)
class Archive:
    """暂存区内的已校验原件、发行索引与各部分的目录和内容索引。"""

    original: Path
    distribution: Distribution
    directories: dict[Part, Path]
    artifacts: dict[Part, Artifact]


def _unique(pairs: list[tuple[str, object]]) -> dict:
    """重复键使不同解析器产生歧义，所有层级均拒绝。"""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 键重复")
    return obj


def read_document(path: Path) -> dict:
    """只读有界 UTF-8 JSON 对象，拒绝非有限数及重复字段。"""
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("描述文件过大")
    value = json.loads(path.read_text(encoding="utf8"), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise TypeError("描述文件必须为对象")
    fingerprint(value)
    return value


def file_digest(path: Path) -> str:
    """计算单个普通文件摘要，拒绝硬链接或目录重定向。"""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve() != path.absolute():
        raise ServiceConfigurationError("制品文件必须是独立普通文件")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _files(directory: Path) -> list[dict]:
    """以部分目录为根，按规范化路径排序，描述符也计入内容身份。"""
    if not directory.is_dir() or directory.resolve() != directory.absolute():
        raise ServiceConfigurationError("节点包目录不存在或已重定向")
    records = []
    for path in directory.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ServiceConfigurationError("制品中不允许链接")
        if not path.is_dir():
            records.append({"file": path.relative_to(directory).as_posix(), "size": path.stat().st_size, "sha256": file_digest(path)})
    return sorted(records, key=lambda item: item["file"])


def content_digest(directory: Path) -> str:
    """对包含描述符的完整部件计算稳定内容身份。"""
    return fingerprint(_files(directory))


def _member_name(name: str) -> str:
    """只接受跨平台单义相对路径，含 Windows 设备名和 NTFS 数据流检查。"""
    if len(name) > NODE_PACK_MAX_MEMBER_PATH_LENGTH or unicodedata.normalize("NFC", name) != name:
        raise ValueError("文件路径不规范")
    for part in name.split("/"):
        if (not part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
                or part.lower() in {"node_modules", "__pycache__", ".git", "setup.py"}
                or part.startswith(".") or part.lower().endswith((
                    ".zip", ".whl", ".tar", ".gz", ".7z", ".pyc", ".pyo", ".pth", ".exe", ".bat", ".cmd",
                    ".ps1", ".msi", ".key", ".pem", ".p12", ".pfx", ".log", ".vue", ".map",
                ))):
            raise ValueError("文件名不安全或包含非发布文件")
    return name


def _extract(source: Path, staging: Path) -> None:
    """限时解压到新目录，按实际读取量复核大小和压缩比。"""
    deadline = time.monotonic() + 120
    with ZipFile(source) as archive:
        members = archive.infolist()
        total = sum(member.file_size for member in members)
        if len(members) > NODE_PACK_MAX_FILES or total > NODE_PACK_MAX_UNCOMPRESSED_BYTES:
            raise ValueError("包超过容量限制")
        if total > shutil.disk_usage(staging).free:
            raise InvalidRequestError("节点包展开空间不足")
        seen = set()
        spellings = {}
        for member in members:
            directory = member.is_dir()
            name = _member_name(member.orig_filename.removesuffix("/") if directory else member.orig_filename)
            mode = stat.S_IFMT(member.external_attr >> 16)
            if (mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                    or member.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or member.flag_bits & 1 or name.casefold() in seen
                    or member.file_size > NODE_PACK_MAX_MEMBER_BYTES
                    or member.file_size > member.compress_size * NODE_PACK_MAX_COMPRESSION_RATIO):
                raise ValueError("ZIP 含特殊、重复或超限成员")
            if name != "distribution.json" and name.split("/")[0] not in DESCRIPTORS:
                raise ValueError("ZIP 含未声明部分")
            seen.add(name.casefold())
            target = staging / name
            for component in (target, *target.relative_to(staging).parents):
                key = component.as_posix()
                if spellings.setdefault(key.casefold(), key) != key:
                    raise ValueError("ZIP 路径大小写冲突")
            if directory:
                if member.file_size:
                    raise ValueError("目录不能包含数据")
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            with archive.open(member) as stream, target.open("xb") as output:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > member.file_size or time.monotonic() > deadline:
                        raise ValueError("ZIP 读取超限")
                    output.write(chunk)
            if size != member.file_size:
                raise ValueError("ZIP 长度不符")


def check_storage_error(error: OSError) -> None:
    """区分安装库故障与不合法的 ZIP，不在响应中暴露本机路径。"""
    code = getattr(error, "winerror", None)
    if error.errno == errno.ENOSPC or code in {39, 112}:
        raise ServiceConfigurationError("节点包安装库磁盘空间不足，请释放空间") from error
    if isinstance(error, PermissionError) or error.errno == errno.EROFS or code in {5, 32, 33}:
        raise ServiceConfigurationError("节点包安装库访问受限，请检查文件占用及目录权限") from error


def copy_archive(stream: BinaryIO, destination: Path) -> str:
    """限量复制原件并返回上传字节摘要，后续处理不再依赖请求流。"""
    stream.seek(0)
    digest = hashlib.sha256()
    with destination.open("xb") as output:
        while chunk := stream.read(1024 * 1024):
            if output.tell() + len(chunk) > NODE_PACK_MAX_ARCHIVE_BYTES:
                raise InvalidRequestError("节点包原件超过 256 MiB")
            digest.update(chunk)
            output.write(chunk)
    return digest.hexdigest()


def parse_archive(original: Path, archive_sha256: str) -> Archive:
    """校验发行记录、文件清单、静态节点目录与界面声明，返回候选索引。"""
    from backend.nodes.node_pack_ui import Extension

    staging = original.parent
    try:
        _extract(original, staging)
        distribution = Distribution.model_validate(read_document(staging / "distribution.json"))
        artifacts = {}
        directories = {}
        for part, filename in DESCRIPTORS.items():
            folder = staging / part
            descriptor = getattr(distribution, part)
            if descriptor is None and not folder.exists():
                continue
            if not descriptor or descriptor.file != f"{part}/{filename}" or file_digest(folder / filename) != descriptor.sha256:
                raise ValueError("描述符摘要或路径无效")
            document = read_document(folder / filename)
            Version(descriptor.version)
            if document.get("id") != distribution.id or document.get("version") != descriptor.version:
                raise ValueError("包 ID 或版本不符")
            files = _files(folder)
            payload = [item for item in files if item["file"] != filename]
            declared = document.get("files" if part == "backend" else "assets", [])
            expected = [{key: item[key] for key in ("file", "size", "sha256")} for item in declared]
            if payload != sorted(expected, key=lambda item: item["file"]):
                raise ValueError("清单文件、长度或摘要不符")
            artifact = Artifact(digest=fingerprint(files), archive_sha256=archive_sha256)
            if part == "backend":
                manifest = NodePackManifest.model_validate(document)
                manifest.require_sdk()
                if not manifest.module or not manifest.module.isidentifier():
                    raise ValueError("模块名无效")
                if manifest.custom_node_catalog_path not in {item["file"] for item in payload}:
                    raise ValueError("目录文件未声明")
                read_document(folder / manifest.custom_node_catalog_path)
                dest = staging / "custom_nodes" / manifest.module
                dest.parent.mkdir()
                rename_path_with_retry(folder, dest)
                folder = dest
                _, catalog = LocalNodePackLoader(dest.parent).validate_node_pack_directory(dest)
                if not catalog or not catalog.node_definitions:
                    raise ValueError("后端缺少节点定义")
                artifact.module = manifest.module
                artifact.node_types = sorted(node.node_type_id for node in catalog.node_definitions)
                artifact.dependencies = sorted(dep.node_pack_id for dep in manifest.dependencies)
            else:
                Extension.model_validate(document).validate_assets(folder)
            artifacts[part] = artifact
            directories[part] = folder
        if not artifacts:
            raise ValueError("发布内容为空")
        return Archive(original, distribution, directories, artifacts)
    except IncompleteDependency as exc:
        raise InvalidRequestError(
            "节点包依赖声明不完整", details={"reason": "incomplete_dependency", "provider": exc.provider},
        ) from exc
    except (BadZipFile, ValueError, KeyError, TypeError, RuntimeError, EOFError, RecursionError,
            zlib.error, OSError, ServiceConfigurationError) as exc:
        if isinstance(exc, OSError):
            check_storage_error(exc)
        raise InvalidRequestError(
            "节点包 ZIP、描述文件或内容校验失败",
            details={"reason": "invalid_distribution", "issue": str(exc) if type(exc) is ValueError else type(exc).__name__},
        ) from exc
