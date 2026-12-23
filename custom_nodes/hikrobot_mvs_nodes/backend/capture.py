"""单拍放行、取帧预算、状态记录和工作流图像交付。"""

from dataclasses import replace
from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4

from amvar_node_sdk.devices import (
    DeviceCancelled,
    DeviceError,
    DeviceFault,
    DeviceInputError,
)
from amvar_node_sdk.values import build_value_payload

from .guard import cleanup

# 长时间等待硬件边沿或曝光时，由当前设备线程补查链路，不并发访问正在取流的相机。
WAIT_PROBE_INTERVAL = 1.0


def value(request, name: str) -> dict:
    """解析可选 value.v1 对象，不透传未经筛选的外部字段。"""
    payload = request.vision.inputs.get(name)
    if payload is None:
        return {}
    if not isinstance(payload, dict) or not isinstance(payload.get("value"), dict):
        raise DeviceInputError(f"{name} 必须为 value.v1 对象")
    return payload["value"]


def identifiers(request) -> dict:
    """业务端口只接受请求号和工件号，不得覆盖相机配置。"""
    ids = value(request, "request")
    if ids.keys() - {"request_id", "workpiece_id"} or any(
        not isinstance(v, str) or not v.strip() or len(v) > 128 for v in ids.values()
    ):
        raise DeviceInputError("request 仅接受非空的 request_id 和 workpiece_id 字符串")
    return dict(ids)


def ready(request, p: dict, ids: dict) -> dict:
    """matched 适配 PLC 等待结果，confirmed 还需请求号和步骤一致。"""
    mode = p.get("ready_mode", "none")
    signal = value(request, "ready")
    if mode == "none" and request.vision.inputs.get("ready") is None:
        return {"mode": mode}
    if mode == "matched" and signal.get("matched") is True:
        return {"mode": mode, "matched": True}
    if (
        mode == "confirmed"
        and signal.get("ready") is True
        and ids.get("request_id")
        and p.get("shot_key")
        and signal.get("request_id") == ids["request_id"]
        and signal.get("shot_key") == p["shot_key"]
    ):
        return {
            "mode": mode,
            "ready": True,
            "request_id": ids["request_id"],
            "shot_key": p["shot_key"],
        }
    raise DeviceInputError("光源放行条件未满足，请核对 ready_mode、请求号和拍摄步骤")


def convert_output(image, metadata: dict, output: str):
    """将独立的帧矩阵转换到输出通道布局，原生四通道保留 Alpha。"""
    import cv2

    src = "gray8" if image.ndim == 2 else "bgra32" if image.shape[2] == 4 else "bgr24"
    target = src if output == "auto" else output
    if target != src:
        codes = {
            ("gray8", "bgr24"): cv2.COLOR_GRAY2BGR,
            ("gray8", "bgra32"): cv2.COLOR_GRAY2BGRA,
            ("bgr24", "gray8"): cv2.COLOR_BGR2GRAY,
            ("bgr24", "bgra32"): cv2.COLOR_BGR2BGRA,
            ("bgra32", "gray8"): cv2.COLOR_BGRA2GRAY,
            ("bgra32", "bgr24"): cv2.COLOR_BGRA2BGR,
        }
        image = cv2.cvtColor(image, codes[src, target])
    metadata["output_format"] = {"gray8": "Mono8", "bgr24": "BGR8", "bgra32": "BGRA8"}[
        target
    ]
    if target == "bgra32":
        metadata["alpha_source"] = "camera" if src == target else "opaque"
    return image, metadata


def trigger_frame(
    request, s, p, actual, control, record, *, drain=False, transient_gray=False
):
    """软件触发只发一次。外部触发已在启流前登记未决，只等帧。"""
    control.checkpoint()
    s.check_connection()
    external = actual["TriggerSource"] != "Software"
    record["trigger_source"] = actual["TriggerSource"]
    if not external:
        if s.pending_reserved:
            s.check_guards()
        else:
            s.reserve_pending(record["capture_id"])
    try:
        if not external and s.slot is not None:
            s.device.require_empty_queue()
            s.device.require_connected()
        wait = control.child(p.get("frame_timeout_ms", 2000) / 1000)
        control.checkpoint()
        s.check_connection()
    except DeviceError:
        # 软件命令尚未调用，外部触发已布防则仍须保留未决记录。
        if not external and not s.pending_reserved:
            clear_pending(s)
        raise
    s.shots += 1
    record["shot_index"] = s.shots
    if external:
        record["trigger_status"] = "waiting_external"
    else:
        record["trigger_status"] = "issued_unknown"
        s.device.trigger()
        record["trigger_status"] = "acknowledged"

    # 连续预览的正常停止允许收尾已确认的一帧，不再发令。未取回时仍保留未决标记。
    def check_wait():
        """取消时只给已发出的预览帧至多 500 ms 归还缓冲，不延长原有时限。"""
        nonlocal wait
        s.check_connection()
        try:
            wait.checkpoint()
        except DeviceCancelled:
            if not drain or external:
                raise
            wait = replace(
                wait,
                check=None,
                deadline_monotonic=min(wait.deadline_monotonic, monotonic() + 0.5),
            )
            wait.checkpoint()

    next_probe = monotonic() + WAIT_PROBE_INTERVAL
    while True:
        check_wait()
        timeout_ms = max(1, min(50, int(wait.remaining_seconds() * 1000)))
        frame = s.device.receive(timeout_ms, actual, transient_gray=transient_gray)
        if frame is not None:
            image, metadata = frame
            record["trigger_status"] = "frame_received"
            check_wait()
            record["received_at"] = datetime.now(UTC).isoformat()
            return image, metadata
        if s.slot is not None and monotonic() >= next_probe:
            check_wait()
            s.device.require_connected()
            next_probe = monotonic() + WAIT_PROBE_INTERVAL


def clear_pending(s):
    """仅在已收回完整帧且操作成功后移除未决标记。"""
    if s.guard_files:
        s.check_guards()
    try:
        s.marker.unlink()
        s.forget_pending()
    except OSError as exc:
        raise DeviceFault("拍摄完成但未决记录无法清除，请现场核对") from exc


def capture(request, s, p: dict, ids: dict, control, record: dict) -> dict:
    """在独占会话 s 内执行一拍，record 在失败时仍保留命令所处阶段。"""
    for key, item in ids.items():
        if key in s.request_ids and s.request_ids[key] != item:
            raise DeviceInputError("拍摄业务标识与会话不一致")
    ids = {**s.request_ids, **ids}
    record.update(s.identity)
    record.update(ids)
    record.update(
        {
            "generation": s.generation,
            "shot_key": p.get("shot_key"),
            "config_revision": s.revision,
        }
    )
    signal = ready(request, p, ids)
    control.wait_interruptibly(p.get("settle_ms", 0) / 1000)
    image, metadata, post_frame, actual = s.call(
        _acquire, request, s, p, control, record
    )
    control.checkpoint()
    image, metadata = convert_output(image, metadata, p.get("output_format", "auto"))
    control.checkpoint()
    s.check_connection()
    ref = request.vision.publish_frame(
        image, typed=metadata["output_format"] == "BGRA8"
    )
    s.check_connection()
    return {
        "image": ref,
        "summary": build_value_payload(
            {
                "format_id": "amvar.hikrobot.capture.v1",
                **record,
                **metadata,
                "post_frame_settings": post_frame,
                "ready": signal,
                "requested": p,
                "settings": actual,
            }
        ),
    }


def _acquire(request, s, p, control, record):
    """只把 SDK 操作交给设备线程，转换和注册独立图像仍在节点执行线程完成。"""

    def before_arm():
        """清缓存或登记保护期间也可能收到断线事件或取消，启动前再确认。"""
        control.checkpoint()
        s.check_connection()

    before_arm()
    checkpoint = len(s.settings.history)
    with (
        s.capture_guard(p, record),
        cleanup(lambda: s.settings.restore(checkpoint), "shot_restore"),
    ):
        actual = s.settings.prepare(p, single=True)
        # 只接受执行图判定的正式直返；实时预览、短连接和通道转换保持原有副本。
        transient_gray = (
            request is not None
            and
            s.slot is not None
            and actual["PixelFormat"] == "Mono8"
            and p.get("output_format", "auto") in ("auto", "gray8")
            and request.vision.is_transient_output()
        )
        before_arm()
        external = actual["TriggerSource"] != "Software"
        if external:
            record.update(
                trigger_source=actual["TriggerSource"], trigger_status="arming_external"
            )
            s.reserve_pending(record["capture_id"])
        with s.device.stream(
            external=external, before_arm=before_arm if s.slot is not None else None
        ):
            if external:
                s.set_waiting_external(True)
            try:
                image, metadata = trigger_frame(
                    request,
                    s,
                    p,
                    actual,
                    control,
                    record,
                    transient_gray=transient_gray,
                )
            finally:
                if external:
                    s.set_waiting_external(False)
        s.check_connection()
        s.accept_frame(metadata)
        # 自动算法在有帧后才可能推进，单独交付帧后回读，保留原始布防快照。
        post_frame = {}
        for auto, name in (
            ("ExposureAuto", "ExposureTime"),
            ("GainAuto", "Gain"),
            ("BalanceWhiteAuto", "BalanceRatio"),
        ):
            if actual.get(auto) in ("Once", "Continuous"):
                for item in (auto, name):
                    feature = s.device.read(item)
                    if feature.access in ("rw", "ro"):
                        post_frame[item] = feature.value
    if s.slot is not None:
        s.device.require_connected()
    s.check_connection()
    clear_pending(s)
    s.frame_completed()
    return image, metadata, post_frame, actual


def capture_record(request) -> dict:
    """在设备准入前建立本拍的可追溯标识。"""
    return {
        "workflow_run_id": request.run_id,
        "node_id": request.node_id,
        "node_invocation_id": request.invocation_id,
        "capture_id": uuid4().hex,
        "trigger_status": "not_issued",
    }


def elapsed_ms(started: float) -> float:
    """返回从节点开始到结果交付的单调时钟耗时。"""
    return round((monotonic() - started) * 1000, 3)
