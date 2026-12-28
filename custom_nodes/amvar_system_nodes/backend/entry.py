"""基于公开 Node SDK 声明参数、端口和受控操作。"""

from amvar_node_sdk.operations import bind_operations


OPERATIONS = {
    "custom.amvar.system.annotation.get": "system.annotation.get",
    "custom.amvar.system.annotation-publish.submit": "system.annotation-publish.submit",
    "custom.amvar.system.dataset-export.package": "system.dataset-export.package",
    "custom.amvar.system.dataset-export.submit": "system.dataset-export.submit",
    "custom.amvar.system.dataset-import.submit": "system.dataset-import.submit",
    "custom.amvar.system.dataset-version.get": "system.dataset-version.get",
    "custom.amvar.system.model-deployment.create": "system.model-deployment.create",
    "custom.amvar.system.model-deployment.health": "system.model-deployment.health",
    "custom.amvar.system.model-deployment.reset": "system.model-deployment.reset",
    "custom.amvar.system.model-deployment.start": "system.model-deployment.start",
    "custom.amvar.system.model-deployment.status": "system.model-deployment.status",
    "custom.amvar.system.model-deployment.stop": "system.model-deployment.stop",
    "custom.amvar.system.model-deployment.warmup": "system.model-deployment.warmup",
    "custom.amvar.system.model-conversion.submit": "system.model-conversion.submit",
    "custom.amvar.system.model-recalibration.submit": "system.model-recalibration.submit",
    "custom.amvar.system.model-evaluation.package": "system.model-evaluation.package",
    "custom.amvar.system.model-evaluation.submit": "system.model-evaluation.submit",
    "custom.amvar.system.model-inference.submit": "system.model-inference.submit",
    "custom.amvar.system.model-training.submit": "system.model-training.submit",
    "custom.amvar.system.model-validation-session.create": "system.model-validation-session.create",
    "custom.amvar.system.task.get": "system.task.get",
    "custom.amvar.system.task.result": "system.task.result",
    "custom.amvar.system.task.wait": "system.task.wait",
    "custom.amvar.system.workflow.invoke": "system.workflow.invoke"
}


def register(context):
    """登记本包的操作，权限和资源由宿主管理。"""
    bind_operations(context, OPERATIONS)
