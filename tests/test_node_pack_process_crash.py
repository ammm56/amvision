"""在隔离子进程中不执行 finally 直接退出，验证提交点和独立暂存区的回收。"""

from __future__ import annotations

import errno
import os
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from amvar_node_sdk.examples.build import build
from backend.nodes import node_pack_installation as installation
from backend.nodes.node_pack_installation import NodePackInstallation
from backend.service.application.errors import ResourceNotFoundError
from tests.test_node_pack_installation import PACK, _change

_EXIT = 86


def _interrupt(root: Path, phase: str, operation: UUID, revision: str) -> None:
    """只在专用子进程模拟意外退出。每个写入使用真实原子替换和落盘实现。"""
    manager = NodePackInstallation(root)
    write = installation._write

    def intercept(path: Path, payload: dict) -> None:
        """按写入阶段在独立进程中注入崩溃。"""
        if phase == "before_receipt" and path == manager._receipt(operation):
            os._exit(_EXIT)
        write(path, payload)
        if path == manager.active:
            point = "activated"
        elif path == manager.journal:
            point = "journal"
        elif path == manager._receipt(operation):
            point = "prepared" if payload["status"] == "preparing" else "completed"
        else:
            point = "snapshot"
        if point == phase:
            os._exit(_EXIT)

    installation._write = intercept
    with (root / "example.gauge.zip").open("rb") as archive:
        manager.commit(_change(), "admin", archive, operation_id=operation, expected_revision=revision)


@pytest.mark.parametrize("phase", ["before_receipt", "prepared", "journal", "snapshot", "activated", "completed"])
def test_atomic_recovery_after_process_death(tmp_path: Path, phase: str) -> None:
    """重启仅按实际生效指针对账，不复用未知内容，不自动重放。"""
    provider, _ = build(tmp_path)
    archive = provider.read_bytes()
    before = NodePackInstallation(tmp_path)
    before.initialize()
    operation = uuid4()
    revision = before.preview(_change(), "admin", BytesIO(archive))["expected_revision"]
    exited = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_node_pack_process_crash",
         str(tmp_path), phase, str(operation), revision],
        check=False, timeout=90, cwd=Path(__file__).resolve().parents[1],
    )
    assert exited.returncode == _EXIT
    assert any((before.store / "staging").iterdir())
    recovered = NodePackInstallation(tmp_path)
    state = recovered.initialize()
    committed = phase in {"activated", "completed"}
    assert state.generation == int(committed) and (PACK in state.packages) is committed
    assert not recovered.journal.exists()
    if phase == "before_receipt":
        with pytest.raises(ResourceNotFoundError):
            recovered.operation(operation, "admin")
    else:
        receipt = recovered.operation(operation, "admin")
        assert receipt["status"] == ("succeeded" if committed else "failed")
        assert recovered.commit(
            _change(), "admin", BytesIO(archive), operation_id=operation, expected_revision=revision
        ) == receipt
    assert recovered.initialize() == state
    assert not list((recovered.store / "staging").iterdir())


def test_concurrent_startup_preserves_live_archive(tmp_path: Path) -> None:
    """另一管理器启动时不能清理活跃候选，也不能删除不属于本模块的内容。"""
    provider, _ = build(tmp_path)
    first = NodePackInstallation(tmp_path)
    first.initialize()
    with first._stage(_change(), BytesIO(provider.read_bytes())) as archive:
        foreign = first.store / "staging" / "other"
        foreign.mkdir()
        NodePackInstallation(tmp_path).initialize()
        assert archive.original.read_bytes() == provider.read_bytes()
    NodePackInstallation(tmp_path).initialize()
    assert foreign.is_dir()


@pytest.mark.parametrize("after_commit", [False, True])
def test_out_of_space_during_replace(tmp_path: Path, monkeypatch, after_commit: bool) -> None:
    """替换指针或成功回执时磁盘写满，空间恢复后核对真实提交点。"""
    manager = NodePackInstallation(tmp_path)
    manager.initialize()
    data = build(tmp_path)[0].read_bytes()
    identity = uuid4()
    preview = manager.preview(_change(), "admin", BytesIO(data))
    replace = installation.replace_path_with_retry
    target = manager._receipt(identity) if after_commit else manager.active

    def full(temp: Path, path: Path) -> None:
        """先允许准备回执落盘，只拒绝目标文件的最终写入。"""
        if path == target and (not after_commit or path.exists()):
            raise OSError(errno.ENOSPC, "injected")
        replace(temp, path)

    with monkeypatch.context() as patch:
        patch.setattr(installation, "replace_path_with_retry", full)
        with pytest.raises(OSError) as error:
            manager.commit(_change(), "admin", BytesIO(data), operation_id=identity,
                           expected_revision=preview["expected_revision"])
        assert error.value.errno == errno.ENOSPC
    recovered = NodePackInstallation(tmp_path)
    assert recovered.initialize().generation == int(after_commit)
    assert recovered.operation(identity, "admin")["status"] == ("succeeded" if after_commit else "failed")
    assert not list(recovered.store.rglob("*.tmp"))


def test_locked_staging_retried_on_restart(tmp_path: Path, monkeypatch) -> None:
    """无法删除的候选不能阻断只读启动，下次启动恢复清理。"""
    manager = NodePackInstallation(tmp_path)
    manager.initialize()
    candidate = manager.store / "staging" / f"candidate-{uuid4().hex}-abcdef12"
    candidate.mkdir(parents=True)

    def busy(path: Path) -> None:
        """模拟有进程持有文件。"""
        assert path == candidate
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(installation.shutil, "rmtree", busy)
        assert manager.initialize().generation == 0
        assert candidate.is_dir()
    assert manager.initialize().generation == 0
    assert not candidate.exists()


if __name__ == "__main__":
    _interrupt(Path(sys.argv[1]), sys.argv[2], UUID(sys.argv[3]), sys.argv[4])
