"""将本次运行、项目和控制预算绑定到 SDK 三维接口。"""

import json
from dataclasses import fields
from hashlib import sha256
from pathlib import Path

from amvar_node_sdk.cloud import (
    CloudAccess,
    CloudAssets,
    CloudFiles,
    CloudRuntime,
    ResourceScope,
)
from amvar_node_sdk.cloud.contracts.metrology import Identifier
from amvar_node_sdk.cloud.contracts.point_cloud import canonical_cloud_json
from amvar_node_sdk.errors import WorkflowInputError
from amvar_node_sdk.file_payloads import object_key_belongs_to_project
from pydantic import TypeAdapter

from backend.service.application.runtime.resource_scope import (
    get_or_create_workflow_resource_scope,
)
from .documents.measurement_resources import MeasurementResourceService
from .point_cloud.runtime import get_cloud_runtime
from .execution.execution_control import resource_execution_check


class _CloudValidator:
    """按 SDK 的原始模型验证复杂联合类型，避免逐字段解释大量嵌套引用。"""

    def __init__(self, model):
        self.model = model

    def validate(self, value):
        """用严格 JSON 模式接受数组，禁止把字符串转换为数值。"""
        self.model.model_validate_json(json.dumps(value, allow_nan=False), strict=True)


def cloud_validators(schemas):
    """仅在包内声明与 SDK 契约完全一致时使用已编译的模型校验器。"""
    from amvar_node_sdk.cloud.contracts.geometry3d_observations import Features3d, Pose3d
    from amvar_node_sdk.cloud.contracts.point_cloud_runtime import CloudReference
    from amvar_node_sdk.cloud.contracts.measurement3d_evidence import (
        MeasurementEvidence3d,
    )

    validators = dict(schemas)
    for key, model in (
        ("point-cloud-ref.v1", CloudReference),
        ("pose3d.v1", Pose3d),
        ("features3d.v1", Features3d),
        ("measurement-evidence3d.v1", MeasurementEvidence3d),
    ):
        if key in schemas and schemas[key].schema == model.model_json_schema():
            validators[key] = _CloudValidator(model)
    return validators


def bind_cloud(request, control, inputs, parameters, invocation_id, capabilities):
    """只向声明三维处理能力的包提供本次调用所需的操作。"""
    context = request.runtime_context
    if context is None or context.point_cloud_policy is None:
        raise ValueError("运行环境没有三维量测策略")
    policy = context.point_cloud_policy
    metadata = request.execution_metadata
    project = TypeAdapter(Identifier).validate_python(metadata.get("project_id"))
    run_id = TypeAdapter(Identifier).validate_python(metadata.get("workflow_run_id"))
    check = control.checkpoint
    # 延迟投影可能在后续节点分块读取，按当前消费节点及同一运行检查时限。
    resource_check = resource_execution_check(request)
    scope = get_or_create_workflow_resource_scope(metadata)
    runtime = get_cloud_runtime(scope, run_id=run_id, policy=policy.io)
    store = metadata.get("dataset_storage", context.dataset_storage)
    assets = MeasurementResourceService(store, cloud_policy=policy.assets())
    identity = sha256(
        canonical_cloud_json((project, run_id, request.node_id, invocation_id))
    ).hexdigest()

    def guard(callback):
        """回调不能在节点退出后继续申请资源。"""

        def invoke(*args, **kwargs):
            check()
            return callback(*args, **kwargs)

        return invoke

    def file_method(method):
        """校验同项目路径后交给原存储层检查文件身份。"""

        def operate(key, **options):
            check()
            if not object_key_belongs_to_project(object_key=key, project_id=project):
                raise ValueError("文件不属于本次运行项目")
            return method(key, **options)

        return operate

    def write(**options):
        """只接受由宿主和节点分别计算且完全相同的输出身份。"""
        check()
        if (
            "cloud.export" not in capabilities
            or options["object_prefix"]
            != f"projects/{project}/workflow-exports/{identity}"
            or options["max_bytes"] > policy.max_export_bytes
        ):
            raise ValueError("点云导出超出当前调用范围")
        return store.write_immutable_stream(**options)

    def read(ref, *, project_id):
        check()
        if project_id != project:
            raise ValueError("量测资源不属于当前项目")
        return assets.read(ref, project_id=project)

    def save(**options):
        check()
        if (
            "cloud.save" not in capabilities
            or options.get("project_id") != project
            or options.get("write_identity") != identity
        ):
            raise ValueError("量测资源写入身份无效")
        options["policy"] = policy.assets()
        options["cancel"] = check
        return assets.save_cloud(**options)

    def handoff(port):
        """本地数组需核对触发交接与输入端口，禁止借用任意句柄。"""
        from .point_cloud.trigger_input import (
            require_profile_handoff,
            require_raster_handoff,
        )

        check()
        verify = {
            "profiles": require_profile_handoff,
            "raster": require_raster_handoff,
        }[port]
        payload = verify(metadata, request.input_values[port])
        reader = context.local_buffer_reader
        if reader is None:
            raise ValueError("同机数组缺少只读缓冲区")
        return payload, guard(
            lambda: reader.acquire_buffer_ref_view(payload.buffer_ref)
        )

    def prepare(cloud):
        from .point_cloud.detail_index import prepare_index

        check()
        return prepare_index(
            runtime,
            cloud,
            service=assets,
            project_id=project,
            policy=policy,
            cancel=check,
        )

    def inspect_image(pixels):
        from backend.nodes.runtime_support import (
            register_image_matrix,
            require_execution_image_registry,
        )

        check()
        sink = metadata.get("_editor_preview_image_sink")
        if not callable(sink) or not metadata.get("_preview_execution"):
            raise ValueError("图像概览仅限编辑器检查")
        image = register_image_matrix(request, image_matrix=pixels)
        try:
            return sink(request, image_payload=image)
        finally:
            require_execution_image_registry(request).release(image["image_handle"])

    def display(kind, body):
        check()
        capture.node_display(request, kind, body)

    capture = metadata.get("_runtime_preview_capture")
    preview = (
        "cloud.preview" in capabilities
        and metadata.get("_preview_target_node_id") == request.node_id
        and capture is not None
    )
    scratch = Path(store.root_dir) / ".tmp" / "cloud"
    scratch.mkdir(parents=True, exist_ok=True)
    files = CloudFiles(
        scratch,
        file_method(store.stat_object),
        file_method(store.open_read_snapshot),
        write,
    )
    cloud = {}
    for item in fields(CloudRuntime):
        value = getattr(runtime, item.name)
        cloud[item.name] = guard(value) if callable(value) else value
    storage = runtime.storage_scope
    cloud["storage_scope"] = ResourceScope(
        guard(lambda: storage.closed),
        guard(storage.register),
        guard(storage.get_or_create),
        guard(storage.owns),
        guard(storage.close_resource),
    )
    return CloudAccess(
        inputs,
        parameters,
        CloudRuntime(**cloud),
        policy,
        CloudAssets(files, read, guard(assets.version_key), save),
        project,
        resource_check,
        handoff,
        prepare,
        inspect_image,
        metadata.get("_input_display_options"),
        display if preview else None,
    )


def cloud_input_error(error):
    """只透出公开的点云文件错误码和受控编码枚举，避免回传路径、解析器原文。"""
    messages = {
        "workflow_input_point_cloud_format_mismatch": "点云文件编码与读取配置不一致",
        "workflow_input_point_cloud_limit_exceeded": "点云文件超过读取限额",
        "workflow_input_point_cloud_header_invalid": "点云文件头不合法",
        "workflow_input_point_cloud_data_invalid": "点云文件数据不完整或不合法",
    }
    code = (
        error.code
        if error.code in messages
        else "workflow_input_payload_schema_invalid"
    )
    encodings = {
        "ascii",
        "binary",
        "binary_little_endian",
        "binary_big_endian",
        "binary_compressed",
    }
    details = {
        k: v
        for k, v in (error.details or {}).items()
        if k in ("expected_encoding", "actual_encoding")
        and type(v) is str
        and v in encodings
    }
    return WorkflowInputError(
        messages.get(code, "三维节点输入无效"), code=code, details=details
    )
