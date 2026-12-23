"""构造只安装官方业务包和界面包的最小测试目录。"""

from pathlib import Path
from shutil import copytree, ignore_patterns


def official_packages(tmp_path: Path) -> Path:
    """使用真实入口和目录文件，避免依赖开发机当前的节点安装状态。"""
    root = tmp_path / "custom_nodes"
    for name in ("amvar_ui_nodes", "amvar_system_nodes"):
        source = Path(__file__).resolve().parents[1] / "custom_nodes" / name
        if not (root / name).exists():
            copytree(source, root / name, ignore=ignore_patterns("__pycache__"))
    return root


def execute_snapshot(service, *, project_id, application, template, input_bindings, timeout_seconds=30):
    """用正式快照测试系统操作，图预览不具备系统调用权限。"""
    from backend.service.application.workflows.execution_cleanup import (
        WORKFLOW_EXECUTION_TIMEOUT_SECONDS_KEY,
    )
    from backend.service.application.workflows.snapshot_execution import (
        SnapshotExecutionService,
        WorkflowSnapshotExecutionRequest,
    )

    storage = service.dataset_storage
    storage.write_json("test/application.json", application.model_dump(mode="json"))
    storage.write_json("test/template.json", template.model_dump(mode="json"))
    executor = SnapshotExecutionService(
        dataset_storage=storage,
        node_catalog_registry=service.node_catalog_registry,
        runtime_registry=service.workflow_node_runtime_registry,
        runtime_context=service.workflow_service_node_runtime_context,
    )
    return executor.execute(WorkflowSnapshotExecutionRequest(
        project_id=project_id,
        application_id=application.application_id,
        application_snapshot_object_key="test/application.json",
        template_snapshot_object_key="test/template.json",
        input_bindings=input_bindings,
        execution_metadata={WORKFLOW_EXECUTION_TIMEOUT_SECONDS_KEY: timeout_seconds, "created_by": "tester"},
    ))
