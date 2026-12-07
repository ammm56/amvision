"""在独立进程内验证原生模型加载、预测和关闭不依赖 PyTorch。"""

from __future__ import annotations

import importlib.abc
import sys
from dataclasses import replace
from pathlib import Path


class RejectTorch(importlib.abc.MetaPathFinder):
    """禁止首次导入 torch，使间接依赖回归立即暴露。"""

    def find_spec(self, fullname, path=None, target=None):
        """检查请求的模块名，不影响其他依赖的正常查找。"""
        if fullname == "torch":
            raise AssertionError("原生推理意外导入 torch")
        return None


def run_probe(root: Path, backend: str) -> None:
    """使用真实 ONNX/OpenVINO 引擎执行小模型，临时文件仅写入 root。"""
    sys.meta_path.insert(0, RejectTorch())
    import cv2
    import numpy as np
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    from backend.service.application.runtime.contracts.classification.prediction import (
        ClassificationPredictionRequest,
    )
    from backend.service.application.runtime.contracts.detection.prediction import (
        DetectionPredictionRequest,
    )
    from backend.service.application.runtime.tasks.classification_model_runtime import (
        DefaultClassificationModelRuntime,
    )
    from backend.service.application.runtime.tasks.detection_model_runtime import (
        DefaultDetectionModelRuntime,
    )
    from backend.service.application.support.resource_cleanup import (
        release_model_task_resources,
    )
    from tests.runtime_pool_test_support import (
        build_test_runtime_target,
        create_test_dataset_storage,
    )

    storage = create_test_dataset_storage(root)
    encoded, image = cv2.imencode(".png", np.full((64, 64, 3), 128, np.uint8))
    assert encoded
    for task, families in (
        ("classification", ("yolov8", "yolo11", "yolo26")),
        ("detection", ("yolox", "yolov8", "yolo11", "yolo26")),
    ):
        for family in families:
            target = build_test_runtime_target(
                dataset_storage=storage,
                runtime_backend=backend,
                device_name="cpu",
                runtime_precision="fp32",
                runtime_artifact_file_type="onnx",
                runtime_artifact_file_name=f"{family}-{task}.onnx",
            )
            target = replace(
                target, model_type=family, task_type=task, labels=("a", "b", "c")
            )
            graph_input = helper.make_tensor_value_info(
                "images", TensorProto.FLOAT, [1, 3, 64, 64]
            )
            if task == "classification":
                nodes = [
                    helper.make_node("GlobalAveragePool", ["images"], ["mean"]),
                    helper.make_node("Flatten", ["mean"], ["output"], axis=1),
                ]
                shape = [1, 3]
                initializers = []
                runtime = DefaultClassificationModelRuntime()
                request = ClassificationPredictionRequest(
                    top_k=3, save_result_image=True, input_image_bytes=image.tobytes()
                )
            else:
                # 固定候选框仍经过真实引擎、图像预处理、NMS 与预览绘制。
                values = (
                    [16, 16, 8, 8]
                    + ([1] if family == "yolox" else [])
                    + [0.1, 0.2, 0.9]
                )
                prediction = np.array([[values]], dtype=np.float32)
                shape = list(prediction.shape)
                initializers = [
                    numpy_helper.from_array(prediction, "prediction"),
                    numpy_helper.from_array(np.array(0, np.float32), "zero"),
                ]
                nodes = [
                    helper.make_node("ReduceMean", ["images"], ["mean"], keepdims=0),
                    helper.make_node("Mul", ["mean", "zero"], ["offset"]),
                    helper.make_node("Add", ["prediction", "offset"], ["output"]),
                ]
                runtime = DefaultDetectionModelRuntime()
                request = DetectionPredictionRequest(
                    score_threshold=0.5,
                    save_result_image=True,
                    input_image_bytes=image.tobytes(),
                )
            graph = helper.make_graph(
                nodes,
                "native-import-probe",
                [graph_input],
                [helper.make_tensor_value_info("output", TensorProto.FLOAT, shape)],
                initializer=initializers,
            )
            model = helper.make_model(
                graph, opset_imports=[helper.make_opsetid("", 13)], ir_version=8
            )
            onnx.checker.check_model(model)
            onnx.save(model, target.runtime_artifact_path)
            session = runtime.load_session(
                dataset_storage=storage, runtime_target=target
            )
            try:
                result = session.predict(request)
                assert result.image_width == result.image_height == 64
                assert result.preview_image_bytes
                assert result.runtime_session_info.backend_name == backend
                if task == "detection":
                    assert len(result.detections) == 1
                    assert result.detections[0].class_id == 2
                else:
                    assert len(result.categories) == 3
            finally:
                release_model_task_resources(session)
                del session
            assert "torch" not in sys.modules, (family, task, backend)
            print(f"{family}/{task}/{backend}: load, predict, close OK", flush=True)


if __name__ == "__main__":
    run_probe(Path(sys.argv[1]), sys.argv[2])
