"""临时 TIFF 局部显示经真实上传及独立 Preview worker，不生成持久点云。"""

from io import BytesIO
import json
import os
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
import tifffile

from tests.integration.metrology3d.published_support import published_system
from tests.integration.metrology3d.published_client import wait_for
from tests.test_metrology3d_preview import decode
from tests.test_metrology3d_raster_io import encode
from tests.test_workflow_tiff_plane_preview import plane_documents


@pytest.mark.parametrize("complete", [False, True], ids=["analytic", "complete-tiff"])
def test_local_input_upload_worker_and_cleanup(tmp_path, complete):
    """原像素真值独立按窗口读取；显示上限不改变完整支持数或节点参数。"""
    template, app, _, _ = plane_documents()
    plane = next(n for n in template.nodes if n.node_id == "plane")
    if complete:
        name = os.environ.get("AMVISION_TIFF_SAMPLE")
        if not name:
            pytest.skip("设置 AMVISION_TIFF_SAMPLE 指向完整胶条 TIFF")
        sample = Path(name)
        before = sample.stat()
        source = tifffile.memmap(sample, mode="r")
        try:
            raw = np.array(source[9500:9550, 4000:4050])
        finally:
            source._mmap.close()
        rows, cols = np.indices(raw.shape)
        expected_ids = ((rows + 9500) * 9000 + cols + 4000)[raw != 0]
        calibration = next(
            n for n in template.nodes if n.node_id == "raster"
        ).parameters["settings"]["calibration"]
        calibration.update(value_scale=0.002, value_offset=-64)
        calibration["projection"].update(
            origin=[0, 0, 0], column_step=0.01, row_step=0.02
        )
        plane.parameters["support"]["roi"]["geometry"].update(
            center=[40.245, 190.49, 0], size=[0.5, 1, 20]
        )
        stream, size, total = sample.open("rb"), before.st_size, 179550000
    else:
        rows, cols = np.indices((7, 9))
        raw = (100 + cols + 2 * rows).astype("uint16")
        raw[3, 4] = 0
        mask = (cols >= 2) & (cols <= 6) & (rows >= 1) & (rows <= 5) & (raw != 0)
        expected_ids = (rows * 9 + cols)[mask]
        content = encode(raw, "tiff")
        stream, size, total = BytesIO(content), len(content), 63
    region = plane.parameters["support"]
    display = dict(
        region=dict(
            roi_id=region["roi"]["roi_id"], rois=[region["roi"], *region["bounds"]]
        )
    )
    original = template.model_dump_json()
    with stream, published_system(tmp_path) as system:
        session = system.call(
            "POST",
            "/preview-sessions",
            status=201,
            json=dict(
                project_id="project-1",
                application_id=app.application_id,
                editor_session_id="local-tiff",
            ),
        )
        sid = session["session_id"]
        manager = system.client.app.state.workflow_preview_sessions
        manager.subscribe(sid, manager._sessions[sid].principal_id)
        try:
            upload = system.call(
                "POST",
                f"/preview-sessions/{sid}/inputs/file",
                status=201,
                params=dict(byte_length=size, file_name="input.tiff"),
                content=iter(lambda: stream.read(262144), b""),
            )
            system.call(
                "POST",
                f"/preview-sessions/{sid}/runs",
                status=202,
                json=dict(
                    request_id=str(uuid4()),
                    document_revision="local-r1",
                    application=app.model_dump(mode="json"),
                    template=template.model_dump(mode="json"),
                    input_ids={"cloud": [upload["input_id"]]},
                    execution_scope=dict(
                        kind="node-input",
                        target_node_id="plane",
                        input_port="cloud",
                        input_display=display,
                    ),
                ),
            )

            def finished():
                """等待同一受理运行及 worker 的真实终态，不重启超时任务。"""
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
            assert (
                len(displays) == 1
                and displays[0]["output_port"] == "cloud.input-preview"
            )
            body = displays[0]["payload"]
            if body.get("paged"):
                with manager.buffers.borrow(
                    sid, body["value_descriptor"]["blob_id"]
                ) as content:
                    body = json.loads(bytes(content))
            assert body["state"] == "ready" and body["point_count"] == len(expected_ids)
            assert body["source_point_count"] == total
            arrays = decode(body)
            ids = arrays["source_indices"][:, 0].astype(np.int64)
            assert 0 < len(ids) <= 1000 and np.isin(ids, expected_ids).all()
            if complete:
                values = raw[ids // 9000 - 9500, ids % 9000 - 4000].astype("float64")
                expected = np.column_stack(
                    (ids % 9000 * 0.01, ids // 9000 * 0.02, values * 0.002 - 64)
                )
            else:
                np.testing.assert_array_equal(np.sort(ids), expected_ids)
                expected = np.column_stack(
                    (
                        3 + ids % 9 * 0.5,
                        -2 + ids // 9 * 0.25,
                        1 + raw.ravel()[ids] * 0.25 - 20,
                    )
                )
            np.testing.assert_allclose(arrays["positions"], expected, atol=1e-6, rtol=0)
            assert not body.get("geometry", {}).get("planes")
            assert (
                manager.buffers.stats()["file_bytes"] == 0
                and manager.buffers.stats()["pins"] == 0
            )
            assert system.call("GET", "/projects/project-1/measurement-resources") == []
        finally:
            system.call("DELETE", f"/preview-sessions/{sid}", status=204)
            manager.close()
            wait_for(
                lambda: all(slot.process is None for slot in manager.pool._slots),
                timeout=30,
            )
            assert manager.buffers.stats() == dict(
                blocks=0, bytes=0, file_bytes=0, pins=0, reserved_bytes=0
            )
    assert template.model_dump_json() == original
    if complete:
        assert (sample.stat().st_size, sample.stat().st_mtime_ns) == (
            before.st_size,
            before.st_mtime_ns,
        )
