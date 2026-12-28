"""工业异常检测纯净前向计算图导出器（ONNX / OpenVINO IR / TensorRT）。

严格遵循 ADR-0016 与实施基线第 6.1 节边界：
- 静态导出图通过 ``AnomalyExportWrapper`` 仅承载纯净前向推理：
  输入 ``input: float32[B, 3, H, W]``（RGB，已按 ``ModelInputSpec`` 预处理），
  输出原始未归一化 ``(pred_score: float32[B], anomaly_map: float32[B, 1, H, W])``。
- 所有归一化、阈值判定、原图坐标还原与连通域提取由四后端共享的 ``AnomalyPostProcessor`` 执行，
  不写入静态计算图，因此更新阈值时无需重新导出模型。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch import nn

from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.trainer import (
    load_anomaly_torch_checkpoint,
)
from backend.service.application.models.export.onnx_export import (
    export_torch_model_to_onnx,
)
from backend.service.application.runtime.support.tensorrt_runtime import (
    prepare_tensorrt_python_runtime,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALYVFM_MODEL_TYPE,
    FOUNDAD_MODEL_TYPE,
    get_anomaly_model_spec,
)

ANOMALY_EXPORT_INPUT_NAME = "input"
ANOMALY_EXPORT_OUTPUT_NAMES = ("pred_score", "anomaly_map")


def _ensure_anomaly_export_supported(model_type: str, target_format: str) -> None:
    """校验异常模型规格是否允许导出指定静态计算图格式。"""

    spec = get_anomaly_model_spec(model_type)
    if spec is not None and spec.supports_build_format(target_format):
        return
    if model_type.strip().lower() == ANOMALYVFM_MODEL_TYPE:
        raise InvalidRequestError(
            "anomalyvfm 为零样本大模型，当前仅支持 PyTorch 直接部署，不支持导出 ONNX / OpenVINO / TensorRT。",
            details={"model_type": model_type, "target_format": target_format},
        )
    raise InvalidRequestError(
        f"异常检测模型 {model_type} 不支持导出 {target_format} 静态计算图",
        details={"model_type": model_type, "target_format": target_format},
    )


class AnomalyExportWrapper(nn.Module):
    """统一包装所有支持导出的异常检测模型，输出严格对齐形状的原始 ``(pred_score, anomaly_map)``。"""

    def __init__(self, model: nn.Module) -> None:
        super().__init__()
        self.model = model
        self.model.eval()

    def forward(self, image: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """执行纯前向推理并规整输出形状为 ``([B], [B, 1, H, W])``。"""

        output = self.model(image)
        # 已符合输出契约时保留原始输出边，避免 TensorRT 在归约与冗余的
        # Cast / Reshape 之间插入 FP16 重排，使大于 65504 的分数溢出。
        pred_score = output.pred_score
        if pred_score.dtype != torch.float32:
            pred_score = pred_score.float()
        if pred_score.ndim != 1:
            pred_score = pred_score.reshape(-1)
        anomaly_map = output.anomaly_map.to(dtype=torch.float32)
        if anomaly_map.ndim == 2:
            anomaly_map = anomaly_map.unsqueeze(0).unsqueeze(0)
        elif anomaly_map.ndim == 3:
            anomaly_map = anomaly_map.unsqueeze(1)
        return pred_score, anomaly_map


def export_anomaly_to_onnx(
    *,
    checkpoint_path: Path,
    metadata_path: Path,
    output_onnx_path: Path,
    opset_version: int = 17,
    dynamic_batch: bool = False,
    optimize: bool = False,
) -> dict[str, Any]:
    """将已训练异常模型导出为纯净前向 ONNX 文件（可选执行 ORT 扩展图优化）。"""

    import onnx

    metadata = read_anomaly_artifact_metadata(metadata_path)
    _ensure_anomaly_export_supported(
        metadata.model_type,
        "onnx-optimized" if optimize else "onnx",
    )
    input_spec = metadata.to_model_input_spec()
    height, width = input_spec.spatial_size.hw

    model, _ = load_anomaly_torch_checkpoint(checkpoint_path, device="cpu")
    wrapper = AnomalyExportWrapper(model).eval()
    dummy_input = torch.zeros((1, 3, height, width), dtype=torch.float32)

    output_onnx_path.parent.mkdir(parents=True, exist_ok=True)
    raw_onnx_path = (
        output_onnx_path.with_name(f"{output_onnx_path.stem}.raw.onnx")
        if optimize
        else output_onnx_path
    )

    dynamic_axes = (
        {
            ANOMALY_EXPORT_INPUT_NAME: {0: "batch"},
            "pred_score": {0: "batch"},
            "anomaly_map": {0: "batch"},
        }
        if dynamic_batch
        else None
    )

    try:
        with torch.no_grad():
            torch.onnx.export(
                wrapper,
                (dummy_input,),
                str(raw_onnx_path),
                export_params=True,
                opset_version=int(opset_version),
                do_constant_folding=True,
                input_names=[ANOMALY_EXPORT_INPUT_NAME],
                output_names=list(ANOMALY_EXPORT_OUTPUT_NAMES),
                dynamic_axes=dynamic_axes,
                dynamo=False,
            )
    except Exception:  # noqa: BLE001 - 旧版 TorchScript 导出失败时回退至平台 dynamo 导出器
        export_torch_model_to_onnx(
            torch_module=torch,
            model=wrapper,
            model_args=(dummy_input,),
            output_path=raw_onnx_path,
            opset_version=max(18, int(opset_version)),
            input_names=[ANOMALY_EXPORT_INPUT_NAME],
            output_names=list(ANOMALY_EXPORT_OUTPUT_NAMES),
            dynamic_batch=dynamic_batch,
        )

    onnx_model = onnx.load(str(raw_onnx_path))
    onnx.checker.check_model(onnx_model)
    # dynamo 回退可能提升 opset，制品应记录实际图中标准 ONNX 域的版本。
    actual_opset = next(item.version for item in onnx_model.opset_import if item.domain in ("", "ai.onnx"))

    if optimize:
        import onnxruntime as ort

        sess_options = ort.SessionOptions()
        sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED
        sess_options.optimized_model_filepath = str(output_onnx_path)
        _ = ort.InferenceSession(
            str(raw_onnx_path),
            sess_options=sess_options,
            providers=["CPUExecutionProvider"],
        )
        raw_onnx_path.unlink(missing_ok=True)
        if not output_onnx_path.is_file():
            raise RuntimeError("ONNX 图优化未能写出目标文件")

    return {
        "build_format": "onnx-optimized" if optimize else "onnx",
        "runtime_backend": "onnxruntime",
        "runtime_precision": "fp32",
        "output_path": str(output_onnx_path),
        "opset_version": int(actual_opset),
        "input_shape_mode": "dynamic-batch" if dynamic_batch else "static",
        "input_tensor": {
            "name": ANOMALY_EXPORT_INPUT_NAME,
            "shape": [1, 3, height, width],
            "dtype": "float32",
        },
        "output_tensors": list(ANOMALY_EXPORT_OUTPUT_NAMES),
        "model_input_spec": metadata.input_spec,
    }


def _fold_uniform_reduction_scales(model: Any) -> None:
    """避免 OpenVINO CPU 将归约后的等值向量缩放错误融合，保持原广播形状。"""
    from openvino import opset13 as ops

    for node in model.get_ordered_ops():
        if node.get_type_name() not in {"Multiply", "Divide"}:
            continue
        source, scale = (node.input_value(i) for i in range(2))
        if source.get_node().get_type_name() != "ReduceSum" or scale.get_node().get_type_name() != "Constant":
            continue
        # 不改变靠常量扩维的算子，也不折叠逐通道系数。
        if source.partial_shape.is_dynamic or source.shape != node.output(0).shape:
            continue
        values = scale.get_node().data
        if values.dtype != np.float32 or values.size <= 1:
            continue
        value = values.flat[0]
        if np.isfinite(value) and value != 0 and np.all(values == value):
            node.input(1).replace_source_output(ops.constant(np.asarray(value)).output(0))


def export_anomaly_to_openvino_ir(
    *,
    checkpoint_path: Path,
    metadata_path: Path,
    output_xml_path: Path,
    precision: str = "fp32",
    opset_version: int = 17,
    dynamic_batch: bool = False,
) -> dict[str, Any]:
    """导出纯净前向 OpenVINO IR（``.xml`` + ``.bin``），支持 FP32 与 FP16 权重压缩。"""

    normalized_precision = precision.strip().lower()
    if normalized_precision not in {"fp32", "fp16"}:
        raise InvalidRequestError(
            "OpenVINO IR 仅支持 fp32 或 fp16 精度",
            details={"precision": precision},
        )
    metadata = read_anomaly_artifact_metadata(metadata_path)
    _ensure_anomaly_export_supported(metadata.model_type, "openvino-ir")
    try:
        import openvino as ov
    except ImportError as error:
        raise ServiceConfigurationError("当前环境未安装 openvino，无法导出 OpenVINO IR") from error

    output_xml_path.parent.mkdir(parents=True, exist_ok=True)
    temp_onnx = output_xml_path.with_suffix(".tmp.onnx")
    try:
        onnx_info = export_anomaly_to_onnx(
            checkpoint_path=checkpoint_path,
            metadata_path=metadata_path,
            output_onnx_path=temp_onnx,
            opset_version=opset_version,
            dynamic_batch=dynamic_batch,
            optimize=False,
        )
        ov_model = ov.convert_model(str(temp_onnx))
        _fold_uniform_reduction_scales(ov_model)
        ov.save_model(
            ov_model,
            str(output_xml_path),
            compress_to_fp16=(normalized_precision == "fp16"),
        )
    finally:
        temp_onnx.unlink(missing_ok=True)

    weights_bin = output_xml_path.with_suffix(".bin")
    if not output_xml_path.is_file() or not weights_bin.is_file():
        raise RuntimeError("OpenVINO IR 导出后缺少 .xml 或 .bin 文件")

    return {
        "build_format": "openvino-ir",
        "runtime_backend": "openvino",
        "runtime_precision": normalized_precision,
        "output_path": str(output_xml_path),
        "weights_path": str(weights_bin),
        "opset_version": onnx_info["opset_version"],
        "input_shape_mode": onnx_info["input_shape_mode"],
        "input_tensor": onnx_info["input_tensor"],
        "output_tensors": list(ANOMALY_EXPORT_OUTPUT_NAMES),
        "model_input_spec": onnx_info["model_input_spec"],
    }


def _tensorrt_onnx_bytes(path: Path) -> bytes:
    """只在 TensorRT 构建时拆分超限的 FP32 热图 TopK，保持原图评分范围。"""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    model = onnx.load(path)
    graph = model.graph
    constants = {t.name: t for t in graph.initializer}
    consumers = {output.name: {"output"} for output in graph.output}
    for node in graph.node:
        if node.op_type == "Constant":
            for attr in node.attribute:
                if attr.name == "value":
                    constants[node.output[0]] = attr.t
        for name in node.input:
            consumers.setdefault(name, set()).add(node.op_type)

    limit = 3840  # TensorRT 10 ITopKLayer 的单次上限。
    for index in reversed(range(len(graph.node))):
        node = graph.node[index]
        if node.op_type != "TopK" or node.input[1] not in constants:
            continue
        count = int(numpy_helper.to_array(constants[node.input[1]]).item())
        if count <= limit:
            continue
        attrs = {a.name: a.i for a in node.attribute}
        if (attrs.get("largest", 1) != 1 or consumers.get(node.output[1])
                or consumers.get(node.output[0]) != {"ReduceMean"}):
            raise InvalidRequestError(f"TensorRT 不支持此 TopK 操作，K={count}，上限为 {limit}")
        axis = attrs.get("axis", -1)
        source = node.input[0]
        steps, parts = [], []
        for offset in range(0, count, limit):
            prefix = f"{node.output[0]}_part_{offset}"
            size, values, indices = prefix + "_k", prefix + "_values", prefix + "_indices"
            k = min(limit, count - offset)
            graph.initializer.append(helper.make_tensor(size, TensorProto.INT64, [1], [k]))
            steps.append(helper.make_node("TopK", [source, size], [values, indices], axis=axis))
            parts.append(values)
            if offset + k < count:
                # 按索引排除已取元素，保留跨分段边界的同分像素及其真实重数。
                shape, fill, rest = prefix + "_shape", prefix + "_fill", prefix + "_rest"
                steps.append(helper.make_node("Shape", [values], [shape]))
                steps.append(helper.make_node("ConstantOfShape", [shape], [fill],
                    value=helper.make_tensor("", TensorProto.FLOAT, [1], [-float("inf")])))
                steps.append(helper.make_node("ScatterElements", [source, indices, fill], [rest], axis=axis))
                source = rest
        steps.append(helper.make_node("Concat", parts, [node.output[0]], axis=axis))
        del graph.node[index]
        for step in reversed(steps):
            graph.node.insert(index, step)
    return model.SerializeToString()


def _protect_anomaly_reductions(
    network: Any, config: Any, trt: Any, *, protect_softmax: bool = False
) -> None:
    """保护大范围归约、连续矩阵乘法及经验证有精度损失的注意力归一化。"""
    products: set[str] = set()
    large: set[str] = set()
    kinds = trt.LayerType
    for i in range(network.num_layers):
        layer = network.get_layer(i)
        softmax = protect_softmax and layer.type == kinds.SOFTMAX
        if not softmax and layer.type not in (kinds.REDUCE, kinds.MATRIX_MULTIPLY, kinds.UNARY, kinds.ELEMENTWISE):
            continue
        output = layer.get_output(0)
        if output.dtype != trt.float32:
            continue
        inputs = {layer.get_input(j).name for j in range(layer.num_inputs)}
        if layer.type == kinds.MATRIX_MULTIPLY:
            chained = bool(inputs & products)
            products.add(output.name)
            if not chained:
                continue
        elif not softmax and layer.type != kinds.REDUCE and not inputs & large:
            continue
        # 单独保留归约输出仍会在进入下一层时转成 FP16，需覆盖紧随的乘法和倒数。
        if not softmax:
            large.add(output.name)
        layer.precision = trt.float32
        layer.set_output_type(0, trt.float32)
        config.set_flag(trt.BuilderFlag.OBEY_PRECISION_CONSTRAINTS)


def export_anomaly_to_tensorrt_engine(
    *,
    checkpoint_path: Path,
    metadata_path: Path,
    output_engine_path: Path,
    precision: str = "fp32",
    opset_version: int = 17,
    dynamic_batch: bool = False,
    workspace_gib: int = 2,
    calibration_batches: Sequence[np.ndarray] | None = None,
) -> dict[str, Any]:
    """导出纯净前向 TensorRT Engine（支持 FP32 / FP16 / INT8 正常样本熵校准）。"""

    normalized_precision = precision.strip().lower()
    if normalized_precision not in {"fp32", "fp16", "int8"}:
        raise InvalidRequestError(
            "TensorRT Engine 仅支持 fp32、fp16 或 int8 精度",
            details={"precision": precision},
        )
    metadata = read_anomaly_artifact_metadata(metadata_path)
    _ensure_anomaly_export_supported(metadata.model_type, "tensorrt-engine")
    input_spec = metadata.to_model_input_spec()
    height, width = input_spec.spatial_size.hw
    if normalized_precision == "int8":
        if not calibration_batches:
            raise InvalidRequestError("TensorRT INT8 需要正常训练样本进行校准，请提供样本或选择 FP16 / FP32")
        # 校准 profile 的 opt shape 固定为单图。TensorRT 只接收指针，必须先核对缓冲区。
        for batch in calibration_batches:
            if batch.shape != (1, 3, height, width) or batch.dtype != np.float32 or not np.isfinite(batch).all():
                raise InvalidRequestError(f"INT8 校准输入必须是有限的 FP32 张量，形状为 (1, 3, {height}, {width})")
    if not torch.cuda.is_available():
        raise ServiceConfigurationError("当前环境未检测到可用 CUDA GPU，无法构建 TensorRT Engine")

    prepare_tensorrt_python_runtime()
    try:
        import tensorrt as trt
    except ImportError as error:
        raise ServiceConfigurationError("当前环境未安装 tensorrt Python 包") from error

    output_engine_path.parent.mkdir(parents=True, exist_ok=True)
    temp_onnx = output_engine_path.with_suffix(".tmp.onnx")
    try:
        onnx_info = export_anomaly_to_onnx(
            checkpoint_path=checkpoint_path,
            metadata_path=metadata_path,
            output_onnx_path=temp_onnx,
            opset_version=opset_version,
            dynamic_batch=dynamic_batch,
            optimize=False,
        )

        trt_logger = trt.Logger(trt.Logger.WARNING)
        builder = trt.Builder(trt_logger)
        network = builder.create_network(
            1 << int(trt.NetworkDefinitionCreationFlag.EXPLICIT_BATCH)
        )
        parser = trt.OnnxParser(network, trt_logger)
        if not parser.parse(_tensorrt_onnx_bytes(temp_onnx)):
            errors = [str(parser.get_error(i)) for i in range(parser.num_errors)]
            raise RuntimeError(f"TensorRT ONNX 解析失败: {'; '.join(errors)}")

        config = builder.create_builder_config()
        config.set_memory_pool_limit(
            trt.MemoryPoolType.WORKSPACE,
            max(1, int(workspace_gib)) * (1 << 30),
        )

        profile = builder.create_optimization_profile()
        min_shape = (1, 3, height, width)
        opt_shape = (1, 3, height, width)
        max_shape = (4, 3, height, width) if dynamic_batch else (1, 3, height, width)
        profile.set_shape(ANOMALY_EXPORT_INPUT_NAME, min_shape, opt_shape, max_shape)
        config.add_optimization_profile(profile)

        # 混合精度保留的 FP32 操作也遵循标定时的计算精度。
        if hasattr(trt.BuilderFlag, "TF32"):
            config.clear_flag(trt.BuilderFlag.TF32)
        if normalized_precision != "fp32":
            config.set_flag(trt.BuilderFlag.FP16)
            # DINOv3 的半精度注意力会显著改变特征分布。只约束 Softmax，不改变标定和模型。
            _protect_anomaly_reductions(
                network, config, trt,
                protect_softmax=metadata.model_type == FOUNDAD_MODEL_TYPE and metadata.model_scale == "dinov3-base",
            )
        if normalized_precision == "int8":
            config.set_flag(trt.BuilderFlag.INT8)
            calibrator = _make_int8_calibrator_class(trt)(batches=calibration_batches)
            config.int8_calibrator = calibrator
            config.set_calibration_profile(profile)

        serialized_engine = builder.build_serialized_network(network, config)
        if serialized_engine is None:
            raise RuntimeError("TensorRT 构建 Engine 失败（build_serialized_network 返回空）")
        if normalized_precision == "int8" and not calibrator.complete:
            raise RuntimeError("TensorRT 未完整读取本次 INT8 校准数据，拒绝登记引擎")
        output_engine_path.write_bytes(bytes(serialized_engine))
    finally:
        temp_onnx.unlink(missing_ok=True)

    return {
        "build_format": "tensorrt-engine",
        "runtime_backend": "tensorrt",
        "runtime_precision": normalized_precision,
        "output_path": str(output_engine_path),
        "opset_version": onnx_info["opset_version"],
        "tensorrt_version": str(getattr(trt, "__version__", "")),
        "input_shape_mode": onnx_info["input_shape_mode"],
        "optimization_profile_count": 1,
        "input_tensor": onnx_info["input_tensor"],
        "output_tensors": list(ANOMALY_EXPORT_OUTPUT_NAMES),
        "model_input_spec": onnx_info["model_input_spec"],
    }


def _make_int8_calibrator_class(trt_module: Any) -> type:
    """动态构造继承自 ``trt.IInt8EntropyCalibrator2`` 的校准器基类。"""

    class _Calibrator(trt_module.IInt8EntropyCalibrator2):  # type: ignore[misc]
        """基于 PyTorch CUDA 张量显存指针的轻量 INT8 熵校准器（零 pycuda 依赖）。"""

        def __init__(self, *, batches: Sequence[np.ndarray]) -> None:
            super().__init__()
            self._batches = [np.ascontiguousarray(b, dtype=np.float32) for b in batches]
            self._index = 0
            self._device_buffer: torch.Tensor | None = None

        @property
        def complete(self) -> bool:
            """确认本次构建读取了全部校准批次。"""
            return self._index == len(self._batches)

        def get_batch_size(self) -> int:
            return int(self._batches[0].shape[0]) if self._batches else 1

        def get_batch(self, names: list[str]) -> list[int] | None:
            _ = names
            if self._index >= len(self._batches):
                return None
            batch = self._batches[self._index]
            tensor = torch.from_numpy(batch).to(device="cuda:0", dtype=torch.float32).contiguous()
            self._device_buffer = tensor
            torch.cuda.synchronize()
            self._index += 1
            return [int(tensor.data_ptr())]

        def read_calibration_cache(self) -> bytes | None:
            # 重试可能复用输出路径。旧文件不能证明权重和训练样本相同。
            return None

        def write_calibration_cache(self, cache: bytes) -> None:
            pass

    return _Calibrator
