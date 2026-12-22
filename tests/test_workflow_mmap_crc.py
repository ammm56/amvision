"""验证单张原图分块写入、整帧回读和 owner 转交后的清理边界。"""

import sys
import zlib
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from backend.contracts.buffers import BufferRef
from backend.nodes.runtime_support import register_image_matrix
from backend.service.application.errors import InvalidRequestError
from backend.service.application.local_buffers import (
    direct_mmap_reader,
    output_checksum,
)
from backend.service.application.workflows.execution_cleanup import (
    forget_transferred_lease_cleanup,
    list_registered_execution_cleanups,
    register_local_buffer_lease_cleanup,
)
from backend.service.application.workflows.trigger_sources.output_delivery import (
    list_prepared_result_ownership_receipts,
    prepare_trigger_result_before_cleanup,
)
from tests.test_node_pack_display_isolation import _request
from tests.test_workflow_mmap_output import _metadata
from tests.test_workflow_trigger_output_delivery import _broker, _storage


@pytest.mark.parametrize("direct", [False, True])
def test_existing_buffer_uses_shared_crc_under_guard(monkeypatch, direct):
    """已有 BufferRef 在读取期内完成整图校验，无映射接口时仍按相同格式返回。"""
    from contextlib import contextmanager

    from backend.service.application.workflows.trigger_sources import output_delivery

    data = bytes(range(256)) * 1024
    events = []

    @contextmanager
    def acquire(ref):
        """记录映射有效期。"""
        events.append("open")
        with memoryview(data) as view:
            yield view
        events.append("close")

    def checksum(content):
        """只允许在读保护内使用原始映射。"""
        events.append("crc")
        if direct:
            assert content.obj is data
        return output_checksum.crc32_ieee(content)

    client = SimpleNamespace(acquire_buffer_ref_view=acquire) if direct else SimpleNamespace(
        read_buffer_ref=lambda ref: data
    )
    monkeypatch.setattr(output_delivery, "crc32_ieee", checksum)
    assert output_delivery._buffer_crc32_hex(client, object()) == f"{zlib.crc32(data):08x}"
    assert events == (["open", "crc", "close"] if direct else ["crc"])


@pytest.mark.parametrize("length", [1, 131071, 131072, 131073, 524301])
def test_crc_and_copy_match_zlib_across_block_boundaries(length):
    """长度 length 覆盖整块、短尾和多块，校验写入范围及非零初值。"""
    data = bytes(range(251)) * (length // 251 + 1)
    source = memoryview(data)[:length]
    destination = bytearray(length + 2)
    checksum = output_checksum.copy_with_crc32(source, memoryview(destination)[1:-1])
    assert destination == b"\0" + bytes(source) + b"\0"
    assert checksum.value == zlib.crc32(source)
    assert output_checksum.crc32_ieee(source, 0xFEED) == zlib.crc32(source, 0xFEED)


def test_copy_selects_codec_once_and_keeps_short_tail_on_zlib(monkeypatch):
    """用 monkeypatch 记录一次选择及整块调用，短尾须接续整块 CRC。"""
    block_size = 128 * 1024
    source = memoryview(b"x" * (2 * block_size) + b"tail")
    calls = []

    def calculate(block, value):
        """记录 block 长度并从 value 继续计算。"""
        calls.append(len(block))
        return zlib.crc32(block, value)

    def select():
        """记录本帧选择次数。"""
        calls.append("select")
        return calculate

    monkeypatch.setattr(output_checksum, "_select_crc32", select)
    result = output_checksum.copy_with_crc32(source, memoryview(bytearray(len(source))))
    assert calls == ["select", block_size, block_size]
    assert result.value == zlib.crc32(source)


@pytest.mark.parametrize("codec", [None, SimpleNamespace(deflate_crc32=lambda *args: 7)])
def test_missing_or_incompatible_codec_uses_standard_crc(monkeypatch, codec):
    """用 monkeypatch 模拟缺失或不兼容的 codec，仍执行完整校验。"""
    monkeypatch.setitem(sys.modules, "imagecodecs", codec)
    output_checksum._select_crc32.cache_clear()
    try:
        assert output_checksum._select_crc32() is zlib.crc32
    finally:
        output_checksum._select_crc32.cache_clear()


def test_late_corruption_prevents_publication_and_success_retires_old_owner(tmp_path, monkeypatch):
    """在 tmp_path 的真实 Broker 上通过 monkeypatch 损坏首块，确认末块写完后仍整帧复核。"""
    matrix = np.arange(513 * 521, dtype=np.uint8).reshape(513, 521)

    def deliver(client, metadata):
        """用 client 发布单图，保留 metadata 供检查旧 owner 清理项。"""
        request = replace(_request(None), execution_metadata=metadata)
        image = register_image_matrix(request, image_matrix=matrix)
        return prepare_trigger_result_before_cleanup(
            outputs={"single_image": image},
            output_payload_types={"single_image": "image-ref.v1"},
            execution_metadata=metadata,
            dataset_storage=_storage(tmp_path),
            local_buffer_client=client,
        )

    def corrupt_first_block(source, target):
        """复制完整 source 后再损坏 target 首字节。"""
        result = output_checksum.copy_with_crc32(source, target)
        target[0] ^= 1
        return result

    with _broker(tmp_path, capacity_units=4) as supervisor:
        client = supervisor.create_client()
        try:
            failed = _metadata()
            with monkeypatch.context() as fault:
                fault.setattr(direct_mmap_reader, "copy_with_crc32", corrupt_first_block)
                with pytest.raises(InvalidRequestError, match="CRC"):
                    deliver(client, failed)
            assert len(list_registered_execution_cleanups(failed)) == 1
            assert supervisor.get_status()["active_lease_count"] == 0

            metadata = _metadata()
            prepared = deliver(client, metadata)
            (receipt,) = list_prepared_result_ownership_receipts(prepared)
            (payload,) = prepared.physical_payloads
            assert not list_registered_execution_cleanups(metadata)
            assert payload.checksum == f"{zlib.crc32(matrix):08x}"
            ref = BufferRef.model_validate(payload.buffer_ref)
            assert client.read_buffer_ref(ref) == matrix.tobytes()

            # 模拟并发替换登记项，旧 owner 的清理不可误删新 owner。
            register_local_buffer_lease_cleanup(
                metadata, lease_id=receipt.lease_id, ownership_receipt=receipt
            )
            previous = receipt.model_copy(update={"owner_token": "0" * 32})
            forget_transferred_lease_cleanup(metadata, previous=previous, current=receipt)
            assert len(list_registered_execution_cleanups(metadata)) == 1
            assert client.conditional_release(receipt=receipt) == "released"
            assert supervisor.get_status()["active_lease_count"] == 0
        finally:
            client.close()
