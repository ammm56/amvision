"""正式 Preview 上传及独立 worker：原值检查与显式测试标定投影。"""

from contextlib import contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image

from tests.integration.metrology3d.published_support import published_system
from tests.integration.metrology3d.published_client import wait_for
from tests.test_metrology3d_raster_io import encode
from tests.test_workflow_raster_input_inspection import documents


@contextmanager
def sample_stream(complete):
    """原始文件只读，未配置完整样本时只跳过该项，不伪装全量验证。"""
    if complete:
        name = os.environ.get("AMVISION_TIFF_SAMPLE")
        if not name:
            pytest.skip("设置 AMVISION_TIFF_SAMPLE 指向完整胶条 TIFF")
        path = Path(name)
        with path.open("rb") as stream:
            yield stream, path.stat().st_size, (9000, 19950)
    else:
        content = encode(np.arange(35, dtype="u2").reshape(5, 7), "tiff")
        with BytesIO(content) as stream:
            yield stream, len(content), (7, 5)


@pytest.mark.parametrize("complete", [False, True], ids=["small", "complete-tiff"])
@pytest.mark.parametrize("mode", ["sample-range", "explicit-range", "calibrated-node"])
def test_file_inspection_upload_worker_and_cleanup(tmp_path, complete, mode):
    """HTTP 文件入口、真实未保存图与正式检查处理器，输入结束后回收。"""
    template, app = documents()
    explicit_range = mode == "explicit-range"
    if mode == "calibrated-node":
        from tests.integration.metrology3d.test_raster_published import raster_documents
        from tests.test_metrology3d_raster_conversion import specification

        # 测试倾斜坐标与尺度，不将这些数值固化为实际相机标定。
        template, app = raster_documents(spec=specification(
            value_scale=0.002, value_offset=-64,
            validity=dict(invalid_raw_values=[0], minimum=None, maximum=None),
            projection=dict(kind="orthographic-height", origin=[1, 2, 3],
                            column_direction=[0.6, 0, 0.8], row_direction=[0, 1, 0],
                            height_direction=[-0.8, 0, 0.6], column_step=0.01, row_step=0.02),
        ), file_format="tiff")
    if explicit_range:
        template.nodes[0].parameters["overview_range"] = dict(
            minimum=32000 if complete else 10,
            maximum=34200 if complete else 20,
        )
    with (
        sample_stream(complete) as (stream, size, shape),
        published_system(tmp_path) as system,
    ):
        session = system.call(
            "POST",
            "/preview-sessions",
            status=201,
            json=dict(
                project_id="project-1",
                application_id=app.application_id,
                editor_session_id="raster-file-check",
            ),
        )
        sid = session["session_id"]
        manager = system.client.app.state.workflow_preview_sessions
        owner = manager._sessions[sid].principal_id
        manager.subscribe(sid, owner)
        try:
            upload = system.call(
                "POST",
                f"/preview-sessions/{sid}/inputs/file",
                status=201,
                params=dict(byte_length=size, file_name="input.tiff"),
                content=iter(lambda: stream.read(262144), b""),
            )
            assert manager.buffers.stats()["bytes"] == 0
            system.call(
                "POST",
                f"/preview-sessions/{sid}/runs",
                status=202,
                json=dict(
                    request_id=str(uuid4()),
                    document_revision="r1",
                    application=app.model_dump(mode="json"),
                    template=template.model_dump(mode="json"),
                    input_ids={"cloud": [upload["input_id"]]},
                    execution_scope=dict(kind="node", target_node_id="raster") if mode == "calibrated-node" else dict(
                        kind="node-input", target_node_id="raster", input_port="file"
                    ),
                ),
            )

            def finished():
                run = manager._sessions[sid].run
                return (
                    run
                    if run
                    and run["state"] not in {"accepted", "running"}
                    and not manager.pool._active
                    else None
                )

            run = wait_for(finished, timeout=180)
            assert run["state"] == "succeeded", run
            displays = list(manager._sessions[sid].displays.values())
            assert len(displays) == 1, displays
            if mode == "calibrated-node":
                from tests.test_metrology3d_preview import decode
                import tifffile

                body = displays[0]["payload"]
                if body.get("paged"):
                    with manager.buffers.borrow(sid, body["value_descriptor"]["blob_id"]) as content:
                        body = json.loads(bytes(content))
                assert body["type"] == "point-cloud-preview" and body["state"] == "ready"
                assert displays[0]["output_port"] == "cloud.editor-preview"
                assert body["source_point_count"] == shape[0] * shape[1]
                arrays = decode(body)
                ids = arrays["source_indices"][:, 0].astype(np.int64)
                assert 0 < len(ids) <= 1000
                if complete:
                    source = tifffile.memmap(os.environ["AMVISION_TIFF_SAMPLE"], mode="r")
                    try:
                        raw = source.reshape(-1)[ids].astype("float64")
                    finally:
                        source._mmap.close()
                else:
                    raw = ids.astype("float64")
                assert np.all(raw != 0)
                expected = np.array([1., 2., 3.]) + (ids % shape[0])[:, None] * .01 * np.array([.6, 0, .8])
                expected += (ids // shape[0])[:, None] * .02 * np.array([0, 1, 0])
                expected += (raw * .002 - 64)[:, None] * np.array([-.8, 0, .6])
                np.testing.assert_allclose(arrays["positions"], expected, atol=0.0001, rtol=0)
                assert manager.buffers.stats()["file_bytes"] == 0
                assert manager.buffers.stats()["pins"] == 0
                return
            facts = displays[0]["payload"]["value"]
            assert (facts["width"], facts["height"]) == shape
            assert facts["content_length"] == size and facts["dtype"] == "uint16"
            assert facts["structure_checked"] and not facts["pixels_checked"]
            assert facts["calibration_applied"] is False
            overview = facts["overview"]
            assert 0 < overview["sample_count"] <= 1000
            assert overview["zero_is_invalid"] is False
            assert overview["sample_min"] == 0
            if explicit_range:
                assert overview["normalization"] == "explicit-raw-range"
                assert overview["display_min"] == (32000 if complete else 10)
                assert overview["display_max"] == (34200 if complete else 20)
            else:
                assert overview["display_min"] == overview["sample_min"]
                assert overview["display_max"] == overview["sample_max"]
            image = displays[0]["payload"]["image"]
            assert image["transport_kind"] == "preview-memory"
            with manager.buffers.borrow(sid, image["blob_id"]) as view:
                with Image.open(BytesIO(bytes(view))) as decoded:
                    assert decoded.size == (overview["width"], overview["height"])
                    assert np.ptp(np.asarray(decoded)) > 0
            if complete:
                assert (
                    facts["content_sha256"]
                    == "9eb5635e3b400e42b50f08e4eb236e5625038aed860e58d27511e805e625c8a9"
                )
            assert manager.buffers.stats()["file_bytes"] == 0
            assert manager.buffers.stats()["pins"] == 0
        finally:
            system.call("DELETE", f"/preview-sessions/{sid}", status=204)
            # 会话释放不关闭共享常驻 worker；隔离测试必须在所有分支收尾。
            manager.close()
            wait_for(
                lambda: all(slot.process is None for slot in manager.pool._slots),
                timeout=30,
            )
            assert manager.buffers.stats() == dict(
                blocks=0, bytes=0, file_bytes=0, pins=0, reserved_bytes=0
            )
