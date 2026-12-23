"""本机节点包安装库，唯一提交点为 active.json。"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, Literal
from uuid import UUID, uuid4

from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.nodes.core_catalog import get_core_workflow_node_definitions
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_archive import (
    Archive,
    Identifier,
    check_storage_error,
    content_digest,
    copy_archive,
    file_digest,
    parse_archive,
)
from backend.nodes.node_pack_candidate import validate_candidate
from backend.nodes.node_pack_diagnostics import related_issues
from backend.nodes.node_pack_leases import pack_usage
from backend.nodes.node_pack_snapshot import (
    Package,
    Part,
    Pointer,
    Release,
    Snapshot,
    fingerprint,
)
from backend.nodes.node_pack_ui import read_extension
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceConfigurationError,
    ServiceError,
)
from backend.service.infrastructure.filesystem.atomic_files import (
    rename_path_with_retry,
    replace_path_with_retry,
)

_LOGGER = logging.getLogger(__name__)
_STAGING_NAME = re.compile(r"candidate-[0-9a-f]{32}-[a-z0-9_]{8}")


class Change(BaseModel):
    """一次只修改一个包。显式列出部分，回滚按部分指定版本。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["install", "upgrade", "enable", "disable", "rollback", "uninstall"]
    node_pack_id: Identifier
    parts: list[Part] = Field(min_length=1, max_length=2)
    enabled: bool | None = None
    versions: dict[Part, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_action(self) -> Change:
        """拒绝重复部分和不明确的目标。"""
        if len(set(self.parts)) != len(self.parts):
            raise ValueError("部分不能重复")
        if self.enabled is not None and self.action not in {"install", "upgrade", "rollback"}:
            raise ValueError("当前操作不接受 enabled")
        if self.versions and self.action not in {"upgrade", "rollback"}:
            raise ValueError("仅升级和回滚可指定已安装的目标版本")
        if (self.versions or self.action == "rollback") and set(self.versions) != set(self.parts):
            raise ValueError("必须按部分指定目标版本")
        return self


@dataclass
class _Plan:
    """同一基准上的候选、影响范围、静态检查结果与待验证目录。"""

    before: Snapshot
    after: Snapshot
    affected: set[str]
    ui_only: bool
    overrides: dict[str, Path]
    blockers: list
    archive: Archive | None
    dependency_issues: list[dict]

    @property
    def leases(self) -> set[str]:
        """无有效变更只归档。界面单独切换不争用生产锁。"""
        if self.ui_only:
            return {"ui:" + key for key in self.affected}
        return self.affected.union("ui:" + key for key in self.affected)


def _write(path: Path, data: dict) -> None:
    """同卷临时文件落盘后原子替换，避免并发读取半份状态。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix("." + uuid4().hex + ".tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False).encode())
            stream.flush()
            os.fsync(stream.fileno())
        replace_path_with_retry(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _now() -> str:
    """记录 UTC 审计时间。"""
    return datetime.now(UTC).isoformat()


def _select(
    package: Package, change: Change, archive: Archive | None, actor: str, *, development: bool = False,
) -> None:
    """只写深拷贝的候选。卸载保留发布记录和归属，撤销该侧的历史选择权。"""
    if archive:
        dist = archive.distribution
        if (dist.id != change.node_pack_id or package.publisher_id not in ("", dist.publisherId)
                or not set(change.parts).issubset(archive.artifacts)):
            raise InvalidRequestError("发布者、包或目标部分与原件不匹配")
        package.publisher_id = dist.publisherId
        sha = next(iter(archive.artifacts.values())).archive_sha256
        versions = {part: getattr(dist, part).version for part in archive.artifacts}
        # 只允许开发时直接切换当前版本。预存不能暗中修改生效内容或历史版本。
        rebuild = {
            part for part in change.parts
            if development and (change.action == "upgrade" or change.enabled)
            and package.select(part).version == versions[part]
        }
        for part, artifact in archive.artifacts.items():
            if part in rebuild:
                continue
            for previous in package.releases.values():
                if (part in previous.versions and Version(previous.versions[part]) == Version(versions[part])
                        and artifact.digest != previous.digests[part]):
                    raise ResourceConflictError("同一版本不可替换内容", details={"reason": "immutable_version"})
        release_id = dist.releaseId
        original = package.releases.get(release_id)
        if rebuild and original and original.archive_sha256 != sha:
            # 用内容区分同一发布编号的开发构建，保留旧原件、快照和操作记录。
            release_id = f"dev-{sha}"
        release = package.releases.setdefault(release_id, Release(
            archive_sha256=sha, versions=versions, digests={k: a.digest for k, a in archive.artifacts.items()},
            installed_at=_now(), installed_by=actor,
        ))
        if release.archive_sha256 != sha:
            raise ResourceConflictError("同一发布编号不可替换原件")
        release.installed_parts = sorted(set(release.installed_parts).union(change.parts))
    for part in change.parts:
        side = package.select(part)
        if side.version is None and change.action != "install":
            raise ResourceNotFoundError("目标部分尚未安装")
        if archive:
            version = versions[part]
            if change.action == "upgrade" and part not in rebuild and Version(version) <= Version(side.version):
                raise InvalidRequestError("升级要求更高版本")
            prepare = change.action == "install" and side.version is not None and not change.enabled
            side.versions[version] = archive.artifacts[part]
            if part == "backend":
                package.owned_nodes = sorted(set(package.owned_nodes).union(archive.artifacts[part].node_types))
            if prepare:
                continue
            side.version = version
        elif change.action in {"upgrade", "rollback"}:
            if change.versions[part] not in side.versions:
                raise ResourceNotFoundError("指定历史版本未安装")
            if change.action == "upgrade" and Version(change.versions[part]) <= Version(side.version):
                raise InvalidRequestError("升级要求更高版本")
            side.version = change.versions[part]
        elif change.action == "uninstall":
            side.version = None
            side.versions.clear()
            side.enabled = False
            for release in package.releases.values():
                if part in release.installed_parts:
                    release.installed_parts.remove(part)
        else:
            side.enabled = change.action == "enable"
        if change.enabled is not None:
            side.enabled = change.enabled


class NodePackInstallation:
    """管理一个持久根。impact 提供项目占用。"""

    def __init__(
        self, root: Path, *,
        impact: Callable[[Snapshot, Snapshot, set[str], bool], dict] | None = None,
        development: bool = False,
    ) -> None:
        """root 为 .amvision-node-packs 的父目录。"""
        self.root = Path(root).resolve()
        self.store = self.root / ".amvision-node-packs"
        self.active = self.store / "active.json"
        self.operations = self.store / "operations"
        self.journal = self.operations / "pending.json"
        self.impact = impact
        self.development = development

    def initialize(self) -> Snapshot:
        """空库建零号指针。已有代次缺失指针时禁止重新初始化。"""
        # 已完成安装的库只需读锁，可与实例选版共享。建库和异常恢复仍需排他锁。
        with pack_usage(self.root, ["@control"]):
            if self.active.is_file() and not self.journal.exists():
                state = self.read()
                self._cleanup_staging()
                return state
        with pack_usage(self.root, ["@control"], exclusive=True):
            if Pointer.read(self.root) is None:
                empty = Snapshot()
                pointer = Pointer.of(empty)
                if self.journal.exists() or any(
                    f != pointer.path(self.root) for f in (self.store / "generations").glob("*.json")
                ):
                    raise ServiceConfigurationError("安装库缺少生效指针")
                _write(pointer.path(self.root), empty.model_dump())
                _write(self.active, pointer.model_dump())
            state = self._recover()
        self._cleanup_staging()
        return state

    def _cleanup_staging(self) -> None:
        """启动时回收意外退出留下的候选。活跃上传或占用中的文件留到下次启动。"""
        directory = self.store / "staging"
        try:
            with pack_usage(self.root, ["@staging"], exclusive=True):
                if not directory.is_dir() or directory.resolve() != directory:
                    return
                for path in directory.iterdir():
                    if not _STAGING_NAME.fullmatch(path.name):
                        continue
                    try:
                        if path.is_dir() and path.resolve() == path and not path.is_symlink():
                            shutil.rmtree(path)
                    except OSError:
                        _LOGGER.warning("暂时无法清理节点包候选 %s", path.name, exc_info=True)
        except ResourceConflictError:
            return
        except OSError:
            _LOGGER.warning("暂时无法检查节点包暂存目录", exc_info=True)

    def read(self) -> Snapshot:
        """只读取经指针核验的快照，不扫描目录。"""
        pointer = Pointer.read(self.root)
        if pointer is None:
            raise ServiceConfigurationError("节点包安装库未初始化或缺少生效指针")
        return pointer.load(self.root)

    def _receipt(self, operation_id: UUID) -> Path:
        """仅使用规范 UUID 定位回执。"""
        return self.operations / f"{UUID(str(operation_id))}.json"

    def _recover(self) -> Snapshot:
        """写锁内按实际指针对账。只补回执，不重放启停或注册操作。"""
        state = self.read()
        if self.journal.exists():
            try:
                record = json.loads(self.journal.read_bytes())
                path = self._receipt(record["operation_id"])
                receipt = json.loads(path.read_bytes())
                if (record["format_id"] != "amvision.node-pack-operation.v2"
                        or record["status"] != "preparing" or record["before"] == record["after"]
                        or not isinstance(receipt, dict)):
                    raise ValueError("无效的事务记录")
            except (ValueError, KeyError, TypeError, OSError) as error:
                raise ServiceConfigurationError("节点包变更日志或回执损坏或不可读") from error
            actual = Pointer.of(state).snapshot
            if actual == record["after"]:
                status = "succeeded"
            elif actual == record["before"]:
                status = "failed"
            else:
                raise ServiceConfigurationError("变更日志与生效指针不一致")
            # 准备回执先于候选注册写入。若最终回执已落盘，只清理日志，保留原完成时间。
            if receipt.get("status") == "preparing":
                if receipt != {k: v for k, v in record.items() if k != "registration"}:
                    raise ServiceConfigurationError("节点包变更日志与准备回执不一致")
                record.update(status=status, generation=state.generation, completed_at=_now())
                _write(path, record)
            elif not receipt.get("completed_at") or receipt != dict(
                record, status=status, generation=state.generation, completed_at=receipt["completed_at"],
            ):
                raise ServiceConfigurationError("节点包变更日志与最终回执不一致")
            self.journal.unlink()
        return state

    def operation(self, operation_id: UUID, actor: str) -> dict:
        """只有原操作者可以读取操作回执。"""
        path = self._receipt(operation_id)
        if path.is_file():
            record = json.loads(path.read_bytes())
            if record["actor"] == actor:
                if record["status"] == "preparing":
                    try:
                        with pack_usage(self.root, ["@control", f"@operation:{operation_id}"], exclusive=True):
                            state = self._recover()
                            record = self._close_interrupted(path, state)
                    except ResourceConflictError:
                        # 操作进程仍在工作，返回登记中的回执。
                        pass
                return record
        raise ResourceNotFoundError("未找到节点包操作")

    @staticmethod
    def _close_interrupted(path: Path, state: Snapshot) -> dict:
        """已持有操作锁且对账完成，仍在准备的请求必然没有提交。"""
        record = json.loads(path.read_bytes())
        if record["status"] == "preparing":
            record.update(status="failed", generation=state.generation, completed_at=_now())
            _write(path, record)
        return record

    @contextmanager
    def _stage(self, change: Change, archive: BinaryIO | None) -> Iterator[Archive | None]:
        """暂存和静态检查不持有控制锁。"""
        if (change.action in {"install", "upgrade"} and not change.versions) != (archive is not None):
            raise InvalidRequestError("安装和文件升级必须提供单个 ZIP，其他操作不接受文件")
        if archive is None:
            yield None
            return
        directory = self.store / "staging"
        with pack_usage(self.root, ["@staging"]):
            if directory.resolve() != directory:
                raise ServiceConfigurationError("节点包暂存目录不能重定向")
            try:
                directory.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(
                    dir=directory, prefix=f"candidate-{uuid4().hex}-", ignore_cleanup_errors=True,
                ) as temp:
                    original = Path(temp) / "source.zip"
                    yield parse_archive(original, copy_archive(archive, original))
            except OSError as exc:
                check_storage_error(exc)
                raise

    def _verify_selection(self, change: Change, package: Package) -> None:
        """复核本地选版目标，包括尚未启用或配对的部分。损坏部分仍允许停用和卸载。"""
        if not change.versions and change.action != "enable":
            return
        for part in change.parts:
            artifact = package.select(part).current
            try:
                if content_digest(artifact.directory(self.root, part)) != artifact.digest:
                    raise ValueError("摘要不匹配")
            except (OSError, ValueError, ServiceConfigurationError) as exc:
                raise ServiceConfigurationError("节点包目标版本与登记摘要不匹配", details={
                    "reason": "selection_integrity", "node_pack_id": change.node_pack_id,
                    "part": part, "version": package.select(part).version,
                }) from exc

    def _plan(self, change: Change, actor: str, archive: Archive | None) -> _Plan:
        """在内存构造新组合。独立后端升级可使旧界面等待配对。"""
        before = self.read()
        after = before.model_copy(deep=True)
        after.generation += 1
        key = change.node_pack_id
        package = after.packages.setdefault(key, Package())
        _select(package, change, archive, actor, development=self.development)
        self._verify_selection(change, package)
        folders = {
            p: archive.directories[p] for p in change.parts
            if package.select(p).current == archive.artifacts[p]
        } if archive else {}
        overrides = {key: folders["backend"]} if "backend" in folders else {}
        ui_only = before.digests() == after.digests()
        affected = {key} if ui_only else before.affected(key) | after.affected(key)
        blockers = []
        if package.backend.current:
            claimed = {node.node_type_id for node in get_core_workflow_node_definitions()}
            for other, existing in before.packages.items():
                if other != key:
                    claimed.update(existing.owned_nodes)
                    if (package.runtime and existing.runtime
                            and package.runtime.module.casefold() == existing.runtime.module.casefold()):
                        blockers.append("module_conflict")
            if claimed.intersection(package.owned_nodes):
                blockers.append("node_owner_conflict")
        # 仅预存时不改变当前配对，也不要求旧界面已经匹配当前后端。
        if not (change.action == "install" and not change.enabled):
            package.bound = False
            if package.runtime and package.ui.enabled:
                try:
                    ui_dir = folders.get("ui") or package.ui.current.directory(self.root, "ui")
                    extension = read_extension(ui_dir, package.ui.current)
                except (ServiceConfigurationError, ValueError, OSError):
                    # 独立后端可继续恢复，损坏的旧界面保持未绑定，显式启用仍需完整校验。
                    if "ui" in change.parts:
                        raise
                else:
                    backend_dir = folders.get("backend") or package.runtime.directory(self.root, "backend")
                    package.bound = extension.matches(package.runtime, backend_dir)
                    if not package.bound and "ui" in change.parts:
                        blockers.append("ui_incompatible")
        old = before.packages.get(key, Package()).extension
        if ui_only and (old.digest if old else None) == (package.extension.digest if package.extension else None):
            affected = set()
        # 禁用后又启用同一内容也必须撤销旧授权，不影响未变更包和纯暂存。
        for changed in affected:
            after.packages[changed].activation = after.generation
        dependency_issues = []
        # 已启用包再次启用时，摘要可能不变，但宿主依赖可能已经变化。
        check_current = (
            "backend" in change.parts and package.runtime is not None
            and (change.action != "install" or change.enabled)
        )
        if not ui_only or (affected and package.extension) or check_current:
            loader = LocalNodePackLoader(self.root)
            try:
                loader.load_snapshot(after, overrides)
                checked = affected | ({key} if check_current else set())
                for failed in sorted(checked.intersection(loader.load_errors)):
                    blockers.append({"reason": "backend_unavailable", "node_pack_id": failed})
                dependency_issues.extend(related_issues(loader.load_diagnostics, checked, blocking=True))
                NodeCatalogRegistry(node_pack_loader=loader).get_catalog_snapshot()
            except (ServiceError, ValueError):
                blockers.append("catalog_invalid")
        if "backend" in change.parts and change.action in {"install", "upgrade", "rollback"}:
            version = archive.distribution.backend.version if archive else package.backend.version
            if not package.runtime or version != package.backend.version:
                # 只在副本模拟启用目标版本，同时检查它对现有消费方的影响。预存不改变实际租约。
                staged = after.model_copy(deep=True)
                staged.packages[key].backend.version = version
                staged.packages[key].backend.enabled = True
                loader = LocalNodePackLoader(self.root)
                loader.load_snapshot(staged, {key: archive.directories["backend"]} if archive else {})
                dependency_issues.extend(related_issues(loader.load_diagnostics, staged.affected(key), blocking=False))
        return _Plan(before, after, affected, ui_only, overrides, blockers, archive, dependency_issues)

    def _check(self, plan: _Plan, change: Change, actor: str, expires: int) -> dict:
        """预检和提交调用同一影响检查，确认令牌绑定操作者、原件及影响。"""
        impact = self.impact(plan.before, plan.after, plan.affected, plan.ui_only) if self.impact and plan.affected else {}
        package = plan.after.packages[change.node_pack_id]
        preview = {
            "generation": plan.before.generation, "change": change.model_dump(),
            "before": Pointer.of(plan.before).snapshot, "affected_pack_ids": sorted(plan.affected),
            "archive_sha256": next(iter(plan.archive.artifacts.values())).archive_sha256 if plan.archive else None,
            "impact": impact, "blockers": [*plan.blockers, *impact.get("blockers", [])],
            "dependency_issues": plan.dependency_issues,
            "versions": {part: package.select(part).version for part in ("backend", "ui")},
            "ui_bound": package.bound, "expires_at": expires,
        }
        preview["expected_revision"] = f"{expires}.{fingerprint([actor, preview])}"
        return preview

    def preview(self, change: Change, actor: str, archive: BinaryIO | None = None) -> dict:
        """预检不导入包代码，不产生安装记录。"""
        with self._stage(change, archive) as candidate:
            plan = self._plan(change, actor, candidate)
            preview = self._check(plan, change, actor, int(time.time()) + 900)
            # 预检仅短时探测。提交阶段在相同排他锁内复核，不把自己误判为使用者。
            preview["warnings"] = []
            try:
                with pack_usage(self.root, plan.leases, exclusive=True):
                    pass
            except ResourceConflictError as exc:
                field = "warnings" if change.action in {"disable", "uninstall"} else "blockers"
                preview[field].append({"reason": "runtime_in_use", **exc.details})
            return preview

    def _register(self, change: Change, plan: _Plan) -> str:
        """仅对实际切换或已安装包的候选升级做进程验证，未满足依赖的预存版本等待启用时复核。"""
        key = change.node_pack_id
        package = plan.after.packages[key]
        if not plan.ui_only and package.runtime:
            validate_candidate(self.root, plan.after, plan.overrides, plan.affected)
            return "verified"
        if not (plan.archive and "backend" in change.parts and change.action == "install"
                and package.backend.current.digest != plan.archive.artifacts["backend"].digest):
            return "not_required"
        staged = plan.after.model_copy(deep=True)
        staged.packages[key].backend.version = plan.archive.distribution.backend.version
        staged.packages[key].backend.enabled = True
        overrides = {key: plan.archive.directories["backend"]}
        if any(item["node_pack_id"] == key for item in plan.dependency_issues):
            return "deferred"
        validate_candidate(self.root, staged, overrides, {key})
        return "verified"

    def _publish(self, archive: Archive, parts: list[Part]) -> None:
        """按摘要去重，禁止覆盖已登记目录或损坏原件。"""
        digest = next(iter(archive.artifacts.values())).archive_sha256
        original = self.store / "originals" / f"{digest}.zip"
        original.parent.mkdir(parents=True, exist_ok=True)
        if not original.exists():
            rename_path_with_retry(archive.original, original)
        if file_digest(original) != digest:
            raise ServiceConfigurationError("归档原件摘要变化")
        for part in parts:
            artifact = archive.artifacts[part]
            target = artifact.directory(self.root, part)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                rename_path_with_retry(archive.directories[part], target)
            if content_digest(target) != artifact.digest:
                raise ServiceConfigurationError("归档文件与候选内容不符")

    def _confirm(self, plan: _Plan, change: Change, actor: str, revision: str) -> None:
        """提交前重新检查有效期、基准快照和全项目影响。"""
        expires = revision.partition(".")[0]
        if not expires.isdigit() or len(expires) > 12 or int(expires) < time.time():
            raise ResourceConflictError("预检已失效", details={"reason": "revision_changed"})
        preview = self._check(plan, change, actor, int(expires))
        if self.read() != plan.before or revision != preview["expected_revision"]:
            raise ResourceConflictError("版本或影响已变化，请重新预检", details={"reason": "revision_changed"})
        if preview["blockers"]:
            raise ResourceConflictError("节点包变更受阻", details={
                "blockers": preview["blockers"], "dependency_issues": plan.dependency_issues,
            })

    def commit(
        self, change: Change, actor: str, archive: BinaryIO | None = None, *,
        operation_id: UUID, expected_revision: str,
    ) -> dict:
        """在锁外完成候选注册，锁内复核并只提交一次，幂等重试返回原回执。"""
        path = self._receipt(operation_id)
        with self._stage(change, archive) as candidate, pack_usage(
            self.root, [f"@operation:{operation_id}"], exclusive=True
        ):
            sha = next(iter(candidate.artifacts.values())).archive_sha256 if candidate else None
            signature = fingerprint([actor, change.model_dump(), sha, expected_revision])
            with pack_usage(self.root, ["@control"], exclusive=True):
                current = self._recover()
                if path.exists():
                    receipt = self._close_interrupted(path, current)
                    if receipt["actor"] != actor:
                        raise ResourceNotFoundError("未找到节点包操作")
                    if receipt["signature"] != signature:
                        raise ResourceConflictError("操作编号已用于其他请求")
                    return receipt
            plan = self._plan(change, actor, candidate)
            self._confirm(plan, change, actor, expected_revision)
            key = change.node_pack_id
            package = plan.after.packages[key]
            pointer = Pointer.of(plan.after)
            record = {
                "format_id": "amvision.node-pack-operation.v2", "operation_id": str(operation_id),
                "actor": actor, "signature": signature, "change": change.model_dump(),
                "before": Pointer.of(plan.before).snapshot, "after": pointer.snapshot,
                "archive_sha256": sha, "started_at": _now(), "status": "preparing",
                "versions": {"ui": package.ui.version, "backend": package.backend.version},
            }
            _write(path, record)
            try:
                record["registration"] = self._register(change, plan)
                with pack_usage(self.root, ["@control"], exclusive=True):
                    self._recover()
                    self._confirm(plan, change, actor, expected_revision)
                    _write(self.journal, record)
                    try:
                        with pack_usage(self.root, plan.leases, exclusive=True):
                            self._confirm(plan, change, actor, expected_revision)
                            if candidate:
                                self._publish(candidate, change.parts)
                            else:
                                self._verify_selection(change, package)
                            _write(pointer.path(self.root), plan.after.model_dump())
                            pointer.load(self.root)
                            _write(self.active, pointer.model_dump())
                    except Exception:
                        self._recover()
                        raise
                    self._recover()
            except Exception:
                # 提交后若回执写入失败，保留日志供恢复，绝不误记为失败。
                if not self.journal.exists():
                    self._close_interrupted(path, self.read())
                raise
            return self.operation(operation_id, actor)
