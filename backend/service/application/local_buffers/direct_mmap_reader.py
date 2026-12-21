"""LocalBuffer 固定 arena 的跨独立进程直接访问器。"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from time import perf_counter
from typing import Any, Iterator

from backend.contracts.buffers import BufferLease, BufferRef, FrameRef
from backend.service.application.errors import InvalidRequestError
from backend.service.application.local_buffers.broker_settings import (
    LocalBufferBrokerSettings,
)
from backend.service.application.local_buffers.output_checksum import (
    OutputChecksum,
    copy_with_crc32,
    crc32_ieee,
)
from backend.service.infrastructure.local_buffers.mmap_buffer_arena import (
    LocalBufferArenaError,
    MmapBufferArenaConfig,
    MmapBufferArenaExternalAccess,
)


class DirectMmapLocalBufferReader:
    """在 deployment worker 内按 descriptor identity 零复制读取图片。

    文件位置只由受信任的 Broker 配置推导。每次读取都先取得 reader guard，
    再校验 arena id、broker epoch、descriptor generation、extent 和状态；
    调用方必须让 acquire view context 覆盖完整消费过程。
    """

    def __init__(
        self,
        settings: LocalBufferBrokerSettings | dict[str, Any],
        *,
        root_dir: str | Path | None = None,
        shared_access: MmapBufferArenaExternalAccess | None = None,
    ) -> None:
        """打开或复用固定 arena 的非 owner 访问器。"""

        self.settings, self.root_dir = _normalize_settings(settings, root_dir=root_dir)
        config = _build_config(self.settings, root_dir=self.root_dir)
        if shared_access is not None and shared_access.config != config:
            raise ValueError("共享 LocalBuffer mmap access 的配置不匹配")
        self._access = shared_access or MmapBufferArenaExternalAccess(config)
        self._owns_access = shared_access is None

    def accepts_arena(self, arena_id: str) -> bool:
        """返回 locator 是否属于 backend 主 arena。"""

        return self._access.accepts_arena(arena_id)

    @property
    def shared_access(self) -> MmapBufferArenaExternalAccess:
        """返回供同一进程 writer 复用的受控 mmap access。"""

        return self._access

    @contextmanager
    def acquire_buffer_ref_view(
        self,
        buffer_ref: BufferRef,
    ) -> Iterator[memoryview]:
        """持有 reader guard 并暴露精确 BufferRef view。"""

        try:
            with self._access.acquire_reader_view(buffer_ref) as view:
                yield view
        except LocalBufferArenaError as error:
            raise InvalidRequestError(str(error)) from error

    @contextmanager
    def acquire_frame_ref_view(self, frame_ref: FrameRef) -> Iterator[memoryview]:
        """持有 reader guard 并暴露精确 FrameRef view。"""

        try:
            with self._access.acquire_reader_view(frame_ref) as view:
                yield view
        except LocalBufferArenaError as error:
            raise InvalidRequestError(str(error)) from error

    def read_buffer_ref(self, buffer_ref: BufferRef) -> bytes:
        """显式复制 BufferRef；高性能链路使用 acquire_buffer_ref_view。"""

        with self.acquire_buffer_ref_view(buffer_ref) as view:
            return bytes(view)

    def read_frame_ref(self, frame_ref: FrameRef) -> bytes:
        """显式复制 FrameRef；高性能链路使用 acquire_frame_ref_view。"""

        with self.acquire_frame_ref_view(frame_ref) as view:
            return bytes(view)

    def read_owned_buffer_ref_view(self, buffer_ref: BufferRef) -> memoryview:
        """为持有 lease 所有权的 Workflow cache 返回直接只读 view。"""

        try:
            return self._access.read_owned_view(buffer_ref)
        except LocalBufferArenaError as error:
            raise InvalidRequestError(str(error)) from error

    def read_owned_frame_ref_view(self, frame_ref: FrameRef) -> memoryview:
        """为持有 frame 所有权的 Workflow cache 返回直接只读 view。"""

        try:
            return self._access.read_owned_view(frame_ref)
        except LocalBufferArenaError as error:
            raise InvalidRequestError(str(error)) from error

    def get_health_summary(self) -> dict[str, object]:
        """返回 direct mmap reader 健康摘要。"""

        return {
            "connected": True,
            "transport": "direct-readonly-mmap",
            "arena_id": self.settings.arena_id,
        }

    def close(self) -> None:
        """关闭当前进程的 arena mappings。"""

        if self._owns_access:
            self._access.close()


class DirectMmapLocalBufferWriter:
    """在 writer guard 内写入 backend 主 arena 的预分配 lease。"""

    def __init__(
        self,
        settings: LocalBufferBrokerSettings | dict[str, Any],
        *,
        root_dir: str | Path | None = None,
        shared_access: MmapBufferArenaExternalAccess | None = None,
    ) -> None:
        """打开或复用固定 arena 的非 owner 访问器。"""

        self.settings, self.root_dir = _normalize_settings(settings, root_dir=root_dir)
        config = _build_config(self.settings, root_dir=self.root_dir)
        if shared_access is not None and shared_access.config != config:
            raise ValueError("共享 LocalBuffer mmap access 的配置不匹配")
        self._access = shared_access or MmapBufferArenaExternalAccess(config)
        self._owns_access = shared_access is None

    def write_lease_bytes(
        self,
        *,
        lease: BufferLease,
        content: bytes | bytearray | memoryview,
        expected_checksum: int | None = None,
        compute_checksum: bool = False,
    ) -> OutputChecksum | None:
        """在 lease 的 writer guard 内写入 content。

        expected_checksum 指定已有源 CRC，compute_checksum 则在复制时计算并返回源 CRC。
        两种校验写入都要求足额覆盖，且写完后必须在 guard 内独立回读整帧。
        """

        if compute_checksum and expected_checksum is not None:
            raise ValueError("LocalBuffer 只能选择一种源 CRC 获取方式")
        normalized = memoryview(content)
        try:
            if normalized.nbytes <= 0:
                raise InvalidRequestError("LocalBuffer 结果图片不能为空")
            if lease.state != "writing":
                raise InvalidRequestError(
                    "LocalBuffer 结果图片 lease 不是 writing 状态",
                    details={"lease_id": lease.lease_id, "state": lease.state},
                )
            if normalized.nbytes > lease.content_length:
                raise InvalidRequestError(
                    "LocalBuffer 结果图片超出预分配 extent",
                    details={
                        "lease_id": lease.lease_id,
                        "reserved_content_length": lease.content_length,
                        "content_length": normalized.nbytes,
                    },
                )
            if (compute_checksum or expected_checksum is not None) and normalized.nbytes != lease.content_length:
                raise InvalidRequestError("LocalBuffer 校验写入要求完整覆盖 lease")
            try:
                with self._access.acquire_writer_view(lease) as target:
                    result = None
                    if compute_checksum:
                        result = copy_with_crc32(normalized, target)
                        expected_checksum = result.value
                    else:
                        target[: normalized.nbytes] = normalized
                    if expected_checksum is not None:
                        started = perf_counter()
                        if crc32_ieee(target) != expected_checksum:
                            raise InvalidRequestError("LocalBuffer 结果图片写入后 CRC 校验失败")
                        if result is not None:
                            result = OutputChecksum(
                                result.value, result.seconds, perf_counter() - started
                            )
                    return result
            except LocalBufferArenaError as error:
                raise InvalidRequestError(str(error)) from error
        finally:
            normalized.release()

    def accepts_lease(self, lease: BufferLease) -> bool:
        """返回 lease 是否属于 backend 主 arena。"""

        return self._access.accepts_arena(lease.arena_id)

    def close(self) -> None:
        """关闭当前进程的 arena mappings。"""

        if self._owns_access:
            self._access.close()


def open_direct_mmap_local_buffer_access(
    settings: LocalBufferBrokerSettings | dict[str, Any],
    *,
    root_dir: str | Path | None = None,
) -> MmapBufferArenaExternalAccess:
    """为同一 client 打开一个可由 reader/writer 共用的 mmap access。"""

    normalized, normalized_root = _normalize_settings(settings, root_dir=root_dir)
    return MmapBufferArenaExternalAccess(
        _build_config(normalized, root_dir=normalized_root)
    )


def _normalize_settings(
    settings: LocalBufferBrokerSettings | dict[str, Any],
    *,
    root_dir: str | Path | None,
) -> tuple[LocalBufferBrokerSettings, Path]:
    """拆分 Broker 几何与由 local_memory 提供的受信 root。"""

    if isinstance(settings, LocalBufferBrokerSettings):
        normalized = settings
        raw_root = root_dir
    else:
        payload = dict(settings)
        raw_root = root_dir or payload.pop("buffers_root", None)
        normalized = LocalBufferBrokerSettings.model_validate(payload)
    if raw_root is None or not str(raw_root).strip():
        raise ValueError("Direct LocalBuffer mmap 需要 local_memory root_dir")
    return normalized, Path(raw_root).resolve()


def _build_config(
    settings: LocalBufferBrokerSettings,
    *,
    root_dir: Path,
) -> MmapBufferArenaConfig:
    """把应用配置收敛为唯一固定 arena layout。"""

    return MmapBufferArenaConfig(
        root_dir=root_dir,
        arena_id=settings.arena_id,
        arena_size_bytes=settings.arena_size_bytes,
        min_block_size_bytes=settings.min_block_size_bytes,
        max_allocation_bytes=settings.max_allocation_bytes,
        huge_reserve_bytes=settings.huge_reserve_bytes,
        reader_guard_slots=settings.reader_guard_slots,
        flush_on_write=settings.flush_on_write,
        revocation_grace_seconds=settings.revocation_grace_seconds,
    )
