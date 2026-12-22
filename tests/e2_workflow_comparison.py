"""E2 显式无硬件回归。原包和仅变更补丁版本的候选包分别在临时库执行。"""

import base64
import json
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np
import pytest

from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from backend.maintenance.workflow_sdk_migration import prepare_workflow_candidate
from backend.nodes import ExecutionImageRegistry
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_installation import NodePackInstallation
from backend.nodes.runtime_support import register_image_matrix
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.workflows.documents.measurement_resources import (
    MeasurementResourceService,
    PreparedMeasurementResources,
    collect_measurement_references,
)
from backend.service.application.workflows.graph_executor import WorkflowGraphExecutor
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)
from scripts.connector_assets.workflow import build_example
from tests.node_pack_e_lifecycle import _apply, _build, _upgrade_archive
from tests.test_connector_nodes import ASSETS, request, source


@pytest.fixture
def service(tmp_path):
    """每个用例独立保存参考资源、标定和运行结果。"""
    settings = DatasetStorageSettings(root_dir=str(tmp_path / "store"))
    return MeasurementResourceService(LocalDatasetStorage(settings))


@pytest.fixture(scope="module")
def libraries(tmp_path_factory):
    """隔离安装两个版本，核对实际加载摘要和节点版本。"""
    root = tmp_path_factory.mktemp("libraries")
    loaders = []
    packages = {key: _build(key, root) for key in ("opencv.nodes", "connector.nodes")}
    for index in (0, 1):
        store = NodePackInstallation(root / str(index))
        store.initialize()
        for key, archive in packages.items():
            if index:
                archive = _upgrade_archive(archive)[0]
            _apply(store, key, "install", archive, enabled=True)
        loader = LocalNodePackLoader(store.root)
        assert loader.sync() and not loader.load_errors, loader.load_errors
        assert loader.runtime_digests == store.read().digests()
        loaders.append(loader)
    before, after = loaders
    assert all(
        before.runtime_digests[k] != after.runtime_digests[k]
        for k in before.runtime_digests
    )
    return loaders


@contextmanager
def _execution(loader, original, candidate):
    """保留受管包的延迟导入环境，退出时恢复测试进程的原模块。"""
    definitions = {n.node_type_id: n for n in loader.get_workflow_node_definitions()}
    document = original
    if candidate:
        schemas = {k: n.parameter_schema for k, n in definitions.items()}
        document = prepare_workflow_candidate(original, schemas).document
    graph = WorkflowGraphTemplate.model_validate(document)
    required = {node.node_type_id for node in graph.nodes}
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
        node_pack_loader=loader,
        required_node_type_ids=required,
    )
    roots = {
        loader.get_node_pack_runtime_module_prefix(m.node_pack_id, m.version).partition(
            "."
        )[0]
        for m in loader.get_node_pack_manifests()
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(loader, "isolated_registration", True, raising=False)
        with runtime._registration_modules(roots):
            with pytest.MonkeyPatch.context() as registration:
                registration.setattr(loader, "isolated_registration", False)
                runtime.refresh()
            registry = runtime.get_runtime_registry()
            for key in required.intersection(definitions):
                assert (
                    registry.get_node_definition(key).node_pack_version
                    == definitions[key].node_pack_version
                )
            images = ExecutionImageRegistry()
            try:
                yield graph, WorkflowGraphExecutor(registry=registry), images
            finally:
                images.clear()


@pytest.mark.parametrize("legacy_empty", [False, True])
def test_opencv_save(libraries, service, legacy_empty):
    """执行 API 示例 05，比较两次落盘 PNG 与独立 OpenCV 计算结果。"""
    path = Path(
        "docs/api/examples/workflows/05-opencv-process-save-image/save-template.request.json"
    )
    original = json.loads(path.read_text(encoding="utf-8"))["template"]
    if legacy_empty:
        # 内存副本模拟旧参数，受管包拒绝空值，清除后恢复默认行为。
        edge = next(n for n in original["nodes"] if n["node_id"] == "edge_image")
        edge["parameters"]["pre_blur_kernel_size"] = None
    image = np.zeros((128, 192), np.uint8)
    cv2.rectangle(image, (20, 12), (130, 93), 178, -1)
    cv2.circle(image, (103, 51), 23, 63, -1)
    payload = base64.b64encode(cv2.imencode(".png", image)[1]).decode()
    blur = cv2.GaussianBlur(image, (5, 5), 1.2)
    binary = cv2.threshold(blur, 96, 255, cv2.THRESH_BINARY)[1]
    # Canny 在阈值图上默认再做一次 3×3 高斯模糊。
    expected = cv2.Canny(cv2.GaussianBlur(binary, (3, 3), 0), 60, 160)
    assert expected.any()
    for index, loader in enumerate(libraries):
        with _execution(loader, original, index) as (graph, executor, images):
            canny = next(n for n in graph.nodes if n.node_id == "edge_image")
            assert ("pre_blur_kernel_size" in canny.parameters) == (
                legacy_empty and not index
            )
            arguments = {
                "template": graph,
                "input_values": {
                    "request_image_base64": {
                        "image_base64": payload,
                        "media_type": "image/png",
                    }
                },
                "execution_metadata": {
                    "project_id": "example",
                    "application_id": "opencv-save",
                    "workflow_run_id": f"run-{index}",
                    "execution_image_registry": images,
                    "dataset_storage": service.storage,
                },
            }
            if legacy_empty and not index:
                with pytest.raises(ServiceConfigurationError) as caught:
                    executor.execute(**arguments)
                assert caught.value.details["node_type_id"] == "custom.opencv.canny"
                assert caught.value.details["stage"] == "inputs"
                continue
            result = executor.execute(**arguments)
            response = result.outputs["http_response"]
            assert response["status_code"] == 200
            saved = service.storage.resolve(response["body"]["image"]["object_key"])
            actual = cv2.imdecode(np.fromfile(saved, np.uint8), cv2.IMREAD_UNCHANGED)
            np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("family", ["single10_front", "dual08_top"])
@pytest.mark.parametrize(
    "condition,passed", [("reference", True), ("missing_first", False)]
)
def test_connector(libraries, service, family, condition, passed):
    """使用固定标定和参考资源，核对完整判定及显示输出。"""
    assert ASSETS.is_dir(), "需要 connector synthetic-v1 开发资产"
    template, _, _ = build_example(service, ASSETS, project_id="example", family=family)
    original = template.model_dump(mode="json")
    image, *_ = source(family, condition)
    decisions = []
    observations = set()
    previews = []
    for index, loader in enumerate(libraries):
        with _execution(loader, original, index) as (graph, executor, images):
            resources = PreparedMeasurementResources(service.storage).prepare(
                collect_measurement_references(graph), project_id="example"
            )
            payload = register_image_matrix(request(images), image_matrix=image.copy())
            result = executor.execute(
                template=graph,
                input_values={"image": payload},
                execution_metadata={
                    "execution_image_registry": images,
                    "workflow_run_id": "connector-test-run",
                    "project_id": "example",
                    "prepared_measurement_resources": resources,
                },
            )
            decision = result.outputs["result"]["value"].copy()
            assert decision["passed"] is passed
            # 每次 PIN 定位产生新观测 ID。独立验证身份，保留全部测量项参与比较。
            observations.add(decision.pop("observation_id"))
            preview = result.outputs["image"]["image"]["source_image"]["image_base64"]
            assert preview
            previews.append(preview)
            decisions.append(decision)
    assert len(observations) == 2 and all(observations)
    assert decisions[0] == decisions[1]
    assert previews[0] == previews[1]
