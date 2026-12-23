"""通过受管包工作流注册器执行代表节点，仅替换设备、网络与模型边界。"""

from contextlib import nullcontext
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import pytest
import sqlalchemy as sa

from backend.nodes import ExecutionImageRegistry
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.application.runtime.resource_scope import (
    get_or_create_workflow_resource_scope,
)
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.model_sessions import (
    WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY,
    WorkflowModelSessionReference,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)

_NODES = {
    "amvar.system-nodes": "custom.amvar.system.task.result",
    "amvar.ui-nodes": "custom.amvar.ui.value-preview",
    "barcode.nodes": "custom.barcode.qr-code-decode",
    "camera.nodes": "custom.camera.usb.enumerate-devices",
    "connector.nodes": "custom.connector.pin-array-locate",
    "database.nodes": "custom.database.sql.upsert",
    "hello.world-nodes": "custom.hello-world.message",
    "hikrobot.mvs.nodes": "custom.hikrobot.mvs-enumerate",
    "http.nodes": "custom.http.request",
    "locateanything.nodes": "custom.locateanything.text-to-prompts",
    "metrology3d.nodes": "custom.metrology3d.read-cloud",
    "opencv.nodes": "custom.opencv.binary-threshold",
    "plc.nodes": "custom.plc.modbus.read-value",
    "sam3.segment-nodes": "custom.sam3.load-checkpoint",
    "yoloe.open-vocab-nodes": "custom.yoloe.prompt-free-detect",
}


def check_execution(
    pack_id: str,
    loader: LocalNodePackLoader,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """从已启用的 loader 运行 pack_id，root 保存夹具，monkeypatch 隔离外设替身。"""
    key = _NODES[pack_id]
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
        node_pack_loader=loader,
        required_node_type_ids={key},
    )
    manifest = next(
        m for m in loader.get_node_pack_manifests() if m.node_pack_id == pack_id
    )
    prefix = loader.get_node_pack_runtime_module_prefix(pack_id, manifest.version)
    # 内层注册保留延迟导入所需的模块，外层在执行结束后恢复原命名空间。
    with monkeypatch.context() as patch:
        patch.setattr(loader, "isolated_registration", True, raising=False)
        with runtime._registration_modules({prefix.partition(".")[0]}):
            with patch.context() as registration:
                registration.setattr(loader, "isolated_registration", False)
                runtime.refresh()
            registry = runtime.get_runtime_registry()
            node = registry.get_node_definition(key)
            handler = registry.resolve_handler(node_definition=node)
            root.mkdir(parents=True, exist_ok=True)
            request = WorkflowNodeExecutionRequest(
                "probe",
                node,
                execution_metadata={
                    "workflow_run_id": "probe",
                    "project_id": "test",
                    "execution_image_registry": ExecutionImageRegistry(),
                },
            )
            scope = get_or_create_workflow_resource_scope(request.execution_metadata)
            try:
                _execute(pack_id, prefix, handler, request, root, patch)
            finally:
                assert not scope.close()
    return key


def _execute(pack_id, prefix, handler, request, root, patch):
    """使用安装模块前缀 prefix 和临时目录 root 配置请求，断言处理器输出。"""
    params = request.parameters
    inputs = request.input_values
    if pack_id == "amvar.system-nodes":
        from backend.service.application.workflows.service_runtime.context import (
            WorkflowServiceNodeRuntimeContext,
        )

        task = SimpleNamespace(
            project_id="test", state="succeeded", current_attempt_no=1,
            result={"model_build_id": "build"}, task_spec={},
        )
        service = SimpleNamespace(get_task=lambda *a, **kw: SimpleNamespace(task=task))
        patch.setattr(
            WorkflowServiceNodeRuntimeContext, "build_task_service", lambda self: service
        )
        inputs["request"] = {"value": {"task_id": "train", "attempt": 1}}
        ctx = WorkflowServiceNodeRuntimeContext(None, None)
        assert handler(replace(request, runtime_context=ctx))["value"]["value"] == task.result
    elif pack_id == "amvar.ui-nodes":
        inputs["value"] = {"value": 42}
        params["title"] = "读数"
        assert handler(request)["body"] == {
            "type": "value-preview", "value": 42, "title": "读数",
        }
    elif pack_id == "hello.world-nodes":
        inputs["name"] = {"value": "amvar"}
        assert handler(request)["greeting"]["value"] == "Hello, amvar!"
    elif pack_id == "locateanything.nodes":
        inputs["text"] = {
            "text": "pin</c>nut",
            "media_type": "text/plain",
            "charset": "utf-8",
        }
        assert [p["text"] for p in handler(request)["prompts"]["items"]] == [
            "pin",
            "nut",
        ]
    elif pack_id == "camera.nodes":
        capture = import_module(prefix + ".providers.usb_uvc.backend.runtime.capture")
        scanned = []
        patch.setattr(
            capture, "create_video_capture", lambda **kw: scanned.append(kw["source"])
        )
        params.update(start_index=1, device_count=2)
        result = handler(request)["result"]["value"]
        assert scanned == result["scanned_indices"] == [1, 2]
        assert result["found_count"] == 0
    elif pack_id == "hikrobot.mvs.nodes":
        entry = import_module(prefix + ".backend.entry")
        device = SimpleNamespace(identity={"serial_number": "TEST"})
        sdk = SimpleNamespace(runtime=nullcontext, devices=lambda transport: [device])
        patch.setattr(entry, "load_binding", lambda driver: None)
        patch.setattr(entry, "MvsSdk", lambda binding: sdk)
        output = handler(request)
        assert output["summary"]["value"]["count"] == 1
        assert output["devices"]["value"] == [device.identity]
    elif pack_id == "http.nodes":
        execution = import_module(
            prefix + ".categories.request.backend.runtime.execution"
        )
        url = "http://127.0.0.1/probe"
        params.update(url=url, method="POST")
        inputs["summary"] = {"value": {"count": 2}}
        patch.setattr(
            execution,
            "execute_bounded_http_request",
            lambda **kw: httpx.Response(
                201, json={"ok": True}, request=httpx.Request(kw["method"], kw["url"])
            ),
        )
        output = handler(request)
        assert output["prepared_request"]["value"]["url"] == url
        assert output["response"]["value"]["status_code"] == 201
    elif pack_id == "plc.nodes":
        module = import_module(
            prefix + ".protocols.modbus_tcp.backend.runtime.read_write"
        )
        response = SimpleNamespace(
            registers=[37],
            dev_id=1,
            transaction_id=1,
            function_code=3,
            exception_code=0,
            retries=0,
        )
        client = SimpleNamespace(read_holding_registers=lambda address, **kw: response)
        patch.setattr(
            module, "_open_modbus_client", lambda *a, **kw: nullcontext(client)
        )
        params.update(host="127.0.0.1", register_address="40001", data_type="uint16")
        result = handler(request)["result"]["value"]
        assert result["observed_value"] == 37 and result["zero_based_address"] == 0
    elif pack_id == "database.nodes":
        _database(handler, request, root)
    elif pack_id == "metrology3d.nodes":
        from backend.service.application.workflows.point_cloud.execution_policy import (
            CloudPreviewPolicy,
            PointCloudExecutionPolicy,
        )
        from backend.service.application.workflows.service_runtime.context import (
            WorkflowServiceNodeRuntimeContext,
        )
        from tests.node_pack_ply import ply, publish
        from tests.point_cloud_support import create_resource_service, options, policy

        storage = create_resource_service(root).storage
        request = replace(
            request,
            runtime_context=WorkflowServiceNodeRuntimeContext(
                session_factory=None,
                dataset_storage=storage,
                point_cloud_policy=PointCloudExecutionPolicy(
                    io=policy(),
                    max_asset_bytes=8192,
                    max_archive_bytes=16384,
                    max_export_bytes=8192,
                    preview=CloudPreviewPolicy(
                        max_points=32,
                        max_data_bytes=8192,
                        max_body_bytes=16384,
                        max_working_bytes=65536,
                    ),
                ),
            ),
        )
        params.update(
            source={"kind": "file"}, file_options=options().model_dump(mode="json")
        )
        inputs["file"] = publish(storage, ply())
        assert handler(request)["cloud"]["point_count"] == 2
    elif pack_id == "sam3.segment-nodes":
        ref = WorkflowModelSessionReference(
            "probe",
            "probe",
            request.node_definition.node_type_id,
            1,
            "sam3",
            "test-model",
            None,
            "cpu",
            "fp32",
            ("semantic",),
        )
        manager = SimpleNamespace(build_reference_payload=lambda **kw: ref.to_payload())
        request = replace(
            request,
            runtime_context=SimpleNamespace(
                require_workflow_model_session_manager=lambda: manager
            ),
        )
        request.execution_metadata[WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY] = (
            "probe"
        )
        assert handler(request)["model"] == ref.to_payload()
    else:
        _vision(pack_id, prefix, handler, request, root, patch)


def _database(handler, request, root):
    """在 root 内创建 SQLite 表，用节点写入后独立读回。"""
    url = "sqlite:///" + (root / "probe.db").resolve().as_posix()
    engine = sa.create_engine(url)
    table = sa.Table(
        "results",
        sa.MetaData(),
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("score", sa.Integer),
    )
    try:
        table.create(engine, checkfirst=True)
        request.parameters.update(
            database_url=url,
            table_name=str(table.name),
            key_columns=["id"],
            column_mappings=[
                {"column_name": k, "source_kind": "summary", "source_path": k}
                for k in ("id", "score")
            ],
        )
        request.input_values["summary"] = {"value": {"id": 1, "score": 42}}
        assert handler(request)["result"]["value"]["affected_row_count"] == 1
        with engine.connect() as conn:
            assert conn.execute(sa.select(table.c.score)).scalar_one() == 42
    finally:
        engine.dispose()


def _vision(pack_id, prefix, handler, request, root, patch):
    """使用本地 PNG 经 SDK 输入，模型替身只提供预测。"""
    image = np.zeros((128, 128, 3), np.uint8)
    image[:, 56:73] = 255
    path = root / "probe.png"
    path.write_bytes(cv2.imencode(".png", image)[1].tobytes())
    request.input_values["image"] = {
        "transport_kind": "local-path",
        "local_path": str(path.resolve()),
        "media_type": "image/png",
        "width": 128,
        "height": 128,
    }
    if pack_id == "opencv.nodes":
        result = handler(request)["image"]
        matrix = request.execution_metadata["execution_image_registry"].read_matrix(
            result["image_handle"]
        )
        np.testing.assert_array_equal(matrix, image[:, :, 0])
    elif pack_id == "barcode.nodes":
        assert handler(request)["results"]["count"] == 0
    elif pack_id == "connector.nodes":
        request.parameters.update(
            pose_mode="fixed",
            layout={
                "reference_id": "probe",
                "pins": [
                    {
                        "pin_id": "P1",
                        "row_id": "R1",
                        "pin_type": "normal",
                        "center": [64, 64],
                    }
                ],
                "types": [
                    {
                        "type_id": "normal",
                        "gradient_threshold": 0.03,
                        "min_width": 12.0,
                        "max_width": 35.0,
                    }
                ],
            },
        )
        assert handler(request)["pins"]["pins"][0]["pin_id"] == "P1"
    else:
        module = import_module(prefix + ".backend.nodes.prompt_free_detect")
        request.parameters.update(model_series="11", model_scale="s")
        prediction = SimpleNamespace(detections=[], regions=[], summary={"count": 0})
        session = SimpleNamespace(predict=lambda **kw: prediction)
        patch.setattr(
            module,
            "get_or_create_yoloe_prompt_free_runtime_session",
            lambda **kw: session,
        )
        output = handler(request)
        assert output["summary"]["value"]["source_image"]["width"] == 128
        assert output["detections"] == {"count": 0, "items": []}
