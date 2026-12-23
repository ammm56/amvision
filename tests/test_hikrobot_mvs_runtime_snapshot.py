"""通过真实 Snapshot 执行图检验海康常连接，厂商绑定由内存设备模拟。"""

import json
from collections import Counter
from threading import Event
from types import SimpleNamespace

import pytest

from backend.contracts.workflows import workflow_graph as graph
from backend.service.application.workflows.host_operations.io.image.image_preview import CORE_NODE_SPEC as view
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.service.application.errors import (
    OperationCancelledError,
    ServiceConfigurationError,
)
from backend.service.application.runtime.resource_scope import (
    get_or_create_workflow_resource_scope,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeRuntimeRegistry,
)
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from backend.service.application.workflows.service_runtime.worker_resources import (
    WorkflowWorkerIdentity,
)
from backend.service.application.workflows.snapshot_execution import (
    SnapshotExecutionService,
    WorkflowSnapshotExecutionRequest,
)
from tests.hikrobot_mvs_package import Handlers, MvsSdk
from tests.test_hikrobot_mvs_nodes import (
    DEFINITIONS,
    ROOT,
    SERIAL,
    FakeCamera,
)


class SnapshotWorker:
    """一个正式 Worker 的运行上下文，跨请求复用服务，记录最近一次作用域。"""

    def __init__(
        self, camera: FakeCamera, kind: str, generation: int, close_node: bool
    ):
        """加载指定样例，更换设备身份并启用常连接。模拟绑定仅注入节点处理器。"""
        self.camera = camera
        self.context = WorkflowServiceNodeRuntimeContext(
            session_factory=None,
            dataset_storage=None,
            worker_identity=WorkflowWorkerIdentity(
                "runtime", "revision", generation, "snapshot", f"worker-{generation}"
            ),
        )
        self.cancel = Event()
        self.handler = Handlers(lambda: MvsSdk(camera.binding))
        self.last_scope = None
        self.runs = 0
        self.fault = ""
        self.kind = kind
        manifest, _ = LocalNodePackLoader(ROOT).validate_node_pack_directory(
            ROOT / "hikrobot_mvs_nodes"
        )
        registry = WorkflowNodeRuntimeRegistry()
        registry.register_python_callable(view.node_definition, view.handler)
        for definition in DEFINITIONS.values():
            registry.register_python_callable(definition, self.execute_node)
        self.service = SnapshotExecutionService(
            dataset_storage=None,
            runtime_context=self.context,
            node_catalog_registry=SimpleNamespace(
                get_node_pack_manifests=lambda: [manifest]
            ),
            runtime_registry=registry,
            node_cancellation_event=self.cancel,
        )
        path = (
            ROOT.parent
            / "docs"
            / "examples"
            / "workflows"
            / f"hikrobot_mvs_{kind}.workflow.json"
        )
        data = json.loads(path.read_text(encoding="utf-8"))
        if not close_node:
            # 模拟用户省略关闭节点的合法全图，保留三拍及所有图像输出。
            template_data = data["template"]
            for field, key in (
                ("nodes", "node_id"),
                ("edges", "target_node_id"),
                ("template_outputs", "source_node_id"),
            ):
                template_data[field] = [
                    item for item in template_data[field] if item[key] != "close"
                ]
            data["application"]["bindings"] = [
                item
                for item in data["application"]["bindings"]
                if item["binding_id"] != "closed"
            ]
        app = graph.FlowApplication.model_validate(data["application"])
        template = graph.WorkflowGraphTemplate.model_validate(data["template"])
        for node in template.nodes:
            if "serial_number" in node.parameters:
                node.parameters.update(serial_number=SERIAL, connection_scope="runtime")
            elif node.node_id == "roi":
                # 修改真实配置，确保没有执行 close-device 的路径也会恢复。
                node.parameters.update(
                    roi_mode="rect", width=6, height=4, offset_x=6, offset_y=4
                )
        graph.validate_workflow_graph_template(
            template=template, node_definitions=registry.list_node_definitions()
        )
        graph.validate_flow_application_bindings(template=template, application=app)
        # 仅跳过对象存储。图裁剪、节点分发和 finally 中的资源回收都由正式服务执行。
        self.service._validated_snapshots[("test", kind, kind)] = (app, template)
        self.application_id = app.application_id

    def execute_node(self, request):
        """核对节点获得的正式上下文，在前灯帧完成后注入下游失败或取消。"""
        assert request.runtime_context is self.context
        self.last_scope = get_or_create_workflow_resource_scope(
            request.execution_metadata
        )
        if request.node_id == "shot_side" and self.fault == "downstream":
            raise ServiceConfigurationError("模拟侧灯控制失败")
        result = self.handler(request)
        if request.node_id == "shot_front" and self.fault == "cancel":
            self.cancel.set()
        return result

    def invoke(self, target: str | None = None):
        """发起全图或目标节点执行，并核实每次 Run 都获得并释放自己的作用域。"""
        self.runs += 1
        previous = self.last_scope
        result = self.service.execute(
            WorkflowSnapshotExecutionRequest(
                project_id="test",
                application_id=self.application_id,
                application_snapshot_object_key=self.kind,
                template_snapshot_object_key=self.kind,
                execution_metadata={
                    "workflow_run_id": f"run-{self.runs}",
                    "workflow_runtime_id": "runtime",
                },
                target_node_id=target,
            )
        )
        assert self.last_scope is not previous
        self.check_returned()
        return result

    def check_returned(self):
        """检查本次会话退出时的清理结果和相机配置。"""
        assert self.last_scope.closed
        assert not self.last_scope.close_errors
        assert not self.context.process_resource_scope.closed
        assert self.camera.values == self.camera.initial


@pytest.fixture
def worker_factory(tmp_path, monkeypatch):
    """隔离共享状态文件，各代 Worker 使用同一相机以检验互斥和停止后的再次接管。"""
    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path))
    camera = FakeCamera()
    camera.MV_CC_IsDeviceConnected = lambda: True
    workers = []

    def build(kind="single", *, close_node=True):
        """使用新的进程资源作用域，显式区分启动代次和实例。"""
        worker = SnapshotWorker(camera, kind, len(workers) + 1, close_node)
        workers.append(worker)
        return worker

    yield build
    for worker in reversed(workers):
        assert worker.context.close() == ()


def check_lifecycle(camera: FakeCamera, *, opens: int, shots: int, closes: int):
    """验证设备打开、逐拍借帧与回收、进程退出三套计数分别守恒。"""
    counts = Counter(camera.events)
    for key in ("init", "enum", "create", "open"):
        assert counts[key] == opens, key
    for key in ("start", "clear", "trigger", "free", "stop"):
        assert counts[key] == shots, key
    for key in ("close", "destroy", "finalize"):
        assert counts[key] == closes, key


def test_one_thousand_snapshot_runs_share_one_camera(worker_factory):
    """单拍图连续执行，每拍得到新的逻辑代次，没有重复枚举、打开或提前销毁。"""
    worker = worker_factory()
    generations = set()
    for _ in range(1000):
        result = worker.invoke()
        generations.add(
            result.node_records[0].outputs["summary"]["value"]["generation"]
        )
    assert len(generations) == 1000
    check_lifecycle(worker.camera, opens=1, shots=1000, closes=0)
    assert worker.context.close() == ()
    assert worker.context.close() == ()
    check_lifecycle(worker.camera, opens=1, shots=1000, closes=1)


def test_partial_graph_returns_the_lease_and_next_generation_reopens(worker_factory):
    """只执行配置或前灯拍摄时没有关闭节点，作用域仍负责恢复相机并归还使用权。"""
    worker = worker_factory("three_exposures")
    worker.invoke("roi")
    check_lifecycle(worker.camera, opens=1, shots=0, closes=0)
    worker.invoke("shot_front")
    check_lifecycle(worker.camera, opens=1, shots=1, closes=0)
    worker.invoke()
    worker.invoke()
    check_lifecycle(worker.camera, opens=1, shots=7, closes=0)
    assert worker.context.close() == ()
    restarted = worker_factory("three_exposures")
    restarted.invoke()
    check_lifecycle(worker.camera, opens=2, shots=10, closes=1)
    assert restarted.context.close() == ()
    check_lifecycle(worker.camera, opens=2, shots=10, closes=2)


def test_three_exposures_without_close_node(worker_factory):
    """完整三拍图没有显式关闭节点时，每次仍恢复配置并释放使用权。"""
    worker = worker_factory("three_exposures", close_node=False)
    for _ in range(2):
        run = worker.invoke()
        assert "closed" not in run.outputs
    assert [shot["ExposureTime"] for shot in worker.camera.shots] == [
        800,
        2500,
        500,
    ] * 2
    assert all(shot["Width"] == 6 for shot in worker.camera.shots)
    check_lifecycle(worker.camera, opens=1, shots=6, closes=0)


@pytest.mark.parametrize("fault", ["downstream", "cancel"])
def test_aborted_snapshot_releases_camera_without_replaying_shot(worker_factory, fault):
    """第一拍已归还缓冲后中止其余拍摄，下次 Run 从头取得新会话。"""
    worker = worker_factory("three_exposures")
    worker.fault = fault
    error_type = (
        OperationCancelledError if fault == "cancel" else ServiceConfigurationError
    )
    with pytest.raises(error_type):
        worker.invoke()
    worker.check_returned()
    check_lifecycle(worker.camera, opens=1, shots=1, closes=0)
    worker.fault = ""
    worker.cancel.clear()
    worker.invoke()
    check_lifecycle(worker.camera, opens=1, shots=4, closes=0)
