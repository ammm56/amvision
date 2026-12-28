"""应用包数据集重绑使用正式仓储和数据集导入服务。"""

import json
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace

import pytest

from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows import app_package_resources as resources
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from tests.test_mvtec_anomaly_dataset_format import (
    DatasetImportRequest,
    _build_zip_bytes,
    _create_import_export_env,
    _mask_bytes,
    _png_bytes,
)


def _import(tmp_path, project):
    """在独立库导入同名数据，模拟两台工控机。"""
    tmp_path.mkdir(exist_ok=True)
    factory, storage, importer, _ = _create_import_export_env(tmp_path)
    archive = _build_zip_bytes(
        {
            "part/train/good/001.png": _png_bytes(32, 24),
            "part/test/scratch/003.png": _png_bytes(32, 24),
            "part/ground_truth/scratch/003_mask.png": _mask_bytes(32, 24, has_defect=True),
        }
    )
    version = importer.import_dataset(
        DatasetImportRequest(
            project_id=project,
            dataset_id=project + "-ds",
            package_file_name="part.zip",
            task_type="anomaly",
            format_type=None,
        ),
        package_file=BytesIO(archive),
    ).dataset_version

    return _service(factory, storage, project), version


def _service(factory, storage, project):
    @contextmanager
    def unit():
        with factory.create_session() as session:
            yield SqlAlchemyUnitOfWork(session)

    return SimpleNamespace(
        project=project, versions=SimpleNamespace(_open_unit_of_work=unit, dataset_storage=storage)
    )


def _graph(version, **options):
    """只给系统导出节点设置固定来源。"""
    params = dict(
        dataset_id=version.dataset_id,
        dataset_version_id=version.dataset_version_id,
        format_id="mvtec-anomaly-v1",
        **options,
    )
    node = {
        "node_id": "send",
        "node_type_id": "custom.amvar.system.dataset-export.submit",
        "parameters": params,
    }
    return {"application": {"template": {"nodes": [node]}}, "versions": [], "runtimes": [], "triggers": []}


def _params(graph):
    return graph["application"]["template"]["nodes"][0]["parameters"]


def _mapping(deps, version):
    return {row["key"]: getattr(version, row["kind"]) for row in deps["refs-draft"]}


def test_rebind_sample_and_recheck_mask_before_commit(tmp_path):
    """保留选择范围，文件发生变化时拒绝提交，不残留部分重绑。"""
    src, first = _import(tmp_path / "a", "one")
    dst, second = _import(tmp_path / "b", "two")
    sample, target = [next(s for s in v.samples if s.split == "test") for v in (first, second)]
    graph = _graph(first, selection={"mode": "ids", "sample_ids": [sample.sample_id]})
    deps = resources.portable_resources(src, graph)
    assert sample.sample_id not in str((graph, deps))
    saved = deepcopy(graph)
    mapping = _mapping(deps, second)
    _, issues = resources.resolve_resources(dst, graph, deps, mapping)
    assert not issues
    assert _params(graph)["selection"]["sample_ids"] == [target.sample_id]
    mask = next((tmp_path / "b/storage").rglob("*.asset-mask"))
    mask.write_bytes(b"changed")
    graph = deepcopy(saved)
    _, issues = resources.resolve_resources(dst, graph, deps, mapping)
    assert "send" in issues[0]["message"] and "sample_ids" in issues[0]["message"]
    assert graph == saved


@pytest.mark.parametrize("missing", [True, False])
def test_selected_mask_error_identifies_sample(tmp_path, missing):
    """损坏的指定附件必须指出节点、字段、样本及文件，不能对空字节生成凭据。"""
    src, version = _import(tmp_path, "one")
    sample = next(s for s in version.samples if s.split == "test")
    graph = _graph(version, selection={"mode": "ids", "sample_ids": [sample.sample_id]})
    mask = next(tmp_path.rglob("*.asset-mask"))
    if missing:
        mask.unlink()
    else:
        mask.write_bytes(b"")
    with pytest.raises(InvalidRequestError) as error:
        resources.portable_resources(src, graph)
    for part in ("send", "selection.sample_ids", sample.sample_id, mask.name):
        assert part in str(error.value)


def test_recalibration_requires_validation_split_after_rebinding(tmp_path):
    """来自另一项目的训练集、测试集均不能代替重标定验证集。"""
    src, first = _import(tmp_path / "a", "one")
    dst, second = _import(tmp_path / "b", "two")
    graph = _graph(first)
    node = graph["application"]["template"]["nodes"][0]
    node["node_type_id"] = "custom.amvar.system.model-recalibration.submit"
    node["parameters"] = {"dataset_version_id": first.dataset_version_id}
    deps = resources.portable_resources(src, graph)
    saved = deepcopy(graph)
    _, issues = resources.resolve_resources(dst, graph, deps, _mapping(deps, second))
    assert "send.dataset_version_id" in issues[0]["message"]
    assert "val" in issues[0]["message"]
    assert graph == saved


def test_invalid_export_range_cannot_leave_source(tmp_path):
    """空交集、失效标识和错误格式在导出应用时就能定位。"""
    src, version = _import(tmp_path, "one")
    for changes in [
        {"selection": {"mode": "ids", "sample_ids": ["missing"]}},
        {"selection": {"mode": "filter", "split": "test"}, "included_splits": ["train"]},
        {"selection": {"mode": "filter", "category_id": 999}},
        {"format_id": "coco-detection-v1"},
        {"output_object_prefix": "projects/old/export"},
        {"dataset_version_id": "", "source_category_ids": [0]},
    ]:
        graph = _graph(version)
        _params(graph).update(changes)
        with pytest.raises(InvalidRequestError, match="send"):
            resources.portable_resources(src, graph)


def test_same_ids_on_two_machines_are_not_sample_identity(tmp_path):
    """即使项目和样本主键全部相同，也必须校验文件内容。"""
    from tests.test_dataset_export_api import (
        _build_dataset_version,
        _seed_dataset_version,
    )

    def machine(root):
        root.mkdir()
        factory, storage, _, _ = _create_import_export_env(root)
        version = _build_dataset_version(dataset_version_id="same")
        # 另一个同名样本在磁盘上缺失，应只影响实际选中它的节点。
        other = replace(version.samples[0], image_id=2, sample_id="missing", annotations=())
        version = replace(version, samples=(*version.samples, other))
        _seed_dataset_version(session_factory=factory, dataset_storage=storage, dataset_version=version)

        next(root.rglob("missing/train-1.jpg")).unlink()
        return _service(factory, storage, "project-1"), version

    first, version = machine(tmp_path / "a")
    second, _ = machine(tmp_path / "b")
    graph = _graph(version, selection={"mode": "ids", "sample_ids": ["sample-1"]})
    _params(graph)["format_id"] = "coco-detection-v1"
    deps = resources.portable_resources(first, graph)
    assert not resources.resolve_resources(second, deepcopy(graph), deps, {})[1]
    next((tmp_path / "b").rglob("train-1.jpg")).write_bytes(b"different")
    assert "sample_ids" in resources.resolve_resources(second, graph, deps, {})[1][0]["message"]
    _params(graph).pop("selection")
    assert "导出范围" in resources.resolve_resources(second, graph, deps, {})[1][0]["message"]
    next(r for r in deps["refs-draft"] if r["kind"] == "dataset_version_id").pop("export_scopes_v1")
    with pytest.raises(InvalidRequestError, match="重新导出"):
        resources.resolve_resources(second, graph, deps, {})


def test_fixed_selection_cannot_be_carried_to_dynamic_version(monkeypatch):
    """动态节点仍能传入来源，但不允许沿用其他版本的固定编号。"""
    from backend.service.application.workflows.host_operations.service.datasets import (
        dataset_export_submit,
    )
    from tests.test_workflow_project_scope import submission

    monkeypatch.setattr(dataset_export_submit, "require_workflow_service_node_runtime", lambda _: None)
    request = submission(
        {"dataset_version_id": "one", "source_category_ids": [0]}, {"dataset_version_id": "two"}
    )
    with pytest.raises(InvalidRequestError, match="dataset_version_id"):
        dataset_export_submit.CORE_NODE_SPEC.handler(request)


def test_pose_category_remap_preserves_keypoint_schema():
    """重排坐标类别时关键点定义跟随原类别。"""
    from backend.service.application.datasets.exports.transfer_options import (
        apply_category_order,
    )
    from tests.test_dataset_export_api import _build_dataset_version

    version = _build_dataset_version(dataset_version_id="pose")
    version = replace(
        version,
        task_type="pose",
        samples=(),
        categories=(*version.categories, replace(version.categories[0], category_id=1, name="nut")),
        metadata={"pose_category_schemas": {"0": {"keypoints": ["x"]}, "1": {"keypoints": ["y"]}}},
    )
    result = apply_category_order(version, [1, 0], [])
    assert result.metadata["pose_category_schemas"]["0"]["keypoints"] == ["y"]
    assert version.metadata["pose_category_schemas"]["0"]["keypoints"] == ["x"]


def test_dataset_scope_zip_draft_and_release(tmp_path):
    """同编号异义不能映射。重编号后草稿筛选和发布版显式选择应分别恢复。"""
    from backend.service.application.workflows.app_package_archive import unpack
    from backend.service.application.workflows.workflow_service import (
        LocalWorkflowJsonService,
    )
    from tests.test_dataset_export_api import (
        _build_dataset_version,
        _seed_dataset_version,
    )
    from tests.test_workflow_app_packages import (
        PACKAGES,
        _create_runtime_api_client,
        _publish_current_draft,
        _save_example_documents,
        build_test_headers,
        ok,
    )

    client, factory, storage = _create_runtime_api_client(
        tmp_path, database_name="binding.db", enable_local_buffer_broker=False
    )
    headers = build_test_headers(scopes="*")
    target = PACKAGES.replace("project-1", "project-2")
    try:
        with client:
            template, app = _save_example_documents(
                client=client, dataset_storage=storage, example_name="dataset_export_submit"
            )
            docs = LocalWorkflowJsonService(
                dataset_storage=storage, node_catalog_registry=client.app.state.node_catalog_registry
            )
            for label, category, name in [("source", 0, "bolt"), ("bad", 0, "nut"), ("good", 1, "bolt")]:
                version = _build_dataset_version(dataset_version_id="version-" + label)
                sample = version.samples[0]
                ann = replace(sample.annotations[0], annotation_id="ann-" + label, category_id=category)
                version = replace(
                    version,
                    project_id="project-1" if label == "source" else "project-2",
                    dataset_id="set-" + label,
                    categories=(replace(version.categories[0], category_id=category, name=name),),
                    samples=(replace(sample, sample_id="sample-" + label, annotations=(ann,)),),
                )
                _seed_dataset_version(
                    session_factory=factory, dataset_storage=storage, dataset_version=version
                )

            for choice in [
                {"mode": "ids", "sample_ids": ["sample-source"]},
                {"mode": "filter", "category_id": 0},
            ]:
                raw = template.model_dump(mode="json")
                raw["nodes"][1]["parameters"] = {
                    "dataset_id": "set-source",
                    "dataset_version_id": "version-source",
                    "format_id": "coco-detection-v1",
                    "source_category_ids": [0],
                    "category_names": ["part"],
                    "selection": choice,
                }
                docs.save_template(project_id="project-1", template=type(template).model_validate(raw))
                if choice["mode"] == "ids":
                    _publish_current_draft(
                        client=client,
                        headers=headers,
                        application_id=app.application_id,
                        release_notes="选择一个样本",
                    )

            def download(url, application_id):
                body = {"application_id": application_id}
                preview = ok(client.post(url + "/export/preview", headers=headers, json=body))
                response = client.post(
                    url + "/export", headers=headers, json={**body, "revision": preview["revision"]}
                )
                assert response.is_success, response.text
                return response.content

            content = download(PACKAGES, app.application_id)
            assert b"sample-source" not in content
            files = {"package": ("app.zip", content)}
            report = ok(client.post(target + "/import/preview", headers=headers, files=files))
            assert len(report["resources"]) == 2
            assert "export_scopes_v1" not in str(report)

            def options(label):
                values = {"dataset_id": "set-" + label, "dataset_version_id": "version-" + label}
                mappings = {r["key"]: values[r["kind"]] for r in report["resources"]}
                return {"options": json.dumps({"display_name": "导入测试", "mappings": mappings})}

            for label in ("bad", "good"):
                checked = ok(
                    client.post(
                        target + "/import/validate", headers=headers, files=files, data=options(label)
                    )
                )
                if label == "bad":
                    assert any("source_category_ids" in i["message"] for i in checked["issues"])
                else:
                    assert not checked["issues"]

            def submit(key):
                return client.post(
                    target + "/import",
                    files=files,
                    data=options("good"),
                    headers={**headers, "Idempotency-Key": key},
                )

            image = next(storage.root_dir.rglob("sample-good/train-1.jpg"))
            original = image.read_bytes()
            image.write_bytes(b"changed")
            assert submit("stale").status_code == 409
            assert not docs.list_applications(project_id="project-2")
            image.write_bytes(original)
            saved = ok(submit("valid"))
            restored = unpack(download(target, saved["application_id"]))
            draft = restored.application.template.nodes[1].parameters
            assert draft["selection"]["category_id"] == 1
            assert draft["source_category_ids"] == [1] and draft["category_names"] == ["part"]
            published = restored.versions[0].document.template.nodes[1].parameters
            assert published["selection"]["sample_ids"] == [resources.digest("sample-good")]
    finally:
        factory.engine.dispose()
