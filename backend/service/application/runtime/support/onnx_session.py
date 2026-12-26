"""仅在部署子进程限制 ONNX Runtime 的每会话线程池。"""

from typing import Any

# 进程启动时设置一次。训练、转换等其他进程保留其原有会话配置。
_operator_threads: int | None = None


def configure_deployment_threads(count: int) -> None:
    """按部署监督器给出的算子预算配置本进程后续创建的会话。"""
    global _operator_threads
    _operator_threads = max(1, count)


def create_session(ort: Any, model_path: str, *, providers: list) -> Any:
    """保持模型路径和设备优先级，避免每个实例各占一组默认 CPU 线程。"""
    if _operator_threads is None:
        return ort.InferenceSession(model_path, providers=providers)
    options = ort.SessionOptions()
    options.intra_op_num_threads = _operator_threads
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(model_path, sess_options=options, providers=providers)
