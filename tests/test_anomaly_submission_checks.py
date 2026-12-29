"""异常检测预检与提交应使用同一份训练数据与选轮条件。"""

from pathlib import Path

from backend.service.domain.datasets.dataset_export import DatasetExport
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from tests.api_test_support import build_test_headers, create_api_test_context


def test_anomaly_export_preflight_matches_submission(tmp_path: Path) -> None:
    """清单与版本冲突、验证集缺一类或缺少掩膜时，均在入队前拒绝。"""
    ctx = create_api_test_context(
        tmp_path, database_name="anomaly-input.db", enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    storage = ctx.dataset_storage
    key = "projects/project-1/exports/input/manifest.json"
    export = DatasetExport(
        dataset_export_id="export", dataset_id="dataset", dataset_version_id="v1", project_id="project-1",
        format_id="amvision-anomaly-v1", task_type="anomaly", status="completed", manifest_object_key=key,
        split_names=("train", "val"), created_at="2026-12-29T00:00:00Z",
    )
    url = "/api/v1/models/anomaly/training-tasks"
    headers = build_test_headers(scopes="models:read,models:write,datasets:read,tasks:read,tasks:write")
    body = {
        "project_id": "project-1", "dataset_export_id": "export", "dataset_export_manifest_key": key,
        "model_type": "efficient-ad", "model_scale": "small", "output_model_name": "check",
        "execution": {"max_epochs": 10, "batch": {"mode": "fixed", "size": 1}},
        "parameters": {"model": {"checkpoint_selection": "pixel_f1", "resize_mode": "antialias"}},
    }
    samples = [
        {"split": "train", "label": "normal", "image": "a.png"},
        {"split": "val", "label": "normal", "image": "b.png"},
    ]
    manifest = {"dataset_version_id": "v1", "samples": samples}
    try:
        with ctx.session_factory.create_session() as session:
            unit = SqlAlchemyUnitOfWork(session)
            unit.dataset_exports.save_dataset_export(export)
            unit.commit()
        storage.write_json(key, manifest)
        for name in ("a.png", "b.png", "c.png", "mask.png"):
            storage.resolve(key).with_name(name).touch()
        with ctx.client as client:
            def reject(payload: dict, message: str) -> None:
                for endpoint in (url + "/preview", url):
                    result = client.post(endpoint, headers=headers, json=payload)
                    assert result.status_code == 400 and message in result.text, result.text

            reject(body, "同时包含正常和异常")
            samples[0]["label"] = "anomaly"
            storage.write_json(key, manifest)
            reject(body, "缺少正常样本")
            samples[0]["label"] = "normal"
            reject(body | {"dataset_version_id": "v2"}, "数据集版本与所选导出不一致")
            reject(body | {"execution": {"max_epochs": 5}}, "验证间隔")
            samples.append({"split": "val", "label": "anomaly", "image": "c.png"})
            storage.write_json(key, manifest)
            reject(body, "非空区域标注")
            samples[-1]["mask"] = "mask.png"
            storage.write_json(key, manifest)
            result = client.post(url + "/preview", headers=headers, json=body)
            assert result.status_code == 200, result.text
            assert result.json()["dataset_version_id"] == "v1"
            storage.resolve(key).with_name("mask.png").unlink()
            reject(body, "缺少必需的文件")
            # 零样本标定只需要验证集，普通训练仍然必须有正常训练图。
            manifest["samples"] = [samples[1]]
            storage.write_json(key, manifest)
            zero_shot = body | {
                "model_type": "anomalyvfm", "model_scale": "default", "parameters": {},
                "execution": {"max_epochs": 1},
            }
            result = client.post(url + "/preview", headers=headers, json=zero_shot)
            assert result.status_code == 200, result.text
            result = client.post(url, headers=headers, json=zero_shot)
            assert result.status_code == 202, result.text
    finally:
        ctx.session_factory.engine.dispose()
