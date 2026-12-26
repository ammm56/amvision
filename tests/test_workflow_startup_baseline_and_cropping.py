"""工作流多执行组启动 9 阶段基线、按组节点包裁剪、状态采样/防篡改、三参数解耦与 6 类真实应用基准测试。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import statistics
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from time import monotonic, perf_counter, sleep
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
import onnx
import psutil
import pytest
from fastapi.testclient import TestClient
from onnx import TensorProto, helper, numpy_helper
from starlette.requests import Request

from backend.contracts.deployments.model_package import ImportOptions, PortableBuild
from backend.contracts.workflows.devices import ProjectDevice
from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    FlowApplicationBinding,
    FlowTemplateReference,
    WorkflowGraphEdge,
    WorkflowGraphInput,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
)
from backend.service.api.app import create_app
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.deployments.transfer_service import (
    ModelDeploymentTransferService,
)
from backend.service.application.local_buffers import LocalBufferBrokerSettings
from backend.service.application.local_memory import LocalMemorySettings
from backend.service.application.workflows.worker.manager import (
    WorkflowRuntimeWorkerManager,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    build_default_runtime_configuration,
    serialize_deployment_runtime_configuration,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.model_package_archive import (
    write_package,
)
from backend.service.settings import (
    BackendServiceCustomNodesConfig,
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceInferenceDaemonConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
    BackendServiceWorkflowRuntimeConfig,
)
from tests.api_test_support import (
    build_test_headers,
    build_valid_test_png_bytes,
    create_test_runtime,
)
from tests.test_model_deployment_package_archive import sample_package
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_runtime_invoke_api import (
    _build_file_metadata_application,
    _create_and_start_runtime,
    _create_runtime_api_client,
)
from tests.workflow_device_simulation import simulated_plc


def _proc_private_mib(proc: psutil.Process) -> float:
    """采集进程私有工作集内存（Windows 优先读取 private，跨平台回退 rss）。"""

    mi = proc.memory_info()
    return round(getattr(mi, "private", mi.rss) / (1024**2), 2)


def _proc_rss_mib(proc: psutil.Process) -> float:
    """采集进程常驻内存 RSS（MiB）。"""

    return round(proc.memory_info().rss / (1024**2), 2)


def _build_multi_group_app(
    *,
    group_count: int,
    with_custom_hello_in_default: bool = True,
    greeting: str = "Hi",
):
    """构造 1/2/4 执行组测试应用，仅 default 组可选引用 hello.world-nodes。"""

    template, application = _build_file_metadata_application(multiple=True)
    app_id = f"app-startup-{group_count}g-{int(with_custom_hello_in_default)}"
    template_id = f"tpl-startup-{group_count}g-{int(with_custom_hello_in_default)}"

    nodes: list[WorkflowGraphNode] = []
    edges: list[WorkflowGraphEdge] = []
    outputs: list[WorkflowGraphOutput] = []
    extra_groups: list[dict[str, object]] = []

    if with_custom_hello_in_default:
        nodes.append(
            WorkflowGraphNode(
                node_id="call_default",
                node_type_id="core.event.invoke",
                parameters={
                    "display_name": "默认调用",
                    "allow_when_degraded": True,
                    "target_node_id": "hello_default",
                },
            )
        )
        nodes.append(
            WorkflowGraphNode(
                node_id="hello_default",
                node_type_id="custom.hello-world.message",
                parameters={"greeting": greeting, "default_name": "LineA"},
            )
        )
        outputs.append(
            WorkflowGraphOutput(
                output_id="out_default",
                display_name="out_default",
                payload_type_id="value.v1",
                source_node_id="hello_default",
                source_port="greeting",
            )
        )
    else:
        nodes.append(
            WorkflowGraphNode(
                node_id="call_default",
                node_type_id="core.event.invoke",
                parameters={"display_name": "默认调用", "allow_when_degraded": True},
            )
        )
        outputs.append(
            WorkflowGraphOutput(
                output_id="out_default",
                display_name="out_default",
                payload_type_id="value.v1",
                source_node_id="call_default",
                source_port="value",
            )
        )

    for idx in range(2, group_count + 1):
        gid = f"group_{idx}"
        entry_id = f"entry_g{idx}"
        extra_groups.append(
            {"group_id": gid, "name": f"执行组 {idx}", "required": idx == 2}
        )
        nodes.append(
            WorkflowGraphNode(
                node_id=entry_id,
                node_type_id="core.event.sdk",
                parameters={
                    "display_name": f"组 {idx} 事件",
                    "group_id": gid,
                    "allow_when_degraded": idx > 2,
                },
            )
        )
        outputs.append(
            WorkflowGraphOutput(
                output_id=f"out_g{idx}",
                display_name=f"out_g{idx}",
                payload_type_id="value.v1",
                source_node_id=entry_id,
                source_port="value",
            )
        )

    metadata = {**template.metadata}
    if extra_groups:
        metadata["execution_groups"] = extra_groups

    built_template = template.model_copy(
        update={
            "template_id": template_id,
            "nodes": tuple(nodes),
            "edges": tuple(edges),
            "template_inputs": (),
            "template_outputs": tuple(outputs),
            "metadata": metadata,
        }
    )
    built_app = application.model_copy(
        update={
            "application_id": app_id,
            "template_ref": application.template_ref.model_copy(
                update={"template_id": template_id}
            ),
            "bindings": tuple(
                FlowApplicationBinding(
                    binding_id=item.output_id,
                    direction="output",
                    template_port_id=item.output_id,
                    binding_kind="http-response",
                )
                for item in outputs
            ),
        }
    )
    return built_template, built_app


def _collect_worker_metrics(manager, runtime_id: str) -> dict[str, dict[str, object]]:
    """采集指定实例下所有活跃 Worker 进程的计时、私有内存、RSS、线程与句柄。"""

    if runtime_id in manager._groups:
        members = manager._groups[runtime_id].members
    else:
        members = {"default": manager._handles[runtime_id]}

    metrics: dict[str, dict[str, object]] = {}
    for group_id, handle in sorted(members.items()):
        proc = psutil.Process(handle.process.pid)
        timings = dict(
            getattr(handle, "startup_timings_ms", None)
            or (
                handle.latest_runtime_state.health_summary.get("startup_timings_ms", {})
                if handle.latest_runtime_state is not None
                else {}
            )
        )
        num_handles = getattr(proc, "num_handles", None)
        metrics[group_id] = {
            "pid": handle.process.pid,
            "private_mib": _proc_private_mib(proc),
            "rss_mib": _proc_rss_mib(proc),
            "threads": proc.num_threads(),
            "handles": int(num_handles()) if callable(num_handles) else 0,
            "startup_timings_ms": timings,
        }
    return metrics


def _build_tiny_classification_onnx(output_path: Path) -> Path:
    """构造最小确定性 2 分类 ONNX 模型（[1, 3, 64, 64] -> [1, 2] 概率），用于真实 ONNXRuntime 部署基准。"""

    x_info = helper.make_tensor_value_info("images", TensorProto.FLOAT, [1, 3, 64, 64])
    y_info = helper.make_tensor_value_info("output0", TensorProto.FLOAT, [1, 2])
    weight = numpy_helper.from_array(
        np.array([[1.2, -0.4], [0.5, 0.1], [-0.3, 0.8]], dtype=np.float32),
        name="fc_w",
    )
    bias = numpy_helper.from_array(
        np.array([0.8, -0.2], dtype=np.float32),
        name="fc_b",
    )
    gap = helper.make_node("GlobalAveragePool", ["images"], ["pooled"])
    flatten = helper.make_node("Flatten", ["pooled"], ["flat"], axis=1)
    gemm = helper.make_node("Gemm", ["flat", "fc_w", "fc_b"], ["logits"])
    softmax = helper.make_node("Softmax", ["logits"], ["output0"], axis=1)
    graph = helper.make_graph(
        [gap, flatten, gemm, softmax],
        "tiny_cls_benchmark",
        [x_info],
        [y_info],
        initializer=[weight, bias],
    )
    model = helper.make_model(
        graph,
        opset_imports=[helper.make_opsetid("", 13)],
        ir_version=8,
    )
    onnx.checker.check_model(model)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(model, str(output_path))
    return output_path


def _install_all_15_packs_with_sim_camera(root: Path) -> Path:
    """在临时目录拷贝全部 15 个仓库自定义节点包，并为 hikrobot_mvs_nodes 接入离线多路模拟相机。"""

    from amvar_node_sdk.packaging import _record

    dest_root = root / "custom_nodes"
    src_root = Path("custom_nodes").resolve()
    for child in sorted(src_root.iterdir()):
        if not child.is_dir() or child.name.startswith("_"):
            continue
        shutil.copytree(
            child,
            dest_root / child.name,
            ignore=shutil.ignore_patterns("__pycache__", "frontend", "node_modules"),
        )

    cam_pack = dest_root / "hikrobot_mvs_nodes"
    manifest_path = cam_pack / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["enabledByDefault"] = True

    fixture = Path(__file__).resolve().parent.joinpath("hikrobot_mvs_camera.py").read_text(
        encoding="utf-8"
    )
    fixture = fixture.replace(
        "from custom_nodes.hikrobot_mvs_nodes.backend.features", "from .features"
    ).replace("from custom_nodes.hikrobot_mvs_nodes.spec", "from ..spec")
    fixture += (
        "\n\nclass MultiSerialCamera(FakeCamera):\n"
        "    def MV_CC_EnumDevices(self, mask, devices):\n"
        "        devices.pDeviceInfo = []\n"
        "        if 1 & mask:\n"
        "            for idx in range(4):\n"
        "                serial = f'bench-cam-{idx}'.encode() + b'\\0'\n"
        "                item = Obj(chSerialNumber=serial, chModelName=b'MV-SIM-BENCH')\n"
        "                devices.pDeviceInfo.append(\n"
        "                    Obj(contents=Obj(nTLayerType=1, SpecialInfo=Obj(stGigEInfo=item)))\n"
        "                )\n"
        "        devices.nDeviceNum = len(devices.pDeviceInfo)\n"
        "        return self.event('enum')\n\n"
        "    def MV_CC_IsDeviceConnected(self):\n"
        "        return True\n\n"
        "    def MV_CC_GetImageBuffer(self, frame, timeout):\n"
        "        code = super().MV_CC_GetImageBuffer(frame, timeout)\n"
        "        if code == 0:\n"
        "            pid_part = os.getpid() % 47\n"
        "            marker = ((pid_part * 5 + len(self.shots)) % 250) + 1\n"
        "            ctypes.memset(frame.pBufAddr, marker, len(self.buffer))\n"
        "            frame.stFrameInfo.nFrameNum = (os.getpid() % 1000) * 1000 + len(self.shots)\n"
        "        return code\n"
    )
    (cam_pack / "backend/camera_fixture.py").write_text(fixture, encoding="utf-8")

    entry_path = cam_pack / "backend/entry.py"
    entry_src = entry_path.read_text(encoding="utf-8")
    target = "handler = Handlers(lambda: MvsSdk(load_binding(load_driver)))"
    assert entry_src.count(target) == 1
    entry_path.write_text(
        entry_src.replace(
            target,
            "from .camera_fixture import MultiSerialCamera\n"
            "    handler = Handlers(lambda: MvsSdk(MultiSerialCamera().binding))",
        ),
        encoding="utf-8",
    )
    manifest["files"] = [
        _record(item.relative_to(cam_pack).as_posix(), item.read_bytes())
        for item in sorted([*cam_pack.rglob("*.py"), cam_pack / "workflow/catalog.json"])
    ]
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    # 通过公开 Node SDK 构建 example.vue-meter 联合包，并将其后端目录装配到 custom_nodes/example_vue_meter
    from amvar_node_sdk.examples.vue_node.__main__ import scaffold
    from amvar_node_sdk.examples.vue_node.package_ui import build as build_vue_node

    author_dir = root / "vue_meter_author"
    scaffold(author_dir)
    (author_dir / "index.mjs").write_bytes(b"export const apiMajor=1;")
    (author_dir / "style.css").write_bytes(b"output{color:inherit}")
    bundle_zip = build_vue_node(author_dir, author_dir)

    vue_pack_dir = dest_root / "example_vue_meter"
    vue_pack_dir.mkdir(parents=True, exist_ok=True)
    with ZipFile(bundle_zip) as archive:
        vue_manifest = json.loads(archive.read("backend/manifest.json"))
        catalog_bytes = archive.read("backend/catalog.json")
        runtime_bytes = archive.read("backend/runtime.py")
    (vue_pack_dir / "catalog.json").write_bytes(catalog_bytes)
    (vue_pack_dir / "runtime.py").write_bytes(runtime_bytes)
    vue_manifest["enabledByDefault"] = True
    vue_manifest["files"] = [
        _record("catalog.json", catalog_bytes),
        _record("runtime.py", runtime_bytes),
    ]
    (vue_pack_dir / "manifest.json").write_text(
        json.dumps(vue_manifest, ensure_ascii=False), encoding="utf-8"
    )
    return dest_root


def _build_19node_4g_9panel_vue_combo_app() -> tuple[WorkflowGraphTemplate, FlowApplication]:
    """构造与历史 31~35s 基线同构的 19 节点、4 执行组、9 显示面板组合应用（含第三方 Vue 控件与回环 PLC）。"""

    nodes = (
        # 执行组 1：default（5 节点，4 显示面板：vue-meter + metric + trend + indicator）
        WorkflowGraphNode(
            node_id="evt_meter_a",
            node_type_id="core.event.sdk",
            parameters={"display_name": "校正组 A 输入", "allow_when_degraded": False},
        ),
        WorkflowGraphNode(
            node_id="vue_meter_a",
            node_type_id="custom.example.vue-meter",
            parameters={"offset": 2, "title": "校正读数 A"},
        ),
        WorkflowGraphNode(
            node_id="ui_metric_a",
            node_type_id="custom.amvar.ui.metric",
            parameters={"title": "实测指标 A"},
        ),
        WorkflowGraphNode(
            node_id="ui_trend_a",
            node_type_id="custom.amvar.ui.trend",
            parameters={"title": "趋势曲线 A"},
        ),
        WorkflowGraphNode(
            node_id="ui_ind_a",
            node_type_id="custom.amvar.ui.number",
            parameters={"title": "数值面板 A"},
        ),
        # 执行组 2：meter_b（4 节点，3 显示面板：vue-meter + metric + trend，独立可降级）
        WorkflowGraphNode(
            node_id="evt_meter_b",
            node_type_id="core.event.sdk",
            parameters={
                "display_name": "独立校正组 B",
                "group_id": "meter_b",
                "allow_when_degraded": True,
            },
        ),
        WorkflowGraphNode(
            node_id="vue_meter_b",
            node_type_id="custom.example.vue-meter",
            parameters={"offset": -1, "title": "校正读数 B"},
        ),
        WorkflowGraphNode(
            node_id="ui_metric_b",
            node_type_id="custom.amvar.ui.metric",
            parameters={"title": "实测指标 B"},
        ),
        WorkflowGraphNode(
            node_id="ui_trend_b",
            node_type_id="custom.amvar.ui.trend",
            parameters={"title": "趋势曲线 B"},
        ),
        # 执行组 3：plc_poll（4 节点，1 显示面板：value-display，必需周期读取回环 PLC）
        WorkflowGraphNode(
            node_id="plc_conn",
            node_type_id="custom.device.modbus-tcp",
            parameters={"device_id": "combo-plc", "driver": "modbus-tcp"},
        ),
        WorkflowGraphNode(
            node_id="plc_tick",
            node_type_id="core.event.interval",
            parameters={
                "display_name": "PLC 周期采样",
                "group_id": "plc_poll",
                "mode": "fixed-rate",
                "interval_ms": 1000,
                "target_node_id": "plc_read",
            },
        ),
        WorkflowGraphNode(
            node_id="plc_read",
            node_type_id="custom.plc.modbus.read-point",
            parameters={"channel": "sensor_ch"},
        ),
        WorkflowGraphNode(
            node_id="ui_plc_val",
            node_type_id="custom.amvar.ui.metric",
            parameters={"title": "PLC 采样值"},
        ),
        # 执行组 4：vision_ui（6 节点，1 显示面板：image-preview，图像解码与统计展示）
        WorkflowGraphNode(
            node_id="vision_invoke",
            node_type_id="core.event.invoke",
            parameters={
                "display_name": "图像预览调用",
                "group_id": "vision_ui",
                "allow_when_degraded": True,
                "target_node_id": "vision_inc",
            },
        ),
        WorkflowGraphNode(
            node_id="vision_inc",
            node_type_id="core.logic.project.increment",
            parameters={"name": "combo_vision_counter"},
        ),
        WorkflowGraphNode(
            node_id="vision_decode",
            node_type_id="core.io.image-base64-decode",
            parameters={},
        ),
        WorkflowGraphNode(
            node_id="ui_img_preview",
            node_type_id="custom.amvar.ui.image-preview",
            parameters={"title": "工位图像预览"},
        ),
        WorkflowGraphNode(
            node_id="vision_extract",
            node_type_id="core.logic.field-extract",
            parameters={"path": "title"},
        ),
        WorkflowGraphNode(
            node_id="vision_summary",
            node_type_id="core.logic.object-create",
            parameters={"keys": ["title", "count"], "fields": {"panel": "vision_ui"}},
        ),
    )
    assert len(nodes) == 19

    edges = (
        WorkflowGraphEdge(
            edge_id="e_a1",
            source_node_id="evt_meter_a",
            source_port="value",
            target_node_id="vue_meter_a",
            target_port="reading",
        ),
        WorkflowGraphEdge(
            edge_id="e_a2",
            source_node_id="vue_meter_a",
            source_port="value",
            target_node_id="ui_metric_a",
            target_port="value",
        ),
        WorkflowGraphEdge(
            edge_id="e_a3",
            source_node_id="ui_metric_a",
            source_port="value",
            target_node_id="ui_trend_a",
            target_port="value",
        ),
        WorkflowGraphEdge(
            edge_id="e_a4",
            source_node_id="ui_trend_a",
            source_port="value",
            target_node_id="ui_ind_a",
            target_port="value",
        ),
        WorkflowGraphEdge(
            edge_id="e_b1",
            source_node_id="evt_meter_b",
            source_port="value",
            target_node_id="vue_meter_b",
            target_port="reading",
        ),
        WorkflowGraphEdge(
            edge_id="e_b2",
            source_node_id="vue_meter_b",
            source_port="value",
            target_node_id="ui_metric_b",
            target_port="value",
        ),
        WorkflowGraphEdge(
            edge_id="e_b3",
            source_node_id="ui_metric_b",
            source_port="value",
            target_node_id="ui_trend_b",
            target_port="value",
        ),
        WorkflowGraphEdge(
            edge_id="e_p1",
            source_node_id="plc_conn",
            source_port="device",
            target_node_id="plc_read",
            target_port="device",
        ),
        WorkflowGraphEdge(
            edge_id="e_p2",
            source_node_id="plc_read",
            source_port="result",
            target_node_id="ui_plc_val",
            target_port="value",
        ),
        WorkflowGraphEdge(
            edge_id="e_v1",
            source_node_id="vision_decode",
            source_port="image",
            target_node_id="ui_img_preview",
            target_port="image",
        ),
        WorkflowGraphEdge(
            edge_id="e_v2",
            source_node_id="ui_img_preview",
            source_port="body",
            target_node_id="vision_extract",
            target_port="body",
        ),
        WorkflowGraphEdge(
            edge_id="e_v3",
            source_node_id="vision_extract",
            source_port="value",
            target_node_id="vision_summary",
            target_port="values",
        ),
        WorkflowGraphEdge(
            edge_id="e_v4",
            source_node_id="vision_inc",
            source_port="value",
            target_node_id="vision_summary",
            target_port="values",
        ),
    )

    tpl = WorkflowGraphTemplate(
        template_id="tpl-bench-19node-4g-9panel",
        template_version="1.0.0",
        display_name="19节点4组9面板第三方Vue组合应用",
        nodes=nodes,
        edges=edges,
        template_inputs=(
            WorkflowGraphInput(
                input_id="request_image_base64",
                display_name="输入图像",
                payload_type_id="image-base64.v1",
                target_node_id="vision_decode",
                target_port="payload",
            ),
        ),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="out_meter_a",
                display_name="校正值 A",
                payload_type_id="value.v1",
                source_node_id="ui_ind_a",
                source_port="value",
            ),
            WorkflowGraphOutput(
                output_id="out_meter_b",
                display_name="校正值 B",
                payload_type_id="value.v1",
                source_node_id="ui_trend_b",
                source_port="value",
            ),
            WorkflowGraphOutput(
                output_id="out_vision",
                display_name="图像摘要",
                payload_type_id="value.v1",
                source_node_id="vision_summary",
                source_port="value",
            ),
        ),
        metadata={
            "execution_groups": [
                {"group_id": "meter_b", "name": "独立校正组 B", "required": False},
                {"group_id": "plc_poll", "name": "PLC 必需采集组", "required": True},
                {"group_id": "vision_ui", "name": "图像与界面展示组", "required": False},
            ]
        },
    )
    app = FlowApplication(
        application_id="app-bench-19node-4g-9panel",
        display_name="19节点4组9面板第三方Vue组合应用",
        template_ref=FlowTemplateReference(
            template_id=tpl.template_id,
            template_version="1.0.0",
            source_uri=f"templates/{tpl.template_id}/1.0.0.json",
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="request_image_base64",
                direction="input",
                template_port_id="request_image_base64",
                binding_kind="api-request",
            ),
            FlowApplicationBinding(
                binding_id="out_meter_a",
                direction="output",
                template_port_id="out_meter_a",
                binding_kind="http-response",
            ),
            FlowApplicationBinding(
                binding_id="out_meter_b",
                direction="output",
                template_port_id="out_meter_b",
                binding_kind="http-response",
            ),
            FlowApplicationBinding(
                binding_id="out_vision",
                direction="output",
                template_port_id="out_vision",
                binding_kind="http-response",
            ),
        ),
        metadata={"project_id": "project-1"},
    )
    return tpl, app


def _build_model_deployment_app(deployment_id: str) -> tuple[WorkflowGraphTemplate, FlowApplication]:
    """构造绑定真实 ONNXRuntime 分类模型部署的工作流应用。"""

    tpl = WorkflowGraphTemplate(
        template_id="tpl-bench-model-deployment",
        template_version="1.0.0",
        display_name="真实模型部署推理基准应用",
        nodes=(
            WorkflowGraphNode(
                node_id="decode_img",
                node_type_id="core.io.image-base64-decode",
                parameters={},
            ),
            WorkflowGraphNode(
                node_id="cls_infer",
                node_type_id="core.model.classification",
                parameters={
                    "deployment_instance_id": deployment_id,
                    "top_k": 2,
                    "auto_start_process": False,
                },
            ),
        ),
        edges=(
            WorkflowGraphEdge(
                edge_id="e_img_cls",
                source_node_id="decode_img",
                source_port="image",
                target_node_id="cls_infer",
                target_port="image",
            ),
        ),
        template_inputs=(
            WorkflowGraphInput(
                input_id="request_image_base64",
                display_name="待分类图像",
                payload_type_id="image-base64.v1",
                target_node_id="decode_img",
                target_port="payload",
            ),
        ),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="categories",
                display_name="分类结果",
                payload_type_id="categories.v1",
                source_node_id="cls_infer",
                source_port="categories",
            ),
        ),
    )
    app = FlowApplication(
        application_id="app-bench-model-deployment",
        display_name="真实模型部署推理基准应用",
        template_ref=FlowTemplateReference(
            template_id=tpl.template_id,
            template_version="1.0.0",
            source_uri=f"templates/{tpl.template_id}/1.0.0.json",
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="request_image_base64",
                direction="input",
                template_port_id="request_image_base64",
                binding_kind="api-request",
            ),
            FlowApplicationBinding(
                binding_id="categories",
                direction="output",
                template_port_id="categories",
                binding_kind="http-response",
            ),
        ),
        metadata={"project_id": "project-1"},
    )
    return tpl, app


def _build_plc_camera_mixed_app() -> tuple[WorkflowGraphTemplate, FlowApplication]:
    """构造同时绑定回环 Modbus TCP PLC 与离线模拟海康 MVS 相机的 2 执行组应用。"""

    tpl = WorkflowGraphTemplate(
        template_id="tpl-bench-plc-camera-mixed",
        template_version="1.0.0",
        display_name="PLC与相机混合基准应用",
        nodes=(
            WorkflowGraphNode(
                node_id="plc_conn",
                node_type_id="custom.device.modbus-tcp",
                parameters={"device_id": "combo-plc", "driver": "modbus-tcp"},
            ),
            WorkflowGraphNode(
                node_id="plc_read",
                node_type_id="custom.plc.modbus.read-point",
                parameters={"channel": "sensor_ch"},
            ),
            WorkflowGraphNode(
                node_id="plc_evt",
                node_type_id="core.event.sdk",
                parameters={
                    "display_name": "读取 PLC 点位",
                    "target_node_id": "plc_read",
                    "allow_when_degraded": True,
                },
            ),
            WorkflowGraphNode(
                node_id="cam_conn",
                node_type_id="custom.device.hikrobot-mvs",
                parameters={"device_id": "bench-cam-0", "driver": "hikrobot-mvs"},
            ),
            WorkflowGraphNode(
                node_id="cam_acq",
                node_type_id="custom.hikrobot.mvs-acquire",
                parameters={"channel": "shot"},
            ),
            WorkflowGraphNode(
                node_id="cam_evt",
                node_type_id="core.event.sdk",
                parameters={
                    "display_name": "触发相机采图",
                    "group_id": "cam_group",
                    "target_node_id": "cam_acq",
                    "allow_when_degraded": True,
                },
            ),
        ),
        edges=(
            WorkflowGraphEdge(
                edge_id="e_plc",
                source_node_id="plc_conn",
                source_port="device",
                target_node_id="plc_read",
                target_port="device",
            ),
            WorkflowGraphEdge(
                edge_id="e_cam",
                source_node_id="cam_conn",
                source_port="device",
                target_node_id="cam_acq",
                target_port="device",
            ),
        ),
        template_inputs=(),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="plc_val",
                display_name="PLC 读数",
                payload_type_id="value.v1",
                source_node_id="plc_read",
                source_port="result",
            ),
            WorkflowGraphOutput(
                output_id="cam_meta",
                display_name="相机采集信息",
                payload_type_id="value.v1",
                source_node_id="cam_acq",
                source_port="result",
            ),
            WorkflowGraphOutput(
                output_id="cam_image",
                display_name="相机图像",
                payload_type_id="image-ref.v1",
                source_node_id="cam_acq",
                source_port="image",
            ),
        ),
        metadata={
            "execution_groups": [
                {"group_id": "cam_group", "name": "相机采集组", "required": False}
            ]
        },
    )
    app = FlowApplication(
        application_id="app-bench-plc-camera-mixed",
        display_name="PLC与相机混合基准应用",
        template_ref=FlowTemplateReference(
            template_id=tpl.template_id,
            template_version="1.0.0",
            source_uri=f"templates/{tpl.template_id}/1.0.0.json",
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="plc_val",
                direction="output",
                template_port_id="plc_val",
                binding_kind="http-response",
            ),
            FlowApplicationBinding(
                binding_id="cam_meta",
                direction="output",
                template_port_id="cam_meta",
                binding_kind="http-response",
            ),
            FlowApplicationBinding(
                binding_id="cam_image",
                direction="output",
                template_port_id="cam_image",
                binding_kind="http-response",
            ),
        ),
        metadata={"project_id": "project-1"},
    )
    return tpl, app


def _publish_and_create_runtime(
    client: TestClient,
    headers: dict[str, str],
    application_id: str,
    display_name: str,
) -> tuple[str, str]:
    """正式发布当前应用草稿并创建停机态 Runtime，返回 (version_id, runtime_id)。"""

    version_id = _publish_current_draft(
        client=client,
        headers=headers,
        application_id=application_id,
        release_notes=f"bench-{display_name}",
    )
    created = client.post(
        "/api/v1/workflows/app-runtimes",
        json={
            "project_id": "project-1",
            "workflow_app_version_id": version_id,
            "display_name": display_name,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    return version_id, created.json()["workflow_runtime_id"]


class _LifecycleBusy(Exception):
    """仅允许在执行组恢复与生命周期锁释放的交接窗口重试。"""


def _check_probe_response(response):
    """成功响应的业务断言由调用者执行，任何异常数据立即失败。"""
    if response.status_code == 409:
        error = response.json().get("error", {})
        if (error.get("code") == "workflow_runtime_busy"
                and error.get("details", {}).get("busy_phase") == "runtime_lifecycle"):
            raise _LifecycleBusy(response.text)
    assert response.status_code == 200, response.text


def _measure_single_group_recovery(
    client: TestClient,
    headers: dict[str, str],
    manager,
    runtime_id: str,
    group_id: str,
    *,
    invoke_after_ready=None,
) -> tuple[float, dict[str, object]]:
    """杀死指定执行组 Worker，测量同一条单次时间线从崩溃到自动恢复、/status 200 及首次有效数据的全分段耗时。"""

    if runtime_id in manager._groups:
        old_handle = manager._groups[runtime_id].members[group_id]
    else:
        old_handle = manager._handles[runtime_id]
    old_pid = old_handle.process.pid
    kill_started = perf_counter()
    old_handle.process.kill()
    old_handle.process.join(timeout=5)
    manager._recovery_scan_requested.set()
    manager._monitor_wake_event.set()
    deadline = monotonic() + 30.0
    while monotonic() < deadline:
        if runtime_id in manager._groups:
            current = manager._groups[runtime_id].members.get(group_id)
        else:
            current = manager._handles.get(runtime_id)
        if (
            current is not None
            and current.process.pid != old_pid
            and current.process.is_alive()
        ):
            # 不再人工调用 monitor.refresh()，端到端验收后台恢复自动触发局部状态刷新
            st = client.get(
                f"/api/v1/workflows/app-runtimes/{runtime_id}/status?project_id=project-1",
                headers=headers,
            )
            if st.status_code == 200 and st.json().get("ready") is True:
                ready_perf = perf_counter()
                elapsed_s = round(ready_perf - kill_started, 3)
                first_data_ms = None
                if callable(invoke_after_ready):
                    t_data = perf_counter()
                    data_deadline = monotonic() + 10.0
                    while True:
                        try:
                            invoke_after_ready()
                            break
                        except _LifecycleBusy:
                            if monotonic() >= data_deadline:
                                raise
                            sleep(0.05)
                    first_data_ms = round((perf_counter() - t_data) * 1000.0, 2)
                breakdown: dict[str, object] = {}
                groups_obj = manager._groups.get(runtime_id)
                if groups_obj is None:
                    breakdown.update({k: v for k, v in current.startup_timings_ms.items()
                                      if isinstance(v, (float, int))})
                if groups_obj is not None:
                    raw = dict(
                        groups_obj.last_group_recovery_timings_ms.get(group_id) or {}
                    )
                    detect_perf = raw.pop("detect_perf", None)
                    raw.pop("cleanup_done_perf", None)
                    raw.pop("schedule_perf", None)
                    spawn_done_perf = raw.pop("spawn_done_perf", None)
                    if isinstance(detect_perf, float):
                        breakdown["kill_to_detect_ms"] = round(
                            (detect_perf - kill_started) * 1000.0, 2
                        )
                    breakdown.update(raw)
                    if isinstance(spawn_done_perf, float):
                        breakdown["spawn_done_to_status_ready_ms"] = round(
                            (ready_perf - spawn_done_perf) * 1000.0, 2
                        )
                if first_data_ms is not None:
                    breakdown["ready_to_first_valid_data_ms"] = first_data_ms
                breakdown["kill_to_status_ready_ms"] = round(
                    (ready_perf - kill_started) * 1000.0, 2
                )
                return elapsed_s, breakdown
        sleep(0.1)
    raise AssertionError(f"{runtime_id}/{group_id} 未在 30s 内完成自动恢复")


def _measure_driver_host_recovery(
    manager,
    invoke_fn,
    runtime_id: str,
    seq: int,
) -> tuple[float, dict[str, object]]:
    """强杀当前应用对应的全部 DriverHost 子进程，测量自动重建并完成首次有效设备读取的耗时（秒）。"""

    hosts = list(manager.project_runtime._hosts.values())
    assert hosts, "未找到已连接的 DriverHost 进程"
    old_pids = {key: h.process.pid for key, h in manager.project_runtime._hosts.items()}
    kill_started = perf_counter()
    for host in hosts:
        host.process.kill()
        host.process.join(timeout=5)
    def _host_recovered(key, host_obj) -> bool:
        proc = host_obj.process
        if proc is None:
            return False
        try:
            if not proc.is_alive() or proc.pid == old_pids[key]:
                return False
        except ValueError:
            return False
        snap = dict(host_obj._snapshot)
        return bool(snap) and all(row.get("available") for row in snap.values())

    deadline = monotonic() + 30.0
    while monotonic() < deadline:
        cur_hosts = dict(manager.project_runtime._hosts)
        if set(cur_hosts.keys()) == set(old_pids.keys()) and all(
            _host_recovered(k, h) for k, h in cur_hosts.items()
        ):
            try:
                invoke_fn(runtime_id, seq)
            except _LifecycleBusy:
                sleep(0.1)
                continue
            elapsed = round(perf_counter() - kill_started, 3)
            timings = {
                str(k): dict(h.startup_timings_ms) for k, h in cur_hosts.items()
            }
            return elapsed, timings
        sleep(0.1)
    raise AssertionError(f"{runtime_id} 的 DriverHost 未在 30s 内完成自动恢复")


def test_three_startup_concurrency_parameters_are_orthogonal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 runtime / group / worker_spawn 三个启动并发参数完全正交，不再互相耦合放大。"""

    import psutil as psutil_mod

    factory, storage, _ = create_test_runtime(tmp_path, database_name="ortho-limits.db")
    try:
        # 高配主机（16 核 16 GiB）：三个参数各自按配置生效，group=1 绝不会被 runtime=8 放大为 8
        monkeypatch.setattr(psutil_mod, "cpu_count", lambda: 16)
        monkeypatch.setattr(
            psutil_mod,
            "virtual_memory",
            lambda: SimpleNamespace(available=16 * 1024**3),
        )
        m1 = WorkflowRuntimeWorkerManager(
            settings=BackendServiceSettings(
                workflow_runtime=BackendServiceWorkflowRuntimeConfig(
                    runtime_startup_parallelism=8,
                    group_startup_parallelism=1,
                    worker_spawn_parallelism=4,
                )
            ),
            session_factory=factory,
            dataset_storage=storage,
        )
        assert m1._spawn_limit == 8
        assert m1._group_spawn_limit == 1
        assert m1._worker_spawn_limit == 4
        assert m1._spawn_slots._value == 4

        m2 = WorkflowRuntimeWorkerManager(
            settings=BackendServiceSettings(
                workflow_runtime=BackendServiceWorkflowRuntimeConfig(
                    runtime_startup_parallelism=2,
                    group_startup_parallelism=4,
                    worker_spawn_parallelism=3,
                )
            ),
            session_factory=factory,
            dataset_storage=storage,
        )
        assert (m2._spawn_limit, m2._group_spawn_limit, m2._worker_spawn_limit) == (2, 4, 3)

        # 低配工控机（4 核或可用内存 4 GiB）：超过 2 的参数统一收紧到 2，已配置的 1 保持 1
        for cores, avail_gib in ((4, 16), (16, 4)):
            monkeypatch.setattr(psutil_mod, "cpu_count", lambda c=cores: c)
            monkeypatch.setattr(
                psutil_mod,
                "virtual_memory",
                lambda g=avail_gib: SimpleNamespace(available=g * 1024**3),
            )
            m_low = WorkflowRuntimeWorkerManager(
                settings=BackendServiceSettings(
                    workflow_runtime=BackendServiceWorkflowRuntimeConfig(
                        runtime_startup_parallelism=4,
                        group_startup_parallelism=4,
                        worker_spawn_parallelism=4,
                    )
                ),
                session_factory=factory,
                dataset_storage=storage,
            )
            assert (
                m_low._spawn_limit,
                m_low._group_spawn_limit,
                m_low._worker_spawn_limit,
            ) == (2, 2, 2)

            m_low_g1 = WorkflowRuntimeWorkerManager(
                settings=BackendServiceSettings(
                    workflow_runtime=BackendServiceWorkflowRuntimeConfig(
                        runtime_startup_parallelism=4,
                        group_startup_parallelism=1,
                        worker_spawn_parallelism=4,
                    )
                ),
                session_factory=factory,
                dataset_storage=storage,
            )
            assert (
                m_low_g1._spawn_limit,
                m_low_g1._group_spawn_limit,
                m_low_g1._worker_spawn_limit,
            ) == (2, 1, 2)
    finally:
        factory.engine.dispose()


def test_status_sampling_sync_and_fingerprint_guards(tmp_path: Path) -> None:
    """验证 7 类状态采样同步与指纹/版本/代次/Worker 身份硬拦截，不调用人工 refresh 即可就绪且绝不弱化防篡改。"""

    client, factory, storage = _create_runtime_api_client(
        tmp_path,
        database_name="status-sync-guards.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with client:
            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            manager = service.worker_manager

            tpl_v1, app_doc = _build_multi_group_app(
                group_count=2, with_custom_hello_in_default=True, greeting="HelloV1"
            )
            files.save_template(project_id="project-1", template=tpl_v1)
            files.save_application(project_id="project-1", application=app_doc)

            # 1) 正式发布版本创建 + 启动后立即查询 /status（无手动 monitor.refresh），直接 200 ready=True
            ver_v1, rid_pub = _publish_and_create_runtime(
                client, headers, app_doc.application_id, "正式发布状态测试"
            )
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_pub}/start", headers=headers
                ).status_code
                == 200
            )
            st_pub = client.get(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/status?project_id=project-1",
                headers=headers,
            )
            assert st_pub.status_code == 200, st_pub.text
            assert st_pub.headers["Cache-Control"] == "no-store"
            assert st_pub.json()["ready"] is True
            assert st_pub.json()["workflow_app_version_id"] == ver_v1

            # 2) 旧式 application_id 兼容创建 + 启动后立即查询 /status（无手动 refresh），同样 200 ready=True
            rid_legacy = _create_and_start_runtime(
                client=client,
                headers=headers,
                application_id=app_doc.application_id,
                display_name="旧式兼容状态测试",
            )
            st_leg = client.get(
                f"/api/v1/workflows/app-runtimes/{rid_legacy}/status?project_id=project-1",
                headers=headers,
            )
            assert st_leg.status_code == 200, st_leg.text
            assert st_leg.json()["ready"] is True
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_legacy}/stop", headers=headers
                ).status_code
                == 200
            )

            # 3) 启动中采样（desired_state="running" 且 active_revision_id=None）应报 runtime_not_running 而非 runtime_version_changed
            created_mid = client.post(
                "/api/v1/workflows/app-runtimes",
                json={
                    "project_id": "project-1",
                    "workflow_app_version_id": ver_v1,
                    "display_name": "启动中采样测试",
                },
                headers=headers,
            )
            assert created_mid.status_code == 201, created_mid.text
            rid_mid = created_mid.json()["workflow_runtime_id"]
            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                row = uow.workflow_runtime.get_workflow_app_runtime(rid_mid)
                assert row is not None and row.active_revision_id is None
                updated = uow.workflow_runtime.update_workflow_app_runtime_state_if_current(
                    replace(row, desired_state="running"),
                    expected_generation=row.revision_generation,
                    expected_revision_id=row.desired_revision_id,
                    expected_worker_instance_id=row.worker_instance_id,
                )
                assert updated is True
                uow.commit()
            finally:
                uow.close()
            client.app.state.service_status_monitor.refresh()
            st_mid = client.get(
                f"/api/v1/workflows/app-runtimes/{rid_mid}/status?project_id=project-1",
                headers=headers,
            )
            assert st_mid.status_code == 503, st_mid.text
            assert st_mid.json()["ready"] is False
            assert st_mid.json()["reason"] == "runtime_not_running", st_mid.json()
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_mid}/start", headers=headers
                ).status_code
                == 200
            )
            st_mid_ok = client.get(
                f"/api/v1/workflows/app-runtimes/{rid_mid}/status?project_id=project-1",
                headers=headers,
            )
            assert st_mid_ok.status_code == 200 and st_mid_ok.json()["ready"] is True
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_mid}/stop", headers=headers
                ).status_code
                == 200
            )

            # 4) 版本切换（v1 -> v2）后立即同步且旧版本/旧代次前置条件被 409 严格拒绝
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_pub}/stop", headers=headers
                ).status_code
                == 200
            )
            # 停机后无需手动 refresh，/status 立即返回 503 runtime_stopped
            st_stopped = client.get(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/status?project_id=project-1",
                headers=headers,
            )
            assert st_stopped.status_code == 503
            assert st_stopped.json()["reason"] == "runtime_stopped", st_stopped.json()

            tpl_v2, _ = _build_multi_group_app(
                group_count=2, with_custom_hello_in_default=True, greeting="HelloV2"
            )
            files.save_template(project_id="project-1", template=tpl_v2)
            ver_v2 = _publish_current_draft(
                client=client,
                headers=headers,
                application_id=app_doc.application_id,
                release_notes="v2-greeting",
            )
            sel = client.post(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/select-version",
                json={"workflow_app_version_id": ver_v2, "expected_generation": 1},
                headers=headers,
            )
            assert sel.status_code == 200, sel.text
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_pub}/start", headers=headers
                ).status_code
                == 200
            )
            st_v2 = client.get(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/status?project_id=project-1",
                headers=headers,
            )
            assert st_v2.status_code == 200 and st_v2.json()["ready"] is True
            assert st_v2.json()["workflow_app_version_id"] == ver_v2
            current_gen = st_v2.json()["runtime_generation"]

            stale_ver = client.post(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/invoke?response_mode=run",
                json={},
                headers={**headers, "X-Amvision-Expected-App-Version": ver_v1},
            )
            assert stale_ver.status_code == 409, stale_ver.text
            stale_gen = client.post(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/invoke?response_mode=run",
                json={},
                headers={
                    **headers,
                    "X-Amvision-Expected-Runtime-Generation": str(current_gen - 1),
                },
            )
            assert stale_gen.status_code == 409, stale_gen.text
            fresh_v2 = client.post(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/invoke?response_mode=run",
                json={},
                headers={
                    **headers,
                    "X-Amvision-Expected-App-Version": ver_v2,
                    "X-Amvision-Expected-Runtime-Generation": str(current_gen),
                },
            )
            assert fresh_v2.status_code == 200, fresh_v2.text
            assert "HelloV2" in str(fresh_v2.json()["outputs"]["out_default"])

            # 5) Worker 异常退出并自动恢复后，旧组 Worker 身份必须被 409 拒绝
            preview_before = client.get(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/preview-snapshot",
                headers=headers,
            ).json()
            stale_g2_worker = next(
                g["worker_instance_id"]
                for g in preview_before["execution_groups"]
                if g["group_id"] == "group_2"
            )
            _measure_single_group_recovery(client, headers, manager, rid_pub, "group_2")
            stale_worker_resp = client.post(
                f"/api/v1/workflows/app-runtimes/{rid_pub}/entries/entry_g2/events",
                json={"sequence": 1, "value": 10},
                headers={
                    **headers,
                    "X-Amvision-Expected-Group-Worker": stale_g2_worker,
                },
            )
            assert stale_worker_resp.status_code == 409, stale_worker_resp.text

            # 6) 真实快照指纹不一致时，/status 必须返回 503 runtime_version_changed 且 /invoke 返回 409
            groups_obj = manager._groups[rid_pub]
            default_handle = groups_obj.members["default"]
            orig_group_fp = groups_obj.fingerprint
            orig_fp = default_handle.expected_snapshot_fingerprint
            orig_state = default_handle.latest_runtime_state
            try:
                groups_obj.fingerprint = "tampered-digest-deadbeef"
                default_handle.expected_snapshot_fingerprint = "tampered-digest-deadbeef"
                if orig_state is not None:
                    default_handle.latest_runtime_state = replace(
                        orig_state,
                        loaded_snapshot_fingerprint="tampered-digest-deadbeef",
                    )
                client.app.state.service_status_monitor.refresh()
                st_tampered = client.get(
                    f"/api/v1/workflows/app-runtimes/{rid_pub}/status?project_id=project-1",
                    headers=headers,
                )
                assert st_tampered.status_code == 503, st_tampered.text
                assert st_tampered.json()["ready"] is False
                assert (
                    st_tampered.json()["reason"] == "runtime_version_changed"
                ), st_tampered.json()

                inv_tampered = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_pub}/invoke?response_mode=run",
                    json={},
                    headers=headers,
                )
                assert inv_tampered.status_code == 409, inv_tampered.text
            finally:
                groups_obj.fingerprint = orig_group_fp
                default_handle.expected_snapshot_fingerprint = orig_fp
                default_handle.latest_runtime_state = orig_state

            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_pub}/stop", headers=headers
                ).status_code
                == 200
            )
    finally:
        factory.engine.dispose()


def test_status_partial_refresh_staleness_and_generation_guards() -> None:
    """验证局部刷新不延长全局/他实例有效期、旧全量采集不得覆写新变更或复活已删墓碑、且并发刷新单飞合并。"""

    from backend.service.application.errors import ResourceNotFoundError
    from backend.service.application.service_status import ServiceStatusMonitor
    from backend.service.application.workflows.readiness import (
        RuntimeScope,
        WorkflowReadiness,
    )

    class _FakeManager:
        def __init__(self) -> None:
            self.obs: dict[str, dict[str, object]] = {
                "rt-a": {
                    "ready": True,
                    "revision_id": "rev-a1",
                    "generation": 1,
                    "fingerprint": "fp-a1",
                },
                "rt-b": {
                    "ready": True,
                    "revision_id": "rev-b1",
                    "generation": 1,
                    "fingerprint": "fp-b1",
                },
            }

        def observe_runtime(self, runtime_id: str) -> dict[str, object]:
            return dict(self.obs.get(runtime_id, {}))

    sample_routes = {
        "invoke": {
            "entry_id": "call",
            "kind": "invoke",
            "group_id": "default",
            "allow_when_degraded": True,
            "required": True,
            "channels": (),
        }
    }
    mgr = _FakeManager()
    readiness = WorkflowReadiness(mgr)
    readiness.max_age = 0.25
    scope_a1 = RuntimeScope(
        "project-1", "rt-a", "ver-a1", "rev-a1", 1, "fp-a1", sample_routes
    )
    scope_b1 = RuntimeScope(
        "project-1", "rt-b", "ver-b1", "rev-b1", 1, "fp-b1", sample_routes
    )
    readiness.publish(monotonic(), {"rt-a": scope_a1, "rt-b": scope_b1}, {})
    assert readiness.query("project-1", "rt-a")["ready"] is True
    assert readiness.query("project-1", "rt-b")["ready"] is True

    # 1) 模拟并发全量采集在局部变更前开始：旧全量采集（collected_at_seq）晚到时不得覆写 v2 或复活已删除的 rt-b
    stale_seq = readiness.current_mutation_seq()
    scope_a2 = RuntimeScope(
        "project-1", "rt-a", "ver-a2", "rev-a2", 2, "fp-a2", sample_routes
    )
    mgr.obs["rt-a"] = {
        "ready": True,
        "revision_id": "rev-a2",
        "generation": 2,
        "fingerprint": "fp-a2",
    }
    seq_a = readiness.begin_runtime_refresh("rt-a")
    try:
        assert readiness.upsert_runtime_scope("rt-a", scope_a2, mutation_seq=seq_a)
    finally:
        readiness.end_runtime_refresh("rt-a")
    seq_b = readiness.begin_runtime_refresh("rt-b")
    try:
        assert readiness.remove_runtime_scope("rt-b", mutation_seq=seq_b)
    finally:
        readiness.end_runtime_refresh("rt-b")

    # 迟到的旧全量采集试图写回 rt-a=ver-a1 与已删的 rt-b
    readiness.publish(
        monotonic(),
        {"rt-a": scope_a1, "rt-b": scope_b1},
        {},
        collected_at_seq=stale_seq,
    )
    qa = readiness.query("project-1", "rt-a")
    assert qa["ready"] is True and qa["workflow_app_version_id"] == "ver-a2", qa
    with pytest.raises(ResourceNotFoundError):
        readiness.query("project-1", "rt-b")

    # 2) 高频局部更新 rt-a 绝不能延长全局 stamp（max_age=0.25s）；后台全量停摆后 rt-b 与 rt-a 均按时过期为 status_stale
    readiness.publish(monotonic(), {"rt-a": scope_a2, "rt-b": scope_b1}, {})
    for _ in range(5):
        sleep(0.07)
        seq_loop = readiness.begin_runtime_refresh("rt-a")
        try:
            readiness.upsert_runtime_scope("rt-a", scope_a2, mutation_seq=seq_loop)
        finally:
            readiness.end_runtime_refresh("rt-a")
    assert readiness.query("project-1", "rt-b")["reason"] == "status_stale"
    assert readiness.query("project-1", "rt-a")["reason"] == "status_stale"

    # 3) 16 并发调用 refresh_coalesced() 单飞合并，实际 collector 调用次数 <= 2
    call_count = 0

    def slow_collector() -> list[dict[str, object]]:
        nonlocal call_count
        call_count += 1
        sleep(0.08)
        return [{"kind": "service", "id": "database", "ready": True, "code": "ok"}]

    monitor = ServiceStatusMonitor(slow_collector, "test-inst", interval=60.0)
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda _: monitor.refresh_coalesced(), range(16)))
    assert 1 <= call_count <= 2, f"并发刷新未合并: call_count={call_count}"


def _benchmark_model(directory: Path, image: dict):
    """读取可选的项目实样清单，两个基准共用同一模型、标签顺序和预期类别。"""
    pkg = sample_package()
    manifest = os.getenv("AMVAR_BENCHMARK_ONNX")
    if not manifest:
        pkg.inference.input_size = {"width": 64, "height": 64}
        return pkg, _build_tiny_classification_onnx(directory / "tiny_cls.onnx"), {"good", "bad"}
    sample = json.loads(Path(manifest).read_text("utf-8"))
    pkg.inference.input_size = sample["input_size"]
    pkg.inference.labels = sample["labels"]
    pkg.model.model_scale = sample["scale"]
    image["image_base64"] = base64.b64encode(Path(sample["image"]).read_bytes()).decode("ascii")
    assert sample["expected"] in sample["labels"]
    return pkg, Path(sample["model"]), {sample["expected"]}


def _import_cpu_model(
    tmp_path, factory, storage, img_binding_payload, *, project="project-1", deployment="deployment-1"
):
    """在测试项目创建独立的 CPU 部署副本，绝不操作开发库原实例。"""
    from backend.service.domain.models.model_input_spec import (
        SpatialSize,
        build_yolo_model_input_spec,
    )

    pkg, onnx_file, expected = _benchmark_model(tmp_path, img_binding_payload)
    onnx_bytes = onnx_file.read_bytes()
    transfer = ModelDeploymentTransferService(factory, storage)
    pkg.model_build = PortableBuild(
        model_build_id="build-bench-cls",
        build_format="onnx",
        runtime_backend="onnxruntime",
        runtime_precision="fp32",
    )
    pkg.deployment.runtime_backend = "onnxruntime"
    pkg.deployment.runtime_configuration = (
        serialize_deployment_runtime_configuration(
            build_default_runtime_configuration(
                runtime_backend="onnxruntime", device_name="cpu"
            )
        )
    )
    pkg.inference.checkpoint_file = None
    pkg.files[0].owner = "build"
    pkg.files[0].path = "model.onnx"
    pkg.files[0].logical_name = "model.onnx"
    pkg.files[0].file_type = "onnx"
    pkg.files[0].sha256 = hashlib.sha256(onnx_bytes).hexdigest()
    pkg.files[0].byte_size = len(onnx_bytes)
    # 迁移和直接推理使用同一输入契约，避免构建缺少张量信息却能在基准中启动。
    spec = build_yolo_model_input_spec(
        spatial_size=SpatialSize(**pkg.inference.input_size), task_type="classification"
    ).to_payload()
    pkg.inference.model_input_spec = spec
    pkg.model_version.metadata.update(
        model_input_spec=spec, input_size=pkg.inference.input_size, category_names=pkg.inference.labels
    )
    pkg.model_build.metadata.update(model_input_spec=spec, input_tensor={"shape": spec["tensor_shape"]})
    pkg.inference.model_build_metadata = pkg.model_build.metadata
    pkg.deployment.deployment_instance_id = deployment
    op = transfer.create(project, "import")
    write_package(
        storage.resolve(f"{transfer.root(op)}/package.zip"),
        pkg,
        {"weights": onnx_file},
    )
    transfer.uploaded(op["operation_id"])
    transfer.run(op["operation_id"])
    ready_op = transfer.get(op["operation_id"])
    assert ready_op["state"] == "ready", ready_op
    transfer.commit(
        op["operation_id"],
        ImportOptions(
            analysis_revision=ready_op["analysis_revision"],
            idempotency_key="bench-cls-import",
        ),
    )
    transfer.run(op["operation_id"])
    assert transfer.get(op["operation_id"])["state"] == "completed"

    return expected


@contextmanager
def _record_benchmark_failure():
    """在退出 TestClient 之前保留最初的业务失败，避免清理异常覆盖堆栈。"""
    try:
        yield
    except Exception:
        traceback.print_exc()
        raise


def test_startup_timings_memory_and_recovery_benchmark(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """在全 15 节点包 + 第三方 Vue 控件 + 真实 ONNX 部署 + 模拟 PLC/相机环境下，采集 6 类真实应用冷/热启动、首次调用、恢复与双内存基线。"""

    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path / "mvs-bench-state"))
    custom_root = _install_all_15_packs_with_sim_camera(tmp_path)
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="startup-6app-benchmark.db"
    )
    app = create_app(
        settings=BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(
                root_dir=str(storage.root_dir)
            ),
            queue=BackendServiceQueueConfig(root_dir=str(queue.root_dir)),
            custom_nodes=BackendServiceCustomNodesConfig(root_dir=str(custom_root)),
            inference_daemon=BackendServiceInferenceDaemonConfig(
                runtime_owner="embedded"
            ),
            local_memory=LocalMemorySettings(
                root_dir=str(tmp_path / "local-buffer-broker")
            ),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=True),
        ),
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
    )
    headers = build_test_headers(
        scopes="node-packs:manage,workflows:read,workflows:write,models:read,models:write"
    )
    png_b64 = base64.b64encode(build_valid_test_png_bytes()).decode("ascii")
    img_binding_payload = {
        "image_base64": png_b64,
        "media_type": "image/png",
    }
    summary_rows: list[dict[str, object]] = []

    try:
        with simulated_plc() as plc, TestClient(app) as client, _record_benchmark_failure():
            # 1) 注册共享 PLC 与模拟海康相机
            dev_api = "/api/v1/workflows/projects/project-1/devices"
            assert (
                client.put(
                    f"{dev_api}/combo-plc",
                    json=ProjectDevice(
                        device_id="combo-plc",
                        name="基准测试 PLC",
                        driver="modbus-tcp",
                        connection={"host": plc.host, "port": plc.port, "retries": 0},
                        channels=[
                            {
                                "key": "sensor_ch",
                                "name": "传感器点位",
                                "actions": ["read"],
                                "parameters": {"address": 0, "count": 1},
                                "freshness_ms": 1000,
                            }
                        ],
                    ).model_dump(),
                    headers=headers,
                ).status_code
                == 200
            )
            assert (
                client.put(
                    f"{dev_api}/bench-cam-0",
                    json=ProjectDevice(
                        device_id="bench-cam-0",
                        name="基准测试相机 0",
                        driver="hikrobot-mvs",
                        connection={"serial_number": "bench-cam-0"},
                        channels=[
                            {
                                "key": "shot",
                                "name": "主拍",
                                "actions": ["capture", "latest"],
                                "freshness_ms": 2000,
                            }
                        ],
                    ).model_dump(),
                    headers=headers,
                ).status_code
                == 200
            )

            # 3) 导入并启动真实 ONNXRuntime CPU 分类模型部署（deployment-1）
            expected = _import_cpu_model(tmp_path, factory, storage, img_binding_payload)
            dep_start = client.post(
                "/api/v1/models/classification/deployment-instances/deployment-1/sync/start",
                headers=headers,
            )
            assert dep_start.status_code == 200, dep_start.text

            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            manager = service.worker_manager

            # 组装 6 类真实应用基准用例
            t1, a1 = _build_multi_group_app(
                group_count=1, with_custom_hello_in_default=True
            )
            t2, a2 = _build_multi_group_app(
                group_count=2, with_custom_hello_in_default=True
            )
            t4, a4 = _build_multi_group_app(
                group_count=4, with_custom_hello_in_default=True
            )
            t_combo, a_combo = _build_19node_4g_9panel_vue_combo_app()
            t_model, a_model = _build_model_deployment_app("deployment-1")
            t_mixed, a_mixed = _build_plc_camera_mixed_app()

            def _invoke_hello(rid: str, seq: int) -> None:
                resp = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                    json={},
                    headers=headers,
                )
                _check_probe_response(resp)
                assert "Hi, LineA!" in str(resp.json()["outputs"]["out_default"])

            def _invoke_combo(rid: str, seq: int) -> None:
                r_a = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/entries/evt_meter_a/events",
                    json={"sequence": seq, "value": 229},
                    headers=headers,
                )
                _check_probe_response(r_a)
                r_b = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/entries/evt_meter_b/events",
                    json={"sequence": seq, "value": 229},
                    headers=headers,
                )
                _check_probe_response(r_b)
                assert r_a.json()["outputs"]["out_meter_a"]["value"] == 231
                assert r_b.json()["outputs"]["out_meter_b"]["value"] == 228

            def _invoke_model(rid: str, seq: int) -> None:
                resp = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                    json={"input_bindings": {"request_image_base64": img_binding_payload}},
                    headers=headers,
                )
                _check_probe_response(resp)
                cats = resp.json()["outputs"]["categories"]
                assert cats["items"] and cats["items"][0]["class_name"] in expected, cats

            def _invoke_plc_cam(rid: str, seq: int) -> None:
                r_plc = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/entries/plc_evt/events",
                    json={"sequence": seq, "value": {}},
                    headers=headers,
                )
                _check_probe_response(r_plc)
                assert r_plc.json().get("state") == "succeeded", r_plc.json()
                plc_out = r_plc.json().get("outputs", {}).get("plc_val", {}).get("value", {})
                assert plc_out.get("value") == plc.registers.get((1, 0), 0), r_plc.json()
                assert plc_out.get("connection_id"), r_plc.json()
                r_cam = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/entries/cam_evt/events",
                    json={"sequence": seq, "value": {}},
                    headers=headers,
                )
                _check_probe_response(r_cam)
                assert r_cam.json().get("state") == "succeeded", r_cam.json()
                cam_outputs = r_cam.json().get("outputs", {})
                cam_meta = cam_outputs.get("cam_meta", {}).get("value", {})
                assert cam_meta.get("frame_number") and cam_meta.get("connection_id"), r_cam.json()
                assert "cam_image" in cam_outputs, r_cam.json()

            benchmark_cases = [
                ("1g_lightweight", t1, a1, 1, "default", _invoke_hello),
                ("2g_app", t2, a2, 2, "group_2", _invoke_hello),
                ("4g_lightweight", t4, a4, 4, "group_4", _invoke_hello),
                ("19node_4g_9panel_vue_combo", t_combo, a_combo, 4, "meter_b", _invoke_combo),
                ("model_deployment_app", t_model, a_model, 1, "default", _invoke_model),
                ("plc_camera_mixed_app", t_mixed, a_mixed, 2, "cam_group", _invoke_plc_cam),
            ]

            case = os.getenv("AMVAR_BENCHMARK_CASE")
            if case:
                benchmark_cases = [item for item in benchmark_cases if item[0] == case]
                assert benchmark_cases, f"未知基准应用 {case}"
            trials = max(1, int(os.getenv("AMVAR_BENCHMARK_TRIALS", "1")))
            for label, tpl, flow_app, expected_groups, recovery_group, invoke_fn in benchmark_cases:
                files.save_template(project_id="project-1", template=tpl)
                files.save_application(project_id="project-1", application=flow_app)
                _, rid = _publish_and_create_runtime(
                    client, headers, flow_app.application_id, f"基准-{label}"
                )

                cold_trials: list[float] = []
                warm_trials: list[float] = []
                group_rec_trials: list[float] = []
                driver_rec_trials: list[float] = []
                first_invoke_trials: list[float] = []
                warm_invoke_trials: list[float] = []
                last_worker_metrics: dict[str, dict[str, object]] = {}
                last_driver_timings: dict[str, object] = {}
                last_recovery_breakdown: dict[str, object] = {}

                for trial_idx in range(trials):
                    psutil.cpu_percent()
                    disk = psutil.disk_io_counters()
                    seq_base = trial_idx * 20
                    # 冷启动（每次试验独立测冷起/停机/热起/恢复）
                    t_cold = perf_counter()
                    start_resp = client.post(
                        f"/api/v1/workflows/app-runtimes/{rid}/start", headers=headers
                    )
                    assert start_resp.status_code == 200, start_resp.text
                    cold_trials.append(round(perf_counter() - t_cold, 3))

                    # 启动后立即查 /status（无手动 refresh），应直接 200 ready=True
                    st = client.get(
                        f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                        headers=headers,
                    )
                    assert st.status_code == 200 and st.json()["ready"] is True, st.text

                    worker_metrics = _collect_worker_metrics(manager, rid)
                    last_worker_metrics = worker_metrics
                    assert len(worker_metrics) == expected_groups
                    for gid, info in worker_metrics.items():
                        timings = info["startup_timings_ms"]
                        assert isinstance(timings, dict)
                        for req_key in (
                            "spawn_and_import_ms",
                            "bootstrap_init_ms",
                            "catalog_load_ms",
                            "snapshot_verify_ms",
                            "handler_register_ms",
                            "project_resource_ms",
                            "model_prepare_ms",
                            "lifecycle_start_ms",
                            "child_total_ms",
                            "parent_total_group_spawn_ms",
                        ):
                            assert req_key in timings, f"{label}/{gid} missing {req_key}"
                        if label == "4g_lightweight":
                            loaded = timings.get("loaded_custom_node_packs", [])
                            if gid == "default":
                                assert loaded == ["hello.world-nodes"], loaded
                            else:
                                assert (
                                    loaded == []
                                ), f"{gid} 不应加载无关自定义节点包: {loaded}"
                        # 纯逻辑 / PLC / 界面 Worker 启动期禁止加载任何重型视觉依赖
                        if label in {
                            "1g_lightweight",
                            "2g_app",
                            "4g_lightweight",
                        } or (
                            label == "19node_4g_9panel_vue_combo"
                            and gid in {"default", "meter_b", "plc_poll"}
                        ):
                            assert (
                                timings.get("loaded_heavy_modules") == []
                            ), f"{label}/{gid} 加载了无关重型模块: {timings.get('loaded_heavy_modules')}"

                    if manager.project_runtime._hosts:
                        for host_key, host_obj in manager.project_runtime._hosts.items():
                            last_driver_timings[str(host_key)] = dict(
                                host_obj.startup_timings_ms
                            )
                            assert (
                                host_obj.startup_timings_ms.get("loaded_heavy_modules")
                                == []
                            ), host_obj.startup_timings_ms

                    # 首次有效业务调用（核对延迟加载未将过多耗时转移到首次业务）
                    t_first = perf_counter()
                    invoke_fn(rid, seq_base + 1)
                    first_invoke_trials.append(round((perf_counter() - t_first) * 1000.0, 2))

                    # 5 次热调用中位数
                    warm_latencies: list[float] = []
                    for offset in range(2, 7):
                        t0 = perf_counter()
                        invoke_fn(rid, seq_base + offset)
                        warm_latencies.append(round((perf_counter() - t0) * 1000.0, 2))
                    warm_invoke_trials.append(round(statistics.median(warm_latencies), 2))

                    # 停机后再热启动
                    assert (
                        client.post(
                            f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers
                        ).status_code
                        == 200
                    )
                    t_warm_start = perf_counter()
                    assert (
                        client.post(
                            f"/api/v1/workflows/app-runtimes/{rid}/start", headers=headers
                        ).status_code
                        == 200
                    )
                    warm_trials.append(round(perf_counter() - t_warm_start, 3))

                    # 单组崩溃自动恢复耗时与单次时间线全分段剖析（全程无人工 refresh）
                    rec_s, rec_breakdown = _measure_single_group_recovery(
                        client,
                        headers,
                        manager,
                        rid,
                        recovery_group,
                        invoke_after_ready=lambda r=rid, s=seq_base + 9, fn=invoke_fn: fn(r, s),
                    )
                    group_rec_trials.append(rec_s)
                    last_recovery_breakdown = rec_breakdown
                    disk_after = psutil.disk_io_counters()
                    print("WORKFLOW_TRIAL " + json.dumps({
                        "cpu_percent": psutil.cpu_percent(),
                        "available_mib": psutil.virtual_memory().available // 2**20,
                        "disk_read_ms": (disk_after.read_time - disk.read_time
                                         if disk and disk_after else None),
                        "worker_pids": {gid: data["pid"] for gid, data in worker_metrics.items()},
                        "label": label, "trial": trial_idx + 1,
                        "cold_s": cold_trials[-1], "warm_s": warm_trials[-1],
                        "recovery_s": rec_s, "recovery": rec_breakdown,
                        "workers": {gid: data["startup_timings_ms"]
                                    for gid, data in worker_metrics.items()},
                    }, ensure_ascii=False), flush=True)

                    if label == "plc_camera_mixed_app":
                        hosts = manager.project_runtime._hosts
                        assert all(h.startup_timings_ms["core_modules_loaded"] == 0 for h in hosts.values())
                        assert hosts["project-1", "hikrobot-mvs"].startup_timings_ms["prewarmed"]
                        assert hosts["project-1", "modbus-tcp"].startup_timings_ms["prewarmed"]

                    # 带模拟设备的应用额外测量 DriverHost 崩溃自动恢复耗时
                    if label in {"19node_4g_9panel_vue_combo", "plc_camera_mixed_app"}:
                        active_hosts = {key[1]: dict(host.startup_timings_ms)
                                        for key, host in manager.project_runtime._hosts.items()}
                        psutil.cpu_percent()
                        drv_rec_s, drv_rec_timings = _measure_driver_host_recovery(
                            manager, invoke_fn, rid, seq_base + 10
                        )
                        print("DRIVER_TRIAL " + json.dumps({
                            "label": label, "trial": trial_idx + 1, "active": active_hosts,
                            "recovery_s": drv_rec_s, "restart": drv_rec_timings, "cpu_percent": psutil.cpu_percent(),
                        }), flush=True)
                        assert all("first_device_attach_ms" in record and "first_attach_connect_ms" in record
                                   for record in drv_rec_timings.values())
                        driver_rec_trials.append(drv_rec_s)
                        last_driver_timings = drv_rec_timings

                    assert (
                        client.post(
                            f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers
                        ).status_code
                        == 200
                    )

                row_summary: dict[str, object] = {
                    "app": label,
                    "trials": trials,
                    "nodes": len(tpl.nodes),
                    "groups": expected_groups,
                    "cold_start_p50_s": round(statistics.median(cold_trials), 3),
                    "cold_start_max_s": max(cold_trials),
                    "warm_start_p50_s": round(statistics.median(warm_trials), 3),
                    "warm_start_max_s": max(warm_trials),
                    "single_group_recovery_p50_s": round(
                        statistics.median(group_rec_trials), 3
                    ),
                    "single_group_recovery_max_s": max(group_rec_trials),
                    "first_invoke_p50_ms": round(
                        statistics.median(first_invoke_trials), 2
                    ),
                    "warm_invoke_p50_ms": round(
                        statistics.median(warm_invoke_trials), 2
                    ),
                    "total_private_mib": round(
                        sum(item["private_mib"] for item in last_worker_metrics.values()),
                        2,
                    ),
                    "avg_private_mib": round(
                        statistics.mean(
                            item["private_mib"] for item in last_worker_metrics.values()
                        ),
                        2,
                    ),
                    "total_rss_mib": round(
                        sum(item["rss_mib"] for item in last_worker_metrics.values()), 2
                    ),
                    "avg_rss_mib": round(
                        statistics.mean(
                            item["rss_mib"] for item in last_worker_metrics.values()
                        ),
                        2,
                    ),
                    "total_threads": sum(
                        item["threads"] for item in last_worker_metrics.values()
                    ),
                    "total_handles": sum(
                        item["handles"] for item in last_worker_metrics.values()
                    ),
                    "workers": last_worker_metrics,
                    "last_group_recovery_timings_ms": last_recovery_breakdown,
                }
                if driver_rec_trials:
                    # 跨批次复核必须保留每轮观测值，不能对两批中位数再取平均。
                    row_summary["driver_host_recovery_trials_s"] = driver_rec_trials
                    row_summary["driver_host_recovery_p50_s"] = round(
                        statistics.median(driver_rec_trials), 3
                    )
                    row_summary["driver_host_recovery_max_s"] = max(driver_rec_trials)
                    row_summary["driver_hosts"] = last_driver_timings
                summary_rows.append(row_summary)

            assert (
                client.post(
                    "/api/v1/models/classification/deployment-instances/deployment-1/sync/stop",
                    headers=headers,
                ).status_code
                == 200
            )
            print("\n=== 6-APP REAL WORKFLOW STARTUP BENCHMARK ===")
            print(json.dumps(summary_rows, ensure_ascii=False, indent=2), flush=True)
    finally:
        factory.engine.dispose()


def test_unrelated_broken_node_pack_does_not_block_app_startup(tmp_path: Path) -> None:
    """无关坏包存在时，不依赖该包的应用仍可正常发布、启动与执行。"""

    custom_root = tmp_path / "custom_nodes"
    shutil.copytree(
        Path("custom_nodes/hello_world_nodes"), custom_root / "hello_world_nodes"
    )
    broken_dir = custom_root / "broken_unrelated_pack"
    broken_dir.mkdir(parents=True)
    (broken_dir / "manifest.json").write_text(
        json.dumps(
            {
                "format_id": "amvision.node-pack-manifest.v1",
                "node_pack_id": "broken.unrelated",
                "display_name": "Broken Pack",
                "version": "0.1.0",
                "sdk_version": ">=1.2,<2",
                "enabledByDefault": True,
                "customNodeCatalogPath": "workflow/catalog.json",
                "entrypoints": {"backend": "backend/entry.py"},
            }
        ),
        encoding="utf-8",
    )
    (broken_dir / "workflow").mkdir(parents=True)
    (broken_dir / "workflow" / "catalog.json").write_text(
        "{invalid json", encoding="utf-8"
    )

    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="broken-pack.db"
    )
    app = create_app(
        settings=BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(
                root_dir=str(storage.root_dir)
            ),
            queue=BackendServiceQueueConfig(root_dir=str(queue.root_dir)),
            custom_nodes=BackendServiceCustomNodesConfig(root_dir=str(custom_root)),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
        ),
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with TestClient(app) as client:
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            template, flow_app = _build_multi_group_app(
                group_count=2,
                with_custom_hello_in_default=True,
            )
            files.save_template(project_id="project-1", template=template)
            files.save_application(project_id="project-1", application=flow_app)
            rid = _create_and_start_runtime(
                client=client,
                headers=headers,
                application_id=flow_app.application_id,
                display_name="坏包隔离验证",
            )
            resp = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                json={},
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            stop_resp = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/stop",
                headers=headers,
            )
            assert stop_resp.status_code == 200, stop_resp.text
    finally:
        factory.engine.dispose()


def test_managed_store_per_group_isolation_and_whole_version_lock_preserved(
    tmp_path: Path,
) -> None:
    """验证受管安装库下：组级模块按需加载，同时整版发布执行锁与防篡改/停用拦截绝不弱化。"""

    from amvar_node_sdk.examples.build import build

    from tests.test_node_pack_workflow_execution import (
        CONSUMER,
        PROVIDER,
        RUNTIMES,
        _change,
        _client,
    )

    provider_zip, consumer_zip = build(tmp_path / "sdk_packs")
    client, factory = _client(tmp_path)
    project = "project-1"
    try:
        with client:
            _change(client, PROVIDER, provider_zip.read_bytes(), enabled=True)
            _change(client, CONSUMER, consumer_zip.read_bytes(), enabled=True)

            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            files = LocalWorkflowJsonService(
                dataset_storage=client.app.state.dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            template = WorkflowGraphTemplate(
                template_id="tpl-managed-2g",
                template_version="1.0.0",
                display_name="受管双组隔离",
                nodes=(
                    WorkflowGraphNode(
                        node_id="call_core",
                        node_type_id="core.event.invoke",
                        parameters={
                            "display_name": "纯核心调用",
                            "allow_when_degraded": True,
                        },
                    ),
                    WorkflowGraphNode(
                        node_id="evt_inspect",
                        node_type_id="core.event.sdk",
                        parameters={
                            "display_name": "测量事件",
                            "group_id": "inspect_group",
                            "target_node_id": "inspect_node",
                        },
                    ),
                    WorkflowGraphNode(
                        node_id="inspect_node",
                        node_type_id="custom.example.inspect",
                    ),
                ),
                edges=(),
                template_inputs=(),
                template_outputs=(
                    WorkflowGraphOutput(
                        output_id="core_out",
                        display_name="core_out",
                        payload_type_id="value.v1",
                        source_node_id="call_core",
                        source_port="value",
                    ),
                    WorkflowGraphOutput(
                        output_id="inspect_out",
                        display_name="inspect_out",
                        payload_type_id="example.length.v1",
                        source_node_id="inspect_node",
                        source_port="result",
                    ),
                ),
                metadata={
                    "execution_groups": [
                        {
                            "group_id": "inspect_group",
                            "name": "测量组",
                            "required": True,
                        }
                    ]
                },
            )
            flow_app = FlowApplication(
                application_id="app-managed-2g",
                display_name="受管双组应用",
                template_ref=FlowTemplateReference(
                    template_id="tpl-managed-2g",
                    template_version="1.0.0",
                    source_uri="templates/tpl-managed-2g/1.0.0.json",
                ),
                bindings=(
                    FlowApplicationBinding(
                        binding_id="core_out",
                        direction="output",
                        template_port_id="core_out",
                        binding_kind="http-response",
                    ),
                    FlowApplicationBinding(
                        binding_id="inspect_out",
                        direction="output",
                        template_port_id="inspect_out",
                        binding_kind="http-response",
                    ),
                ),
                metadata={"project_id": project},
            )
            files.save_template(project_id=project, template=template)
            files.save_application(project_id=project, application=flow_app)
            version_id = _publish_current_draft(
                client=client,
                headers={},
                application_id=flow_app.application_id,
                release_notes="v1",
            )
            created = client.post(
                RUNTIMES,
                json={
                    "project_id": project,
                    "workflow_app_version_id": version_id,
                    "display_name": "受管双组实例",
                },
            )
            assert created.status_code == 201, created.text
            rid = created.json()["workflow_runtime_id"]

            started = client.post(f"{RUNTIMES}/{rid}/start")
            assert started.status_code == 200, started.text

            metrics = _collect_worker_metrics(service.worker_manager, rid)
            assert (
                metrics["default"]["startup_timings_ms"]["loaded_custom_node_packs"]
                == []
            )
            assert set(
                metrics["inspect_group"]["startup_timings_ms"][
                    "loaded_custom_node_packs"
                ]
            ) == {PROVIDER, CONSUMER}

            inv_core = client.post(
                f"{RUNTIMES}/{rid}/invoke?response_mode=run", json={}
            )
            assert inv_core.status_code == 200, inv_core.text

            stopped = client.post(f"{RUNTIMES}/{rid}/stop")
            assert stopped.status_code == 200, stopped.text

            _change(client, CONSUMER, action="disable")
            _change(client, PROVIDER, action="disable")

            restarted = client.post(f"{RUNTIMES}/{rid}/start")
            assert restarted.status_code == 409, restarted.text
            err = restarted.json()["error"]
            assert err["details"].get("requires_republish") is True
    finally:
        factory.engine.dispose()


def test_hardware_bounded_startup_parallelism_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 startup_parallelism_limit 按 CPU 核数与可用内存严格限幅，低配工控机不超并发。"""

    import psutil as psutil_mod

    from backend.service.settings import startup_parallelism_limit

    monkeypatch.setattr(psutil_mod, "cpu_count", lambda: 4)
    monkeypatch.setattr(
        psutil_mod,
        "virtual_memory",
        lambda: SimpleNamespace(available=16 * 1024**3),
    )
    assert startup_parallelism_limit(4) == 2

    monkeypatch.setattr(psutil_mod, "cpu_count", lambda: 16)
    monkeypatch.setattr(
        psutil_mod,
        "virtual_memory",
        lambda: SimpleNamespace(available=4 * 1024**3),
    )
    assert startup_parallelism_limit(4) == 2

    monkeypatch.setattr(psutil_mod, "cpu_count", lambda: 12)
    monkeypatch.setattr(
        psutil_mod,
        "virtual_memory",
        lambda: SimpleNamespace(available=12 * 1024**3),
    )
    assert startup_parallelism_limit(4) == 3

    monkeypatch.setattr(psutil_mod, "cpu_count", lambda: 16)
    monkeypatch.setattr(
        psutil_mod,
        "virtual_memory",
        lambda: SimpleNamespace(available=16 * 1024**3),
    )
    assert startup_parallelism_limit(4) == 4


def test_true_fresh_backend_process_cold_start_benchmark(tmp_path: Path) -> None:
    """真正独立新进程冷启动基准：每次试验拉起全新 Python 子进程，独立测量 backend 启动、模型加载、Worker 启动与首次有效推理结果。"""

    import subprocess
    import sys

    trials = max(1, int(os.getenv("AMVAR_FRESH_COLD_TRIALS", "3")))
    runner_script = tmp_path / "fresh_cold_runner.py"
    runner_script.write_text(
        """
import base64, hashlib, json, sys
from pathlib import Path
from time import perf_counter


def main() -> None:
    from fastapi.testclient import TestClient
    from backend.contracts.deployments.model_package import ImportOptions, PortableBuild
    from backend.service.api.app import create_app
    from backend.service.application.deployments.transfer_service import ModelDeploymentTransferService
    from backend.service.application.local_buffers import LocalBufferBrokerSettings
    from backend.service.application.local_memory import LocalMemorySettings
    from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
    from backend.service.domain.deployments.deployment_runtime_configuration import (
        build_default_runtime_configuration,
        serialize_deployment_runtime_configuration,
    )
    from backend.service.infrastructure.object_store.model_package_archive import write_package
    from backend.service.settings import (
        BackendServiceCustomNodesConfig,
        BackendServiceDatabaseConfig,
        BackendServiceDatasetStorageConfig,
        BackendServiceInferenceDaemonConfig,
        BackendServiceQueueConfig,
        BackendServiceSettings,
    )
    from tests.api_test_support import build_test_headers, build_valid_test_png_bytes, create_test_runtime
    from tests.test_workflow_startup_baseline_and_cropping import (
        _build_model_deployment_app,
        _benchmark_model,
        _publish_and_create_runtime,
    )

    trial_dir = Path(sys.argv[1]).resolve()
    custom_root = Path(sys.argv[2]).resolve()
    t_all = perf_counter()
    factory, storage, queue = create_test_runtime(trial_dir, database_name="fresh-cold.db")
    app = create_app(
        settings=BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(root_dir=str(storage.root_dir)),
            queue=BackendServiceQueueConfig(root_dir=str(queue.root_dir)),
            custom_nodes=BackendServiceCustomNodesConfig(root_dir=str(custom_root)),
            inference_daemon=BackendServiceInferenceDaemonConfig(runtime_owner="embedded"),
            local_memory=LocalMemorySettings(root_dir=str(trial_dir / "local-buffer-broker")),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=True),
        ),
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write,models:read,models:write")
    img_payload = {
        "image_base64": base64.b64encode(build_valid_test_png_bytes()).decode("ascii"),
        "media_type": "image/png",
    }
    try:
        with TestClient(app) as client:
            backend_boot_s = round(perf_counter() - t_all, 3)

            t_model = perf_counter()
            pkg, onnx_file, expected = _benchmark_model(trial_dir, img_payload)
            onnx_bytes = onnx_file.read_bytes()
            transfer = ModelDeploymentTransferService(factory, storage)
            pkg.model_build = PortableBuild(
                model_build_id="build-fresh-cold",
                build_format="onnx",
                runtime_backend="onnxruntime",
                runtime_precision="fp32",
            )
            pkg.deployment.runtime_backend = "onnxruntime"
            pkg.deployment.runtime_configuration = serialize_deployment_runtime_configuration(
                build_default_runtime_configuration(runtime_backend="onnxruntime", device_name="cpu")
            )
            pkg.inference.checkpoint_file = None
            pkg.files[0].owner = "build"
            pkg.files[0].path = "model.onnx"
            pkg.files[0].logical_name = "model.onnx"
            pkg.files[0].file_type = "onnx"
            pkg.files[0].sha256 = hashlib.sha256(onnx_bytes).hexdigest()
            pkg.files[0].byte_size = len(onnx_bytes)
            op = transfer.create("project-1", "import")
            write_package(storage.resolve(f"{transfer.root(op)}/package.zip"), pkg, {"weights": onnx_file})
            transfer.uploaded(op["operation_id"])
            transfer.run(op["operation_id"])
            ready_op = transfer.get(op["operation_id"])
            transfer.commit(
                op["operation_id"],
                ImportOptions(analysis_revision=ready_op["analysis_revision"], idempotency_key="fresh-cold-import"),
            )
            transfer.run(op["operation_id"])
            dep_start = client.post(
                "/api/v1/models/classification/deployment-instances/deployment-1/sync/start",
                headers=headers,
            )
            assert dep_start.status_code == 200, dep_start.text
            model_load_s = round(perf_counter() - t_model, 3)

            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            tpl, flow_app = _build_model_deployment_app("deployment-1")
            files.save_template(project_id="project-1", template=tpl)
            files.save_application(project_id="project-1", application=flow_app)
            _, rid = _publish_and_create_runtime(client, headers, flow_app.application_id, "真正冷启动")

            t_worker = perf_counter()
            assert client.post(f"/api/v1/workflows/app-runtimes/{rid}/start", headers=headers).status_code == 200
            worker_start_s = round(perf_counter() - t_worker, 3)

            t_infer = perf_counter()
            resp = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                json={"input_bindings": {"request_image_base64": img_payload}},
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            cats = resp.json()["outputs"]["categories"]["items"]
            assert cats and cats[0]["class_name"] in expected, cats
            first_valid_result_s = round(perf_counter() - t_infer, 3)
            first_result_at = perf_counter()
            end_to_end_cold_s = round(first_result_at - t_all, 3)

            assert client.post(f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers).status_code == 200
            assert client.post(
                "/api/v1/models/classification/deployment-instances/deployment-1/sync/stop",
                headers=headers,
            ).status_code == 200
            print("FRESH_COLD_JSON:" + json.dumps({
                "backend_boot_s": backend_boot_s,
                "model_load_s": model_load_s,
                "worker_start_s": worker_start_s,
                "first_valid_result_s": first_valid_result_s,
                "end_to_end_cold_s": end_to_end_cold_s,
                "spawn_to_result_s": round(first_result_at - float(sys.argv[3]), 3),
                "top_class": cats[0]["class_name"],
            }, ensure_ascii=False))
    finally:
        factory.engine.dispose()


if __name__ == "__main__":
    main()
""".strip()
        + "\n",
        encoding="utf-8",
    )

    custom_root = tmp_path / "custom_nodes"
    shutil.copytree(
        Path("custom_nodes/hello_world_nodes"), custom_root / "hello_world_nodes"
    )
    rows: list[dict[str, object]] = []
    env = {**os.environ, "PYTHONPATH": str(Path.cwd())}
    for idx in range(trials):
        trial_dir = tmp_path / f"trial_{idx}"
        trial_dir.mkdir(parents=True, exist_ok=True)
        process_started = perf_counter()
        proc = subprocess.run(
            [sys.executable, str(runner_script), str(trial_dir), str(custom_root), str(process_started)],
            check=False,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        assert proc.returncode == 0, (
            f"fresh cold trial {idx} failed rc={proc.returncode}\n"
            f"stdout={proc.stdout}\nstderr={proc.stderr}"
        )
        marker_lines = [
            ln for ln in proc.stdout.splitlines() if ln.startswith("FRESH_COLD_JSON:")
        ]
        assert marker_lines, proc.stdout
        rows.append(json.loads(marker_lines[-1].removeprefix("FRESH_COLD_JSON:")))

    summary = {
        "trials": trials,
        "spawn_to_result_p50_s": round(statistics.median(r["spawn_to_result_s"] for r in rows), 3),
        "backend_boot_p50_s": round(statistics.median(r["backend_boot_s"] for r in rows), 3),
        "backend_boot_max_s": max(r["backend_boot_s"] for r in rows),
        "model_load_p50_s": round(statistics.median(r["model_load_s"] for r in rows), 3),
        "model_load_max_s": max(r["model_load_s"] for r in rows),
        "worker_start_p50_s": round(statistics.median(r["worker_start_s"] for r in rows), 3),
        "worker_start_max_s": max(r["worker_start_s"] for r in rows),
        "first_valid_result_p50_s": round(statistics.median(r["first_valid_result_s"] for r in rows), 3),
        "first_valid_result_max_s": max(r["first_valid_result_s"] for r in rows),
        "end_to_end_cold_p50_s": round(statistics.median(r["end_to_end_cold_s"] for r in rows), 3),
        "end_to_end_cold_max_s": max(r["end_to_end_cold_s"] for r in rows),
        "samples": rows,
    }
    print("\n=== TRUE FRESH-BACKEND SUBPROCESS COLD START BENCHMARK ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
