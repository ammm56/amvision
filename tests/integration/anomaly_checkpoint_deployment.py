"""使用已有项目数据和单份异常检测训练产物，逐后端转换并在真实部署子进程中复测。"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from contextlib import closing
from pathlib import Path
from time import perf_counter
from uuid import uuid4

# 每种后端使用独立进程，避免加载多个 GPU 运行库后影响计时及显存。
FILES = {
    "pytorch": "model_checkpoint.pt",
    "onnxruntime": "model.optimized.onnx",
    "openvino": "model.xml",
    "tensorrt": "model.engine",
}


def digest(path: Path) -> str:
    """计算文件摘要，防止复用其他轮次、其他参数生成的文件。"""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_rows(path: Path, rows: list[dict]) -> None:
    """只在全部样本完成后发布结果，避免中断时误读旧数据。"""
    draft = path.with_suffix(".partial")
    with draft.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    draft.replace(path)


def _version_bundle(version_id: str):
    """读取开发项目的数据集版本，验收过程不登记新版本。"""
    from backend.service.application.models.anomaly.dataset_loader import (
        load_anomaly_samples_from_dataset_version,
    )
    from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
    from tests.integration.test_project_runtime_parity import _project_store

    factory, source = _project_store()
    try:
        with closing(SqlAlchemyUnitOfWork(factory.create_session())) as uow:
            version = uow.datasets.get_dataset_version(version_id)
        return version, load_anomaly_samples_from_dataset_version(version, source)
    finally:
        factory.engine.dispose()


def export(root: Path, backend: str, precision: str = "fp32") -> None:
    """调用正式转换器，记录转换时间及输入、输出摘要。"""
    from backend.service.application.models.anomaly import exporter

    folder = root if precision == "fp32" else root / precision
    path = folder / FILES[backend]
    args = {
        "checkpoint_path": root / FILES["pytorch"],
        "metadata_path": root / "metadata.json",
    }
    record = {k: digest(v) for k, v in args.items()}
    trained = json.loads((root / "trained.json").read_text(encoding="utf-8"))
    if trained["sha256"] != record["checkpoint_path"]:
        raise ValueError("检查点与训练记录的 SHA-256 不一致，已停止转换")
    record["precision"] = precision
    batches = None
    if precision == "int8":
        from backend.service.application.models.anomaly.conversion_task_service import (
            int8_calibration_batches,
            int8_training_images,
        )

        _, bundle = _version_bundle(trained["dataset"])
        paths = int8_training_images(bundle)
        assert not set(paths).intersection(
            i.image_path for i in (*bundle.val, *bundle.test)
        )
        batches = int8_calibration_batches(paths, args["metadata_path"])
        record["calibration_samples"] = [
            i.sample_id for i in bundle.train if i.image_path in paths
        ]
        record["calibration_batches"] = len(batches)
    started = perf_counter()
    if backend == "onnxruntime":
        result = exporter.export_anomaly_to_onnx(
            **args, output_onnx_path=path, optimize=True
        )
    elif backend == "openvino":
        result = exporter.export_anomaly_to_openvino_ir(
            **args, output_xml_path=path, precision=precision
        )
    elif backend == "tensorrt":
        result = exporter.export_anomaly_to_tensorrt_engine(
            **args,
            output_engine_path=path,
            precision=precision,
            calibration_batches=batches,
        )
    else:
        raise ValueError("PyTorch 权重无需转换")
    record["seconds"] = perf_counter() - started
    record["outputs"] = {path.name: digest(path)}
    if backend == "openvino":
        record["outputs"]["model.bin"] = digest(path.with_suffix(".bin"))
    record["build_format"] = result["build_format"]
    (folder / f"{backend}.json").write_text(
        json.dumps(record, indent=2), encoding="utf-8"
    )
    print("EXPORTED", root.name, backend, precision, record["seconds"], flush=True)


def deploy(
    root: Path,
    backend: str,
    version_id: str,
    operator_threads: int | None = None,
    precision: str = "fp32",
) -> None:
    """加载项目版本，只在验收目录创建临时部署的预测结果。"""
    import numpy as np

    from backend.service.application.models.anomaly.artifact_metadata import (
        read_anomaly_artifact_metadata,
    )
    from backend.service.application.models.anomaly.dataset_loader import (
        load_binary_mask,
    )
    from backend.service.application.runtime.contracts.anomaly.prediction import (
        AnomalyPredictionRequest,
    )
    from backend.service.application.runtime.deployment.deployment_process_config import (
        DeploymentProcessConfig,
    )
    from backend.service.application.runtime.deployment.deployment_process_settings import (
        DeploymentProcessSupervisorConfig,
    )
    from backend.service.application.runtime.deployment.deployment_process_supervisor import (
        DeploymentProcessSupervisor,
    )
    from backend.service.application.runtime.targets.runtime_target import (
        RuntimeTargetSnapshot,
    )
    from backend.service.domain.deployments.deployment_runtime_configuration import (
        build_default_runtime_configuration,
    )
    from backend.service.infrastructure.object_store.local_dataset_storage import (
        DatasetStorageSettings,
        LocalDatasetStorage,
    )

    meta = root / "metadata.json"
    ckpt = root / FILES["pytorch"]
    folder = root if precision == "fp32" else root / precision
    artifact = folder / FILES[backend]
    metadata = read_anomaly_artifact_metadata(meta)
    metrics = json.loads((root / "training_metrics.json").read_text(encoding="utf-8"))[
        "fit_metrics"
    ]
    if metadata.model_type in {"patchcore", "mh-patchcore"}:
        # 特征库只拟合一次，没有训练轮次可以选择。
        epoch = 1
    else:
        metric = metrics["checkpoint_selection"]
        if metric not in {"image_auroc", "pixel_f1"}:
            raise ValueError("此验收需要按独立验证集选出的权重")
        epoch = max(metrics["validation_history"], key=lambda row: row[metric])["epoch"]
        assert epoch == metrics["checkpoint_epoch"]
    weight_hash, metadata_hash = digest(ckpt), digest(meta)
    trained = json.loads((root / "trained.json").read_text(encoding="utf-8"))
    if (trained["dataset"], trained["sha256"]) != (version_id, weight_hash):
        raise ValueError("数据集版本或检查点 SHA-256 与训练记录不一致，已停止部署")
    build = None
    if backend != "pytorch":
        record = json.loads((folder / f"{backend}.json").read_text(encoding="utf-8"))
        assert record.get("precision", "fp32") == precision
        assert (
            record["checkpoint_path"] == weight_hash
            and record["metadata_path"] == metadata_hash
        )
        for file, sha in record["outputs"].items():
            assert digest(folder / file) == sha
        build = record["build_format"]
    version, bundle = _version_bundle(version_id)
    assert bundle.val and bundle.test
    base = Path("data").resolve()
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=base))
    device = "cuda:0" if backend in ("pytorch", "tensorrt") else "cpu"
    key = f"validation-{uuid4().hex[:16]}"
    spec = metadata.to_model_input_spec()
    target = RuntimeTargetSnapshot(
        project_id=version.project_id,
        model_id=key,
        model_version_id=key,
        model_type=metadata.model_type,
        model_scale=metadata.model_scale,
        model_name=root.name,
        model_build_id=key if build else None,
        task_type="anomaly",
        source_kind="training-output",
        runtime_profile_id=None,
        runtime_backend=backend,
        device_name=device,
        runtime_precision=precision,
        input_size=spec.spatial_size.hw[::-1],
        labels=("normal", "anomaly"),
        runtime_artifact_file_id=key,
        runtime_artifact_storage_uri=artifact.relative_to(base).as_posix(),
        runtime_artifact_path=artifact,
        runtime_artifact_file_type=build or "checkpoint",
        model_config={
            "anomaly_metadata_storage_uri": meta.relative_to(base).as_posix()
        },
        model_input_spec=spec,
    )
    config = DeploymentProcessConfig(
        deployment_instance_id=key,
        project_id=version.project_id,
        runtime_target=target,
        runtime_configuration=build_default_runtime_configuration(
            runtime_backend=backend, device_name=device
        ),
    )
    settings = DeploymentProcessSupervisorConfig()
    if operator_threads is not None:
        if operator_threads < 1:
            raise ValueError("算子线程数必须为正整数")
        settings = DeploymentProcessSupervisorConfig(
            operator_thread_count=operator_threads
        )
    manager = DeploymentProcessSupervisor(
        dataset_storage_root_dir=str(base),
        dataset_storage=storage,
        runtime_mode="async",
        settings=settings,
    )
    output = folder / (
        f"{backend}-{operator_threads}t" if operator_threads else backend
    )
    output.mkdir(exist_ok=True)
    results = output / "rows.csv"
    if results.exists():
        results.replace(output / "rows.previous.csv")
    manager.start()
    try:
        start = perf_counter()
        status = manager.start_deployment(config)
        startup = perf_counter() - start
        assert status.process_state == "running" and status.process_id
        print("READY", root.name, backend, status.process_id, startup, flush=True)
        rows = []
        for index, item in enumerate((bundle.val[0], *bundle.test)):
            prefix = (output / str(index)).relative_to(base).as_posix()
            request = AnomalyPredictionRequest(
                input_uri=item.image_path.resolve().relative_to(base).as_posix(),
                extra_options={"artifact_object_prefix": prefix},
            )
            start = perf_counter()
            response = manager.run_inference(
                config=config, request=request
            ).execution_result
            elapsed = (perf_counter() - start) * 1000
            if not index:
                continue
            assert response.runtime_session_info.runtime_backend == backend
            assert response.runtime_session_info.runtime_precision == precision
            assert np.isfinite(response.raw_score) and np.isfinite(
                response.anomaly_score
            )
            assert (
                response.mask_object_key == prefix + "/mask.png"
                and response.heatmap_object_key == prefix + "/heatmap.png"
            )
            mask = load_binary_mask(storage.resolve(response.mask_object_key)) > 0
            assert mask.shape == (response.image_height, response.image_width)
            truth = (
                load_binary_mask(item.mask_path) > 0
                if item.mask_path
                else np.zeros_like(mask)
            )
            assert truth.shape == mask.shape
            tp = int((mask & truth).sum())
            rows.append(
                {
                    "sample": item.sample_id,
                    "precision": precision,
                    "epoch": epoch,
                    "dataset_version": version_id,
                    "checkpoint_sha256": weight_hash,
                    "metadata_sha256": metadata_hash,
                    "path": (item.defect or "good") + "/" + item.image_path.name,
                    "label": int(item.is_anomaly),
                    "pred": int(response.is_anomalous),
                    "raw": response.raw_score,
                    "score": response.anomaly_score,
                    "image_threshold": response.decision_threshold,
                    "pixel_threshold": response.pixel_threshold,
                    "tp": tp,
                    "fp": int(mask.sum()) - tp,
                    "fn": int(truth.sum()) - tp,
                    "regions": len(response.defect_regions),
                    "session_ms": response.latency_ms,
                    "elapsed_ms": elapsed,
                    "startup_seconds": startup,
                    "pid": status.process_id,
                }
            )
            if index % 10 == 0:
                print("IMAGE", backend, index, elapsed, flush=True)
        assert manager.get_status(config).process_id == status.process_id
        write_rows(results, rows)
        print("FINISHED", root.name, backend, len(rows), flush=True)
    finally:
        try:
            manager.stop_deployment(config)
        finally:
            manager.stop()


def check_fp16_parity(rows: list[dict]) -> None:
    """检查同后端精度变化，避免两份退化输出因判定相同而通过。"""
    from sklearn.metrics import roc_auc_score

    labels = [int(r["label"]) for r in rows]
    if {int(r["label"]) for r in rows if r["pred"] == r["label"]} != {0, 1}:
        raise AssertionError("正常与异常样本均须有正确判定")
    if any(r["changed"] for r in rows):
        raise AssertionError("FP16 改变了整图判定")
    if any(int(r["fp32_tp"]) and not int(r["tp"]) for r in rows):
        raise AssertionError("FP16 丢失已命中的标注区域")

    def metrics(prefix: str) -> tuple[float, float]:
        """按全部原图的像素累计 F1，按原始分数计算整图 AUROC。"""
        tp, fp, fn = (sum(int(r[prefix + key]) for r in rows) for key in ("tp", "fp", "fn"))
        if not tp:
            raise AssertionError("没有命中任何标注区域")
        auc = roc_auc_score(labels, [float(r[prefix + "raw"]) for r in rows])
        return 2 * tp / (2 * tp + fp + fn), float(auc)

    ref_f1, ref_auc = metrics("fp32_")
    f1, auc = metrics("")
    if abs(f1 - ref_f1) > 0.01 or ref_auc - auc > 0.01:
        raise AssertionError(f"FP16 超出验收范围，像素 F1 {ref_f1} → {f1}，整图 AUROC {ref_auc} → {auc}")


def compare(root: Path, precision: str = "fp32", target: str | None = None) -> None:
    """逐图比较真实输出。掩膜逐像素异或，热图按返回的 8 位灰度值统计。"""
    import numpy as np
    from PIL import Image

    def image(backend: str, index: int, name: str) -> np.ndarray:
        """读取部署进程写出的单通道 PNG，采用有符号运算。"""
        with Image.open(root / backend / str(index) / f"{name}.png") as png:
            return np.asarray(png.convert("L"), dtype=np.int16)

    rows = {}
    reference = "pytorch"
    folders = list(FILES)
    if precision != "fp32":
        if not target:
            raise ValueError("低精度对照需要指定后端")
        reference = target
        folders = [target, f"{precision}/{target}"]
    for backend in folders:
        with (root / backend / "rows.csv").open(encoding="utf-8-sig") as stream:
            rows[backend] = list(csv.DictReader(stream))
    baseline = rows[reference]
    assert baseline and len({r["sample"] for r in baseline}) == len(baseline)
    assert all(r["precision"] == "fp32" for r in baseline)
    assert all(len(group) == len(baseline) for group in rows.values())
    details = []
    for index, ref in enumerate(baseline, start=1):
        mask = image(reference, index, "mask")
        heat = image(reference, index, "heatmap")
        for backend, group in rows.items():
            r = group[index - 1]
            if precision != "fp32":
                if backend == reference:
                    continue
                assert r["precision"] == precision
            for k in (
                "sample",
                "label",
                "epoch",
                "checkpoint_sha256",
                "metadata_sha256",
                "dataset_version",
                "image_threshold",
                "pixel_threshold",
            ):
                assert r[k] == ref[k], (index, backend, k)
            pred = image(backend, index, "mask")
            values = image(backend, index, "heatmap")
            assert pred.shape == values.shape == mask.shape == heat.shape
            tp, fp, fn = (int(r[k]) for k in ("tp", "fp", "fn"))
            assert np.count_nonzero(pred) == tp + fp
            assert tp + fn == int(ref["tp"]) + int(ref["fn"])
            union = tp + fp + fn
            details.append(
                {
                    "backend": backend,
                    **r,
                    "changed": int(ref["pred"] != r["pred"]),
                    "fp32_pred": ref["pred"],
                    "fp32_raw": ref["raw"],
                    "fp32_session_ms": ref["session_ms"],
                    "fp32_score": ref["score"],
                    "fp32_elapsed_ms": ref["elapsed_ms"],
                    "fp32_tp": ref["tp"],
                    "fp32_fp": ref["fp"],
                    "fp32_fn": ref["fn"],
                    "fp32_regions": ref["regions"],
                    "score_abs": abs(float(ref["score"]) - float(r["score"])),
                    "mask_xor": int(np.count_nonzero(pred != mask)),
                    "heat_max": int(np.abs(heat - values).max()),
                    "heat_mae": float(np.abs(heat - values).mean()),
                    "f1": 2 * tp / (tp + union) if union else "",
                    "iou": tp / union if union else "",
                }
            )
    dest = root if precision == "fp32" else root / precision / reference
    write_rows(dest / "comparison.csv", details)
    changes = sum(d["changed"] for d in details)
    largest = max(d["score_abs"] for d in details)
    print(root.name, len(details), "判定差异", changes, "最大分差", largest)
    if precision == "fp16":
        check_fp16_parity(details)
    if precision == "fp32" and (changes or largest > 1e-3):
        raise AssertionError("判定或整图分差超出验收范围，详见 comparison.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["export", "deploy", "compare"])
    parser.add_argument("root", type=Path)
    parser.add_argument("backend", nargs="?", choices=FILES)
    parser.add_argument("--dataset-version-id")
    parser.add_argument("--precision", choices=["fp32", "fp16", "int8"], default="fp32")
    parser.add_argument(
        "--operator-threads", type=int, help="单独记录指定算子线程数的结果"
    )
    options = parser.parse_args()
    directory = options.root.resolve()
    directory.relative_to(Path("data/validation").resolve())
    if options.precision != "fp32" and not (
        options.backend == "tensorrt"
        or (options.backend == "openvino" and options.precision == "fp16")
    ):
        parser.error("低精度验收支持 OpenVINO FP16、TensorRT FP16 / INT8")
    if options.action == "compare":
        compare(directory, options.precision, options.backend)
    elif not options.backend:
        parser.error("转换和部署需要指定后端")
    elif options.action == "export":
        export(directory, options.backend, options.precision)
    elif options.dataset_version_id:
        deploy(
            directory,
            options.backend,
            options.dataset_version_id,
            options.operator_threads,
            options.precision,
        )
    else:
        parser.error("部署验收必须明确指定数据集版本")
