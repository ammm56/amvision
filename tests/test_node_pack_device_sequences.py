"""T6 无硬件工位按预先指定的拍次核对真实工作流摘要与模拟 SDK 记录。"""

from collections import Counter

from tests.test_hikrobot_mvs_maintenance import USB, CameraBus
from tests.test_hikrobot_mvs_nodes import SERIAL
from tests.test_hikrobot_mvs_runtime_snapshot import worker_factory as worker_factory  # noqa: PLC0414


def check_device(camera, exposures):
    """按预定曝光序列核对触发、取帧、归还和关闭，不使用工作流成功次数。"""
    counts = Counter(camera.events)
    assert [shot["ExposureTime"] for shot in camera.shots] == exposures
    for event in ("trigger", "receive", "free", "start", "stop"):
        assert counts[event] == len(exposures), event
    for event in ("open", "close", "create", "destroy"):
        assert counts[event] == 1, event
    assert camera.values == camera.initial
    assert not any(camera.buffer)


def test_asymmetric_dual_camera_burst(worker_factory):
    """单独触发左机后再运行双机图，让两机帧号错开以识别串帧。"""
    worker = worker_factory("dual")
    left, right = CameraBus(worker.camera).cameras.values()
    _, graph = worker.service._validated_snapshots[("test", "dual", "dual")]
    owners = {node.node_id: node for node in graph.nodes}
    owners["shot_b"].parameters.update(serial_number=USB, exposure_us=800)
    worker.invoke("shot_a")
    for index in range(1, 11):
        outputs = worker.invoke().outputs
        for channel, serial, number, exposure in (
            ("a", SERIAL, index + 1, 1200),
            ("b", USB, index, 800),
        ):
            summary = outputs[channel + "_summary"]["value"]
            assert summary["serial_number"] == serial
            assert summary["frame_number"] == str(number)
            assert summary["settings"]["ExposureTime"] == exposure
    assert worker.context.close() == ()
    check_device(left, [1200] * 11)
    check_device(right, [800] * 10)
    assert worker.camera.events.count("init") == worker.camera.events.count("finalize") == 1


def test_three_light_sequence(worker_factory):
    """三光源循环，单次会话拍次从一开始，设备帧号保持连续。"""
    worker = worker_factory("three_exposures")
    plan = (("front", 800), ("side", 2500), ("back", 500))
    for cycle in range(10):
        outputs = worker.invoke().outputs
        for shot, (light, exposure) in enumerate(plan, 1):
            summary = outputs[light + "_summary"]["value"]
            assert summary["serial_number"] == SERIAL
            assert summary["shot_index"] == shot
            assert summary["frame_number"] == str(3 * cycle + shot)
            assert summary["settings"]["ExposureTime"] == exposure
    assert worker.context.close() == ()
    check_device(worker.camera, [800, 2500, 500] * 10)
