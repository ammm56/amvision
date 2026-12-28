"""PyTorch / ONNX Runtime / OpenVINO / TensorRT 四后端异常检测纯前向预测器。

所有预测器遵循同一纯前向输入/输出契约：
- 输入：``batch_nchw: np.ndarray``（``float32[B, 3, H, W]``，RGB，已按 ``ModelInputSpec`` 预处理）。
- 输出：``(pred_score: float32[B], anomaly_map: float32[B, 1, H, W])`` 原始未归一化张量。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import numpy as np

from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
from backend.service.application.models.anomaly.precision import (
    anomaly_inference_precision,
)
from backend.service.application.runtime.support.onnx_session import create_session
from backend.service.application.runtime.support.openvino_execution import (
    build_openvino_artifact_compile_properties,
    compile_openvino_model,
)
from backend.service.application.runtime.support.tensorrt_runtime import (
    prepare_tensorrt_python_runtime,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentRuntimeConfiguration,
)


class AnomalyRawPredictor(Protocol):
    """四后端统一的异常检测纯前向预测器协议。"""

    def predict_batch(self, batch_nchw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """执行纯前向推理并返回原始 ``(pred_score, anomaly_map)``。"""

        ...


def _normalize_raw_outputs(
    pred_score: np.ndarray,
    anomaly_map: np.ndarray,
    batch_size: int,
) -> tuple[np.ndarray, np.ndarray]:
    """按输入 batch_size 校验整图分数和单通道热图，拒绝无效结果进入阈值判定。"""

    scores = np.asarray(pred_score, dtype=np.float32).reshape(-1)
    amap = np.asarray(anomaly_map, dtype=np.float32)
    if amap.ndim == 2:
        amap = amap[None, None, :, :]
    elif amap.ndim == 3:
        amap = amap[:, None, :, :]
    if scores.size != batch_size or amap.ndim != 4 or amap.shape[:2] != (batch_size, 1) or not amap.size:
        raise ServiceConfigurationError(
            "异常检测模型输出与输入批次或热图维度不匹配",
            details={"batch_size": batch_size, "score_count": scores.size, "map_shape": list(amap.shape)},
        )
    # 归约遇到无效中间值时可能返回有限的浮点极值，不能将其归一化为有效判定。
    limit = np.finfo(np.float32).max
    for values in (scores, amap):
        if not (values.size and values.min() > -limit and values.max() < limit):
            raise ServiceConfigurationError("异常检测模型输出包含非有限值或已达到浮点极限，请核对转换产物")
    return np.ascontiguousarray(scores, dtype=np.float32), np.ascontiguousarray(amap, dtype=np.float32)


class PyTorchAnomalyPredictor:
    """PyTorch 后端异常检测纯前向预测器。"""

    def __init__(
        self,
        *,
        checkpoint_path: Path,
        device_name: str = "cpu",
        external_weights_path: Path | None = None,
        storage_root: Path | None = None,
    ) -> None:
        import torch

        from backend.service.application.models.anomaly.trainer import (
            load_anomaly_torch_checkpoint,
            resolve_torch_device,
        )

        self._torch = torch
        self.device = resolve_torch_device(device_name)
        self.model, _ = load_anomaly_torch_checkpoint(
            checkpoint_path,
            device=self.device,
            external_weights_path=external_weights_path,
            storage_root=storage_root,
        )
        self.model.eval()

    def predict_batch(self, batch_nchw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """执行 PyTorch 纯前向推理。"""

        arr = np.ascontiguousarray(batch_nchw, dtype=np.float32)
        with self._torch.no_grad(), anomaly_inference_precision(self.device.type):
            tensor = self._torch.from_numpy(arr).to(device=self.device, dtype=self._torch.float32)
            output = self.model(tensor)
            pred_score = output.pred_score.detach().float().cpu().numpy()
            anomaly_map = output.anomaly_map.detach().float().cpu().numpy()
        return _normalize_raw_outputs(pred_score, anomaly_map, arr.shape[0])


class OnnxAnomalyPredictor:
    """ONNX Runtime 后端异常检测纯前向预测器。"""

    def __init__(self, *, onnx_path: Path, device_name: str = "cpu") -> None:
        try:
            import onnxruntime as ort
        except ImportError as error:
            raise ServiceConfigurationError("当前环境未安装 onnxruntime") from error

        if not onnx_path.is_file():
            raise InvalidRequestError("找不到 ONNX 模型文件", details={"path": str(onnx_path)})

        available = ort.get_available_providers()
        normalized_device = (device_name or "cpu").strip().lower()
        providers: list[str] = []
        if normalized_device.startswith("cuda") and "CUDAExecutionProvider" in available:
            providers.append("CUDAExecutionProvider")
        providers.append("CPUExecutionProvider")

        self.session = create_session(ort, str(onnx_path), providers=providers)
        self.input_name = self.session.get_inputs()[0].name
        input_shape = self.session.get_inputs()[0].shape
        dim0 = input_shape[0] if input_shape else None
        self._fixed_batch_size: int | None = int(dim0) if isinstance(dim0, int) and dim0 > 0 else None
        output_names = [out.name for out in self.session.get_outputs()]
        self.score_name = "pred_score" if "pred_score" in output_names else output_names[0]
        self.map_name = "anomaly_map" if "anomaly_map" in output_names else output_names[1]

    def _run_chunk(self, chunk: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """执行单个合规 batch 大小的 ONNX Runtime 前向推理。"""

        outputs = self.session.run([self.score_name, self.map_name], {self.input_name: chunk})
        return _normalize_raw_outputs(outputs[0], outputs[1], chunk.shape[0])

    def predict_batch(self, batch_nchw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """执行 ONNX Runtime 纯前向推理（静态 batch 模型自动分块兼容）。"""

        arr = np.ascontiguousarray(batch_nchw, dtype=np.float32)
        if self._fixed_batch_size is None or arr.shape[0] == self._fixed_batch_size:
            return self._run_chunk(arr)

        step = self._fixed_batch_size
        score_parts: list[np.ndarray] = []
        map_parts: list[np.ndarray] = []
        for start in range(0, arr.shape[0], step):
            sub = arr[start : start + step]
            valid_len = sub.shape[0]
            if valid_len < step:
                pad = np.repeat(sub[-1:], step - valid_len, axis=0)
                sub = np.concatenate([sub, pad], axis=0)
            s_out, m_out = self._run_chunk(np.ascontiguousarray(sub, dtype=np.float32))
            score_parts.append(s_out[:valid_len])
            map_parts.append(m_out[:valid_len])
        return np.concatenate(score_parts, axis=0), np.concatenate(map_parts, axis=0)


class OpenVinoAnomalyPredictor:
    """OpenVINO IR 后端异常检测纯前向预测器。"""

    def __init__(
        self,
        *,
        xml_path: Path,
        device_name: str = "cpu",
        runtime_precision: str = "fp32",
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> None:
        try:
            import openvino as ov
        except ImportError as error:
            raise ServiceConfigurationError("当前环境未安装 openvino") from error

        if not xml_path.is_file():
            raise InvalidRequestError("找不到 OpenVINO IR .xml 文件", details={"path": str(xml_path)})

        normalized_device = (device_name or "cpu").strip().lower()
        ov_device = {
            "cpu": "CPU",
            "gpu": "GPU",
            "npu": "NPU",
            "auto": "AUTO",
        }.get(normalized_device, normalized_device.upper())

        if runtime_configuration is not None and normalized_device in {"auto", "cpu", "gpu", "npu"}:
            base_props = build_openvino_artifact_compile_properties(
                openvino_module=ov,
                runtime_precision=runtime_precision,
                requested_device_name=normalized_device,
            )
            self.compiled_model = compile_openvino_model(
                openvino_module=ov,
                model_path=str(xml_path),
                device_name=ov_device,
                base_properties=base_props,
                runtime_configuration=runtime_configuration,
            )
        else:
            core = ov.Core()
            self.compiled_model = core.compile_model(str(xml_path), ov_device)

        self.infer_request = self.compiled_model.create_infer_request()
        self.input_port = self.compiled_model.input(0)
        partial_shape = self.input_port.get_partial_shape()
        dim0 = partial_shape[0] if partial_shape.rank.is_static and partial_shape.rank.get_length() > 0 else None
        self._fixed_batch_size: int | None = (
            int(dim0.get_length()) if dim0 is not None and dim0.is_static and dim0.get_length() > 0 else None
        )
        self.score_port = self._resolve_output_port("pred_score", fallback_index=0)
        self.map_port = self._resolve_output_port("anomaly_map", fallback_index=1)

    def _resolve_output_port(self, name: str, *, fallback_index: int) -> Any:
        """按导出输出名称查找 OpenVINO 输出端口，兼容匿名输出回退索引。"""

        for port in self.compiled_model.outputs:
            if name in port.names:
                return port
        return self.compiled_model.output(fallback_index)

    def _run_chunk(self, chunk: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """执行单个合规 batch 大小的 OpenVINO IR 前向推理。"""

        results = self.infer_request.infer({self.input_port: chunk})
        return _normalize_raw_outputs(results[self.score_port], results[self.map_port], chunk.shape[0])

    def predict_batch(self, batch_nchw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """执行 OpenVINO IR 纯前向推理（静态 batch 模型自动分块兼容）。"""

        arr = np.ascontiguousarray(batch_nchw, dtype=np.float32)
        if self._fixed_batch_size is None or arr.shape[0] == self._fixed_batch_size:
            return self._run_chunk(arr)

        step = self._fixed_batch_size
        score_parts: list[np.ndarray] = []
        map_parts: list[np.ndarray] = []
        for start in range(0, arr.shape[0], step):
            sub = arr[start : start + step]
            valid_len = sub.shape[0]
            if valid_len < step:
                pad = np.repeat(sub[-1:], step - valid_len, axis=0)
                sub = np.concatenate([sub, pad], axis=0)
            s_out, m_out = self._run_chunk(np.ascontiguousarray(sub, dtype=np.float32))
            score_parts.append(s_out[:valid_len])
            map_parts.append(m_out[:valid_len])
        return np.concatenate(score_parts, axis=0), np.concatenate(map_parts, axis=0)


class TensorRtAnomalyPredictor:
    """TensorRT Engine 后端异常检测纯前向预测器（基于 PyTorch CUDA 显存指针，零 pycuda 依赖）。"""

    def __init__(self, *, engine_path: Path, device_name: str = "cuda:0") -> None:
        import torch

        if not torch.cuda.is_available():
            raise ServiceConfigurationError("当前环境未检测到可用 CUDA GPU，无法运行 TensorRT 推理")
        if not engine_path.is_file():
            raise InvalidRequestError("找不到 TensorRT Engine 文件", details={"path": str(engine_path)})

        prepare_tensorrt_python_runtime()
        try:
            import tensorrt as trt
        except ImportError as error:
            raise ServiceConfigurationError("当前环境未安装 tensorrt Python 包") from error

        self._torch = torch
        self._trt = trt
        self.device = torch.device(device_name if device_name.startswith("cuda") else "cuda:0")
        self._stream = torch.cuda.Stream(device=self.device)

        self._logger = trt.Logger(trt.Logger.WARNING)
        self._runtime = trt.Runtime(self._logger)
        self._engine = self._runtime.deserialize_cuda_engine(engine_path.read_bytes())
        if self._engine is None:
            raise ServiceConfigurationError("反序列化 TensorRT Engine 失败")
        self._context = self._engine.create_execution_context()
        if self._context is None:
            raise ServiceConfigurationError("创建 TensorRT ExecutionContext 失败")

        self._input_name = ""
        self._output_names: list[str] = []
        for idx in range(self._engine.num_io_tensors):
            t_name = self._engine.get_tensor_name(idx)
            mode = self._engine.get_tensor_mode(t_name)
            if mode == trt.TensorIOMode.INPUT:
                self._input_name = t_name
            else:
                self._output_names.append(t_name)
        if not self._input_name or len(self._output_names) < 2:
            raise ServiceConfigurationError("TensorRT Engine 缺少预期的 input / pred_score / anomaly_map 张量")
        self._score_name = "pred_score" if "pred_score" in self._output_names else self._output_names[0]
        self._map_name = "anomaly_map" if "anomaly_map" in self._output_names else self._output_names[1]
        in_shape = tuple(int(dim) for dim in self._engine.get_tensor_shape(self._input_name))
        self._fixed_batch_size: int | None = None
        self._max_batch_size: int | None = None
        if in_shape and in_shape[0] > 0:
            self._fixed_batch_size = in_shape[0]
            self._max_batch_size = in_shape[0]
        elif self._engine.num_optimization_profiles > 0:
            _, _, max_shape = self._engine.get_tensor_profile_shape(self._input_name, 0)
            if max_shape and int(max_shape[0]) > 0:
                self._max_batch_size = int(max_shape[0])

    def _run_chunk(self, chunk: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """执行单个合规 batch 大小的 TensorRT Engine 异步推理。"""

        with self._torch.cuda.device(self.device), self._torch.cuda.stream(self._stream):
            input_tensor = self._torch.from_numpy(chunk).to(device=self.device, dtype=self._torch.float32).contiguous()
            self._context.set_input_shape(self._input_name, tuple(input_tensor.shape))
            self._context.set_tensor_address(self._input_name, int(input_tensor.data_ptr()))

            output_tensors: dict[str, Any] = {}
            for name in self._output_names:
                out_shape = tuple(int(dim) for dim in self._context.get_tensor_shape(name))
                trt_dtype = self._engine.get_tensor_dtype(name)
                torch_dtype = (
                    self._torch.float16
                    if trt_dtype == self._trt.DataType.HALF
                    else self._torch.float32
                )
                out_buf = self._torch.empty(out_shape, device=self.device, dtype=torch_dtype)
                self._context.set_tensor_address(name, int(out_buf.data_ptr()))
                output_tensors[name] = out_buf

            ok = self._context.execute_async_v3(stream_handle=int(self._stream.cuda_stream))
            if not ok:
                raise RuntimeError("TensorRT execute_async_v3 执行失败")
            self._stream.synchronize()

            pred_score = output_tensors[self._score_name].detach().float().cpu().numpy()
            anomaly_map = output_tensors[self._map_name].detach().float().cpu().numpy()
        return _normalize_raw_outputs(pred_score, anomaly_map, chunk.shape[0])

    def predict_batch(self, batch_nchw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """执行 TensorRT Engine 异步推理并返回同步后的 CPU float32 数组（自动兼容静态/受限 batch）。"""

        arr = np.ascontiguousarray(batch_nchw, dtype=np.float32)
        if self._fixed_batch_size is not None and arr.shape[0] != self._fixed_batch_size:
            step = self._fixed_batch_size
            score_parts: list[np.ndarray] = []
            map_parts: list[np.ndarray] = []
            for start in range(0, arr.shape[0], step):
                sub = arr[start : start + step]
                valid_len = sub.shape[0]
                if valid_len < step:
                    pad = np.repeat(sub[-1:], step - valid_len, axis=0)
                    sub = np.concatenate([sub, pad], axis=0)
                s_out, m_out = self._run_chunk(np.ascontiguousarray(sub, dtype=np.float32))
                score_parts.append(s_out[:valid_len])
                map_parts.append(m_out[:valid_len])
            return np.concatenate(score_parts, axis=0), np.concatenate(map_parts, axis=0)

        if self._max_batch_size is not None and arr.shape[0] > self._max_batch_size:
            step = self._max_batch_size
            score_parts = []
            map_parts = []
            for start in range(0, arr.shape[0], step):
                s_out, m_out = self._run_chunk(np.ascontiguousarray(arr[start : start + step], dtype=np.float32))
                score_parts.append(s_out)
                map_parts.append(m_out)
            return np.concatenate(score_parts, axis=0), np.concatenate(map_parts, axis=0)

        return self._run_chunk(arr)


def create_anomaly_predictor(
    *,
    runtime_backend: str,
    artifact_path: Path,
    device_name: str,
    runtime_precision: str = "fp32",
    runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    external_weights_path: Path | None = None,
    storage_root: Path | None = None,
) -> AnomalyRawPredictor:
    """按 ``runtime_backend`` 工厂化构建对应后端的异常检测预测器。"""

    backend = runtime_backend.strip().lower()
    if backend == "pytorch":
        return PyTorchAnomalyPredictor(
            checkpoint_path=artifact_path,
            device_name=device_name,
            external_weights_path=external_weights_path,
            storage_root=storage_root,
        )
    if backend == "onnxruntime":
        return OnnxAnomalyPredictor(onnx_path=artifact_path, device_name=device_name)
    if backend == "openvino":
        return OpenVinoAnomalyPredictor(
            xml_path=artifact_path,
            device_name=device_name,
            runtime_precision=runtime_precision,
            runtime_configuration=runtime_configuration,
        )
    if backend == "tensorrt":
        return TensorRtAnomalyPredictor(engine_path=artifact_path, device_name=device_name)
    raise ServiceConfigurationError(
        "当前异常检测运行时不支持指定 backend",
        details={"runtime_backend": runtime_backend},
    )
