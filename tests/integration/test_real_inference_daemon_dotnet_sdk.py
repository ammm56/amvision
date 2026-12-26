"""真实 backend-service + 真实 inference-daemon 子进程 + ONNX 部署 + .NET net472 SDK 全链路验收。

全程不调用任何人工 monitor.refresh()，完整覆盖：
1. 独立 inference-daemon 启动前自动报告 503 inference_unavailable；
2. 拉起真实 python -m backend.inference_daemon.main 子进程，启动两套 ONNX CPU 分类部署并停用其一，
   验证自动就绪 200 及 .NET net472 SDK 真实图像推理结果；
3. 强杀 inference-daemon 进程树，核验旧部署子进程无残留、自动过期为 503 inference_unavailable，
   且故障期间同步调用返回明确失败终态；
4. 重新拉起新 PID 的 inference-daemon，核验 DeploymentRuntimeReconciler 自动恢复 running 部署（无重复实例）
   且保持 stopped 部署停机，.NET SDK 再次执行真实推理输出一致；
5. 手动停启部署自动反映为 503 deployment_not_running 与 200 ready=True，最后干净退出 0 残留子进程。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

import httpx
import psutil
import pytest

from backend.contracts.deployments.model_package import ImportOptions, PortableBuild
from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    FlowApplicationBinding,
    FlowTemplateReference,
    WorkflowGraphInput,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
)
from backend.service.application.deployments.transfer_service import (
    ModelDeploymentTransferService,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    build_default_runtime_configuration,
    serialize_deployment_runtime_configuration,
)
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)
from backend.service.infrastructure.object_store.model_package_archive import (
    write_package,
)
from tests.api_test_support import build_test_headers, build_valid_test_png_bytes
from tests.test_model_deployment_package_archive import sample_package
from tests.test_workflow_startup_baseline_and_cropping import (
    _build_tiny_classification_onnx,
)
from tests.test_workflow_trigger_binary_contract import _build_dotnet_probe


def _free_port() -> int:
    """申请一个本机临时回环端口。"""

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _terminate_tree(proc: subprocess.Popen[str], *, force: bool = False) -> None:
    """终止子进程及其派生进程树，避免 Windows 测试残留孤儿模型进程。"""

    if proc.poll() is not None:
        return
    try:
        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)
    except psutil.Error:
        children = []
    if force:
        proc.kill()
        for child in children:
            try:
                child.kill()
            except psutil.Error:
                pass
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    for child in children:
        try:
            child.wait(timeout=5)
        except (psutil.NoSuchProcess, psutil.TimeoutExpired):
            try:
                child.kill()
            except psutil.Error:
                pass


def _import_onnx_deployment(
    factory: SessionFactory,
    storage: LocalDatasetStorage,
    onnx_file: Path,
    *,
    deployment_id: str,
    build_id: str,
    idempotency_key: str,
) -> None:
    """离线导入一份真实 ONNXRuntime CPU 分类模型部署。"""

    onnx_bytes = onnx_file.read_bytes()
    transfer = ModelDeploymentTransferService(factory, storage)
    pkg = sample_package()
    pkg.model_build = PortableBuild(
        model_build_id=build_id,
        build_format="onnx",
        runtime_backend="onnxruntime",
        runtime_precision="fp32",
    )
    pkg.deployment.deployment_instance_id = deployment_id
    pkg.deployment.display_name = deployment_id
    pkg.deployment.runtime_backend = "onnxruntime"
    pkg.deployment.runtime_configuration = serialize_deployment_runtime_configuration(
        build_default_runtime_configuration(
            runtime_backend="onnxruntime", device_name="cpu"
        )
    )
    pkg.inference.input_size = {"width": 64, "height": 64}
    pkg.inference.checkpoint_file = None
    pkg.files[0].owner = "build"
    pkg.files[0].path = "model.onnx"
    pkg.files[0].logical_name = "model.onnx"
    pkg.files[0].file_type = "onnx"
    pkg.files[0].sha256 = hashlib.sha256(onnx_bytes).hexdigest()
    pkg.files[0].byte_size = len(onnx_bytes)
    op = transfer.create("project-1", "import")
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
            idempotency_key=idempotency_key,
        ),
    )
    transfer.run(op["operation_id"])
    assert transfer.get(op["operation_id"])["state"] == "completed"


def _run_service_probe(probe: Path, base_url: str) -> tuple[int, dict[str, object]]:
    """通过真实 .NET net472 SDK 查询 /api/v1/system/status。"""

    result = subprocess.run(
        [str(probe), "--service-status", base_url, "1"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    lines = [ln for ln in result.stdout.strip().splitlines() if ln.strip()]
    payload = json.loads(lines[-1]) if lines else {}
    return result.returncode, payload


def _wait_service_probe(
    probe: Path,
    base_url: str,
    *,
    expect_ready: bool,
    required_blocker: str | None = None,
    timeout_s: float = 35.0,
) -> dict[str, object]:
    """完全依赖后端自动周期采集等待 .NET SDK 观测到目标服务状态（零人工 refresh）。"""

    deadline = monotonic() + timeout_s
    last_payload: dict[str, object] = {}
    last_rc = -1
    while monotonic() < deadline:
        rc, payload = _run_service_probe(probe, base_url)
        last_rc, last_payload = rc, payload
        last_obj = payload.get("last") if isinstance(payload, dict) else None
        if isinstance(last_obj, dict):
            is_ready = last_obj.get("ready") is True
            blockers = [
                b.get("code")
                for b in last_obj.get("blockers", [])
                if isinstance(b, dict)
            ]
            if is_ready is expect_ready and (
                required_blocker is None or required_blocker in blockers
            ):
                return payload
        sleep(0.35)
    raise AssertionError(
        f"等待 .NET SDK service-status(ready={expect_ready}, blocker={required_blocker}) 超时: "
        f"rc={last_rc}, payload={last_payload}"
    )


def _run_workflow_status_probe(
    probe: Path, base_url: str, rid: str, token: str
) -> int:
    """通过真实 .NET net472 SDK 校验同步与异步运行实例/入口状态。"""

    with subprocess.Popen(
        [str(probe), "--workflow-status", base_url, rid, "ready"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as proc:
        proc.stdin.write(token + "\n")
        proc.stdin.close()
        _ = proc.stdout.read()
        return proc.wait(timeout=30)


def _run_dotnet_workflow_inference(
    probe: Path,
    tmp_path: Path,
    *,
    base_url: str,
    rid: str,
    token: str,
    image_path: Path,
    tag: str,
) -> dict[str, object]:
    """通过真实 .NET net472 SDK 上传图像发起同步工作流推理并读取结构化结果。"""

    cfg_path = tmp_path / f"dotnet_invoke_{tag}.json"
    out_path = tmp_path / f"dotnet_out_{tag}.json"
    cfg_path.write_text(
        json.dumps(
            {
                "mode": "runtime",
                "base_url": base_url.rstrip("/"),
                "runtime_id": rid,
                "image": str(image_path),
                "iterations": 1,
                "warmup": 0,
            }
        ),
        encoding="utf-8",
    )
    env = {**os.environ, "AMVISION_AUDIT_TOKEN": token}
    proc = subprocess.run(
        [str(probe), "--workflow-coexistence", str(cfg_path), str(out_path)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 0, (
        f"net472 workflow invoke failed rc={proc.returncode}\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["samples"], report
    return report["samples"][0]


def _publish_and_start(http, api_base, headers, tpl, flow_app):
    """按正式流程保存、发布并启动测试应用。"""
    r_tpl = http.put(
        f"{api_base}/api/v1/workflows/projects/project-1/templates/{tpl.template_id}/versions/{tpl.template_version}",
        json={"template": tpl.model_dump(mode="json")},
        headers=headers,
    )
    assert r_tpl.status_code in (200, 201), r_tpl.text
    r_app = http.put(
        f"{api_base}/api/v1/workflows/projects/project-1/applications/{flow_app.application_id}",
        json={"application": flow_app.model_dump(mode="json")},
        headers=headers,
    )
    assert r_app.status_code in (200, 201), r_app.text
    draft_resp = http.get(
        f"{api_base}/api/v1/workflows/projects/project-1/applications/{flow_app.application_id}",
        headers=headers,
    )
    assert draft_resp.status_code == 200, draft_resp.text
    pub = http.post(
        f"{api_base}/api/v1/workflows/projects/project-1/applications/{flow_app.application_id}/versions",
        json={
            "expected_draft_fingerprint": draft_resp.json()["draft_fingerprint"],
            "release_notes": "real-daemon-v1",
        },
        headers=headers,
    )
    assert pub.status_code == 201, pub.text
    version_id = pub.json()["workflow_app_version_id"]
    created = http.post(
        f"{api_base}/api/v1/workflows/app-runtimes",
        json={
            "project_id": "project-1",
            "workflow_app_version_id": version_id,
            "display_name": "真实Daemon联调实例",
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    rid = created.json()["workflow_runtime_id"]
    assert (
        http.post(
            f"{api_base}/api/v1/workflows/app-runtimes/{rid}/start",
            headers=headers,
        ).status_code
        == 200
    )
    return rid


@pytest.mark.skipif(os.name != "nt", reason="真实 inference-daemon + net472 SDK 验收在 Windows 执行")
def test_real_inference_daemon_and_dotnet_net472_sdk_full_lifecycle(
    tmp_path: Path,
) -> None:
    """真实 backend-service + 真实 inference-daemon 子进程 + 两套 ONNX 部署 + .NET net472 SDK 全自动生命周期验证。"""

    probe = _build_dotnet_probe()
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}/"
    api_base = f"http://127.0.0.1:{port}"

    runtime_root = (tmp_path / "runtime").resolve()
    db_path = runtime_root / "daemon-e2e.db"
    storage_root = (tmp_path / "storage").resolve()
    queue_root = runtime_root / "queue"
    buffers_root = runtime_root / "buffers"
    minimal_custom_nodes = (tmp_path / "custom_nodes").resolve()
    shutil.copytree(
        Path("custom_nodes/hello_world_nodes"),
        minimal_custom_nodes / "hello_world_nodes",
    )
    shutil.copytree(
        Path("custom_nodes/amvar_system_nodes"),
        minimal_custom_nodes / "amvar_system_nodes",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    runtime_root.mkdir(parents=True, exist_ok=True)
    storage_root.mkdir(parents=True, exist_ok=True)
    queue_root.mkdir(parents=True, exist_ok=True)
    buffers_root.mkdir(parents=True, exist_ok=True)

    sqlite_url = f"sqlite:///{db_path.as_posix()}"
    service_id = f"daemon-e2e-{port}-{os.getpid()}"
    env = {
        **os.environ,
        "AMVISION_DATABASE__URL": sqlite_url,
        "AMVISION_DATASET_STORAGE__ROOT_DIR": str(storage_root),
        "AMVISION_QUEUE__ROOT_DIR": str(queue_root),
        "AMVISION_CUSTOM_NODES__ROOT_DIR": str(minimal_custom_nodes),
        "AMVISION_LOCAL_MEMORY__ROOT_DIR": str(buffers_root),
        "AMVISION_LOCAL_BUFFER_BROKER__ENABLED": "true",
        "AMVISION_INFERENCE_DAEMON__RUNTIME_OWNER": "daemon",
        "AMVISION_INFERENCE_DAEMON__SERVICE_ID": service_id,
        "AMVISION_ASYNC_INFERENCE_GATEWAY__SERVICE_ID": service_id,
        "AMVISION_DEPLOYMENT_RUNTIME_RECONCILER__ENABLED": "true",
    }

    fixture_png = tmp_path / "probe_input.png"
    fixture_png.write_bytes(build_valid_test_png_bytes())
    headers = build_test_headers(
        scopes="workflows:read,workflows:write,models:read,models:write"
    )
    bearer_token = headers["Authorization"].removeprefix("Bearer ").strip()

    svc_log = (tmp_path / "backend-service.log").open("w", encoding="utf-8")
    daemon1_log = (tmp_path / "inference-daemon-1.log").open("w", encoding="utf-8")
    daemon2_log = (tmp_path / "inference-daemon-2.log").open("w", encoding="utf-8")
    svc_proc: subprocess.Popen[str] | None = None
    daemon1_proc: subprocess.Popen[str] | None = None
    daemon2_proc: subprocess.Popen[str] | None = None

    try:
        # 1) 启动真实 backend-service (uvicorn)，由其正式 bootstrap 初始化数据库与默认项目/鉴权
        svc_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.service.api.app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--ws-per-message-deflate",
                "false",
            ],
            env=env,
            stdout=svc_log,
            stderr=subprocess.STDOUT,
            text=True,
        )

        # 等待 HTTP 控制面完成 recovery-complete 且业务接口可响应
        deadline = monotonic() + 45.0
        with httpx.Client(timeout=15.0) as http:
            while monotonic() < deadline:
                assert svc_proc.poll() is None, (
                    f"backend-service 提前退出: {(tmp_path / 'backend-service.log').read_text(encoding='utf-8', errors='replace')}"
                )
                try:
                    resp = http.get(
                        f"{api_base}/api/v1/workflows/app-runtimes?project_id=project-1",
                        headers=headers,
                    )
                    if resp.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                sleep(0.3)
            else:
                raise AssertionError("backend-service 未在 45s 内就绪")

            # 在正式初始化后的独立数据库中导入两套轻量 ONNX CPU 分类部署（deployment-1 与 deployment-2）
            factory = SessionFactory(DatabaseSettings(url=sqlite_url))
            storage = LocalDatasetStorage(
                DatasetStorageSettings(root_dir=str(storage_root))
            )
            try:
                onnx_file = _build_tiny_classification_onnx(
                    tmp_path / "real_daemon_cls.onnx"
                )
                _import_onnx_deployment(
                    factory,
                    storage,
                    onnx_file,
                    deployment_id="deployment-1",
                    build_id="build-real-daemon-1",
                    idempotency_key="real-daemon-dep-1",
                )
                _import_onnx_deployment(
                    factory,
                    storage,
                    onnx_file,
                    deployment_id="deployment-2",
                    build_id="build-real-daemon-2",
                    idempotency_key="real-daemon-dep-2",
                )
            finally:
                factory.engine.dispose()

            # 阶段 A：inference-daemon 未启动 -> .NET net472 SDK 自动检测 503 inference_unavailable（零人工 refresh）
            _wait_service_probe(
                probe,
                base_url,
                expect_ready=False,
                required_blocker="inference_unavailable",
            )

            # 阶段 B：启动真实 inference-daemon #1，等待工作台首次恢复准入（workspace_ready=True）自动放行
            daemon1_proc = subprocess.Popen(
                [sys.executable, "-m", "backend.inference_daemon.main"],
                env=env,
                stdout=daemon1_log,
                stderr=subprocess.STDOUT,
                text=True,
            )
            daemon1_pid = daemon1_proc.pid

            admit_deadline = monotonic() + 45.0
            while monotonic() < admit_deadline:
                assert daemon1_proc.poll() is None, (
                    f"inference-daemon #1 提前退出: {(tmp_path / 'inference-daemon-1.log').read_text(encoding='utf-8', errors='replace')}"
                )
                st_startup = http.get(f"{api_base}/api/v1/system/startup")
                if (
                    st_startup.status_code == 200
                    and st_startup.json().get("workspace_ready") is True
                ):
                    break
                sleep(0.3)
            else:
                raise AssertionError(
                    "真实 inference-daemon #1 上线后工作台未在 45s 内开放写准入 (workspace_ready=True)"
                )

            # 创建并发布绑定 deployment-1 且支持 multipart 上传 request_image_ref 的真实工作流应用
            tpl = WorkflowGraphTemplate(
                template_id="tpl-real-daemon-cls",
                template_version="1.0.0",
                display_name="真实Daemon分类工作流",
                nodes=(
                    WorkflowGraphNode(
                        node_id="detect",
                        node_type_id="core.event.trigger",
                        parameters={"display_name": "detect"},
                    ),
                    WorkflowGraphNode(
                        node_id="count",
                        node_type_id="core.event.trigger",
                        parameters={"display_name": "count"},
                    ),
                    WorkflowGraphNode(
                        node_id="timer",
                        node_type_id="core.event.interval",
                        parameters={"interval_ms": 60000},
                    ),
                    WorkflowGraphNode(
                        node_id="call",
                        node_type_id="core.event.invoke",
                        parameters={
                            "display_name": "调用入口",
                            "target_node_id": "cls_infer",
                        },
                    ),
                    WorkflowGraphNode(
                        node_id="cls_infer",
                        node_type_id="core.model.classification",
                        parameters={
                            "deployment_instance_id": "deployment-1",
                            "top_k": 2,
                            "auto_start_process": False,
                        },
                    ),
                ),
                edges=(),
                template_inputs=(
                    WorkflowGraphInput(
                        input_id="request_image_ref",
                        display_name="待分类图像",
                        payload_type_id="image-ref.v1",
                        target_node_id="cls_infer",
                        target_port="image",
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
            flow_app = FlowApplication(
                application_id="app-real-daemon-cls",
                display_name="真实Daemon分类工作流",
                template_ref=FlowTemplateReference(
                    template_id=tpl.template_id,
                    template_version="1.0.0",
                    source_uri=f"templates/{tpl.template_id}/1.0.0.json",
                ),
                bindings=(
                    FlowApplicationBinding(
                        binding_id="request_image_ref",
                        direction="input",
                        template_port_id="request_image_ref",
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
            rid = _publish_and_start(http, api_base, headers, tpl, flow_app)

            # 启动 deployment-1 和 deployment-2，再显式停用 deployment-2
            dep1_started = False
            dep_deadline = monotonic() + 35.0
            while monotonic() < dep_deadline:
                assert daemon1_proc.poll() is None, (
                    f"inference-daemon #1 提前退出: {(tmp_path / 'inference-daemon-1.log').read_text(encoding='utf-8', errors='replace')}"
                )
                r1 = http.post(
                    f"{api_base}/api/v1/models/classification/deployment-instances/deployment-1/sync/start",
                    headers=headers,
                )
                if r1.status_code == 200:
                    dep1_started = True
                    break
                sleep(0.5)
            assert dep1_started, "deployment-1 未能在真实 inference-daemon #1 下启动"
            assert (
                http.post(
                    f"{api_base}/api/v1/models/classification/deployment-instances/deployment-2/sync/start",
                    headers=headers,
                ).status_code
                == 200
            )
            # 显式停止 deployment-2，核对 daemon 重启后不会误恢复已停机部署
            assert (
                http.post(
                    f"{api_base}/api/v1/models/classification/deployment-instances/deployment-2/sync/stop",
                    headers=headers,
                ).status_code
                == 200
            )

            # 无人工 refresh，自动收敛为 200 ready=True（.NET --service-status 与 --workflow-status 双验证）
            _wait_service_probe(probe, base_url, expect_ready=True, timeout_s=30.0)
            assert _run_workflow_status_probe(probe, base_url, rid, bearer_token) == 0

            # 通过真实 .NET net472 SDK 发起真实 ONNX 图像推理并记录基线输出
            sample_before = _run_dotnet_workflow_inference(
                probe,
                tmp_path,
                base_url=base_url,
                rid=rid,
                token=bearer_token,
                image_path=fixture_png,
                tag="before_kill",
            )
            assert sample_before["state"] == "succeeded", sample_before
            cats_before = sample_before["result"]["categories"]["items"]
            # 固定图像与微型分类模型的已知基准，避免两轮同时返回错误类别。
            assert cats_before[0]["class_name"] == "good", sample_before
            assert cats_before[0]["probability"] == pytest.approx(0.638221, abs=1e-4)

            # 仅结束守护进程，先验证部署自行退出，再在失败路径兜底清理。
            children = psutil.Process(daemon1_pid).children(recursive=True)
            assert children, "未发现真实部署子进程"
            daemon1_proc.kill()
            daemon1_proc.wait(timeout=15)
            try:
                _, remaining = psutil.wait_procs(children, timeout=15)
                assert not remaining, f"守护进程退出后仍有存活子进程: {remaining}"
            finally:
                for child in children:
                    if child.is_running():
                        try:
                            child.kill()
                        except psutil.NoSuchProcess:
                            pass
                psutil.wait_procs(children, timeout=5)

            _wait_service_probe(
                probe,
                base_url,
                expect_ready=False,
                required_blocker="inference_unavailable",
                timeout_s=20.0,
            )
            st_down = http.get(
                f"{api_base}/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                headers=headers,
            )
            assert st_down.status_code == 503 and st_down.json()["ready"] is False
            # 故障期间发起推理必须返回明确错误终态，不能挂死
            with fixture_png.open("rb") as fh:
                outage_resp = http.post(
                    f"{api_base}/api/v1/workflows/app-runtimes/{rid}/invoke/upload?response_mode=run",
                    files={"request_image_ref": ("probe.png", fh, "image/png")},
                    headers=headers,
                )
            assert (
                outage_resp.status_code in (409, 503)
                and outage_resp.json()["error"]["code"] in {
                    "resource_conflict", "inference_unavailable", "service_unavailable"
                }
            ) or (
                outage_resp.status_code == 200
                and outage_resp.json().get("state") == "failed"
            ), outage_resp.text

            # 阶段 D：重启真实 inference-daemon #2（全新 PID），自动恢复 deployment-1 且保持 deployment-2 停机
            daemon2_proc = subprocess.Popen(
                [sys.executable, "-m", "backend.inference_daemon.main"],
                env=env,
                stdout=daemon2_log,
                stderr=subprocess.STDOUT,
                text=True,
            )
            daemon2_pid = daemon2_proc.pid
            assert daemon2_pid != daemon1_pid

            _wait_service_probe(probe, base_url, expect_ready=True, timeout_s=45.0)
            assert _run_workflow_status_probe(probe, base_url, rid, bearer_token) == 0

            # 核对 deployment-1 自动恢复为 1 个健康实例，deployment-2 保持 stopped（未被误拉起）
            # 首个控制面 RPC 会识别 daemon 换代并丢弃旧 mmap 客户端句柄（retryable=True），重试一次即可连上新通道
            dep1_state = None
            dep_check_deadline = monotonic() + 10.0
            while monotonic() < dep_check_deadline:
                dep1_state = http.get(
                    f"{api_base}/api/v1/models/classification/deployment-instances/deployment-1/sync/status",
                    headers=headers,
                )
                if (
                    dep1_state.status_code == 200
                    and dep1_state.json().get("process_state") == "running"
                ):
                    break
                sleep(0.2)
            assert dep1_state is not None
            dep2_state = http.get(
                f"{api_base}/api/v1/models/classification/deployment-instances/deployment-2/sync/status",
                headers=headers,
            )
            assert (
                dep1_state.status_code == 200
                and dep1_state.json().get("process_state") == "running"
                and dep1_state.json().get("instance_count") == 1
            ), dep1_state.text
            assert (
                dep2_state.status_code == 200
                and dep2_state.json().get("process_state") == "stopped"
                and dep2_state.json().get("desired_state") == "stopped"
            ), dep2_state.text

            # 再次用真实 .NET net472 SDK 执行真实 ONNX 图像推理，验证新 run_id 与完全一致的分类输出
            sample_after = _run_dotnet_workflow_inference(
                probe,
                tmp_path,
                base_url=base_url,
                rid=rid,
                token=bearer_token,
                image_path=fixture_png,
                tag="after_restart",
            )
            assert sample_after["state"] == "succeeded", sample_after
            assert sample_after["run_id"] != sample_before["run_id"]
            assert sample_after["result"]["categories"]["items"][0]["class_name"] == (
                cats_before[0]["class_name"]
            )
            assert sample_after["result"]["categories"]["items"][0]["probability"] == pytest.approx(
                cats_before[0]["probability"], abs=1e-5
            )

            # 手动停止 deployment-1 -> 自动检测 503 model_dependency_unavailable -> 重启 deployment-1 -> 自动恢复 200 + 推理成功
            assert (
                http.post(
                    f"{api_base}/api/v1/models/classification/deployment-instances/deployment-1/sync/stop",
                    headers=headers,
                ).status_code
                == 200
            )
            _wait_service_probe(
                probe,
                base_url,
                expect_ready=False,
                required_blocker="model_dependency_unavailable",
                timeout_s=20.0,
            )
            # 从另一个正式应用控制同一部署，HTTP 和 SDK 必须看到同一个进程恢复。
            control = WorkflowGraphTemplate(
                template_id="tpl-daemon-control", template_version="1.0.0",
                display_name="部署通道控制",
                nodes=(
                    WorkflowGraphNode(node_id="call", node_type_id="core.event.invoke",
                                      parameters={"target_node_id": "start"}),
                    WorkflowGraphNode(
                        node_id="start", node_type_id="custom.amvar.system.model-deployment.start",
                        parameters={"deployment_instance_id": "deployment-1",
                                    "task_type": "classification", "runtime_mode": "sync"},
                    ),
                ),
                template_outputs=(WorkflowGraphOutput(
                    output_id="status", display_name="通道状态", payload_type_id="response-body.v1",
                    source_node_id="start", source_port="body",
                ),),
            )
            controller = FlowApplication(
                application_id="app-daemon-control", display_name="部署控制应用",
                template_ref=FlowTemplateReference(
                    template_id=control.template_id, template_version=control.template_version,
                    source_uri=f"templates/{control.template_id}/1.0.0.json",
                ),
                bindings=(FlowApplicationBinding(
                    binding_id="status", direction="output", template_port_id="status",
                    binding_kind="http-response",
                ),),
                metadata={"project_id": "project-1"},
            )
            control_id = _publish_and_start(http, api_base, headers, control, controller)
            control_url = f"{api_base}/api/v1/workflows/app-runtimes/{control_id}"
            invoked = http.post(f"{control_url}/invoke?response_mode=run", headers=headers, json={})
            assert invoked.status_code == 200, invoked.text
            assert "status" in invoked.json()["outputs"], invoked.text
            result = invoked.json()["outputs"]["status"]
            assert result["process_state"] == "running" and result["process_id"]
            assert http.post(f"{control_url}/stop", headers=headers).status_code == 200
            current = http.get(
                f"{api_base}/api/v1/models/classification/deployment-instances/deployment-1/sync/status",
                headers=headers,
            ).json()
            for key in ("process_id", "generation", "desired_state", "process_state"):
                assert current[key] == result[key], (key, current, result)
            _wait_service_probe(probe, base_url, expect_ready=True, timeout_s=30.0)
            sample_final = _run_dotnet_workflow_inference(
                probe,
                tmp_path,
                base_url=base_url,
                rid=rid,
                token=bearer_token,
                image_path=fixture_png,
                tag="after_dep_restart",
            )
            assert sample_final["state"] == "succeeded", sample_final
            final_top = sample_final["result"]["categories"]["items"][0]
            assert final_top["class_name"] == "good"
            assert final_top["probability"] == pytest.approx(0.638221, abs=1e-4)

            # 停止工作流运行实例，优雅停止 daemon #2 与 backend-service
            assert (
                http.post(
                    f"{api_base}/api/v1/workflows/app-runtimes/{rid}/stop",
                    headers=headers,
                ).status_code
                == 200
            )
    finally:
        for proc in (daemon2_proc, daemon1_proc, svc_proc):
            if proc is not None:
                _terminate_tree(proc, force=False)
        for fh in (svc_log, daemon1_log, daemon2_log):
            fh.close()
