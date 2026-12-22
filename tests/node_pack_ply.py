"""可在无源码的发行物中运行的点云夹具。"""

from io import BytesIO


def publish(storage, content, *, project_id="test"):
    """真实不可变对象，不用 fake success storage。"""
    metadata = storage.write_immutable_stream(
        object_prefix=f"projects/{project_id}/results/cloud",
        source_stream=BytesIO(content),
        media_type="application/octet-stream",
        extension="bin",
    ).metadata
    return {
        "transport_kind": "storage",
        "storage_ref": "object-store",
        "object_key": metadata.object_key,
        "file_name": "cloud.bin",
        "media_type": metadata.media_type,
        "content_length": metadata.content_length,
        "checksum_algorithm": "sha256",
        "checksum": metadata.checksum,
        "immutable_version": metadata.immutable_version,
    }


def ply(
    body=b"0 -0 3\n4 5 6\n",
    fields="property float x\nproperty float y\nproperty float z\n",
    encoding="ascii",
    count=2,
):
    """独立生成已知格式夹具，不用被测 writer 定义期望。"""
    return (
        f"ply\nformat {encoding} 1.0\nelement vertex {count}\n{fields}end_header\n".encode()
        + body
    )
