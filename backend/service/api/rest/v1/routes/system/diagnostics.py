"""system diagnostics 路由和系统探测工具。"""

from __future__ import annotations

from concurrent.futures import Future
from copy import deepcopy
from datetime import UTC, datetime
from importlib import metadata, util
from pathlib import Path
from threading import Lock
from typing import Annotated
import json
import os
import platform as platform_module
import shutil
import socket
import subprocess
import sys

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.engine import make_url

from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.db import get_unit_of_work
from backend.service.api.rest.v1.routes.system.schemas import SystemDiagnosticsResponse
from backend.service.api.rest.v1.routes.system.services import (
    build_local_buffer_broker_health,
    require_backend_service_settings,
)
from backend.service.application.runtime.device_capabilities import cuda_disabled_or_driver_missing
from backend.service.application.unit_of_work import UnitOfWork
from backend.service.settings import BackendServiceSettings
from backend.workers.contracts import DEFAULT_WORKER_RUNTIME_ROOT
from backend.workers.health import read_backend_worker_health_summary


system_diagnostics_router = APIRouter()

AMVISION_LICENSE_NAME = "PolyForm Noncommercial License 1.0.0"
AMVISION_LICENSE_SPDX = "PolyForm-Noncommercial-1.0.0"
_DEPENDENCY_IMPORT_LOCK = Lock()
_CHECKED_IMPORT_NAMES = frozenset({"torch", "tensorrt"})
_DEVICE_DIAGNOSTICS_LOCK = Lock()
_DEVICE_DIAGNOSTICS_PENDING: Future[dict[str, object]] | None = None


@system_diagnostics_router.get("/diagnostics", response_model=SystemDiagnosticsResponse)
def get_system_diagnostics(
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("auth:read"))],
    unit_of_work: Annotated[UnitOfWork, Depends(get_unit_of_work)],
    probe_imports: bool = False,
    include_devices: bool = True,
) -> SystemDiagnosticsResponse:
    """返回设置页使用的只读系统诊断摘要。

    参数：
    - request：当前 HTTP 请求。
    - principal：具备 auth:read scope 的调用主体。
    - unit_of_work：当前请求级 Unit of Work，用于轻量数据库连通性检查。
    - probe_imports：显式检查服务解释器能否导入指定模型依赖。
    - include_devices：是否检查设备及运行时。省略时返回完整诊断。

    返回：
    - SystemDiagnosticsResponse：系统诊断摘要。
    """

    settings = require_backend_service_settings(request)
    return SystemDiagnosticsResponse(
        generated_at=datetime.now(UTC).isoformat(),
        request_id=request.state.request_id,
        about=_build_about_diagnostics(settings),
        system=_build_system_diagnostics(settings),
        python_runtime=_build_python_runtime_diagnostics(probe_imports=probe_imports),
        devices=build_device_diagnostics() if include_devices else {},
        services=_build_service_diagnostics(
            request=request,
            settings=settings,
            principal=principal,
            unit_of_work=unit_of_work,
        ),
    )


def _build_about_diagnostics(settings: BackendServiceSettings) -> dict[str, object]:
    """构造应用与构建信息摘要。

    参数：
    - settings：backend-service 当前配置。

    返回：
    - dict[str, object]：关于信息摘要。
    """

    return {
        "app_name": settings.app.app_name,
        "app_version": settings.app.app_version,
        "backend_version": settings.app.app_version,
        "git_commit": _read_first_env("AMVISION_GIT_COMMIT", "GIT_COMMIT")
        or _read_git_commit(),
        "build_time": _read_first_env("AMVISION_BUILD_TIME", "BUILD_TIME"),
        "license": AMVISION_LICENSE_NAME,
        "license_spdx": AMVISION_LICENSE_SPDX,
        # 公开许可标识不代表客户已取得商业授权。
        "license_documents": {
            "original": "LICENSE",
            "translation_zh_cn": "LICENSE.zh-CN",
            "notice": "NOTICE",
            "commercial": "COMMERCIAL_LICENSE.md",
        },
        "run_mode": _read_first_env("AMVISION_RUN_MODE", "AMVISION_PROFILE") or "local",
    }


def _build_system_diagnostics(settings: BackendServiceSettings) -> dict[str, object]:
    """构造操作系统、路径和资源摘要。

    参数：
    - settings：backend-service 当前配置。

    返回：
    - dict[str, object]：系统诊断摘要。
    """

    cwd = Path.cwd()
    data_root = _resolve_path("./data")
    object_store_root = _resolve_path(settings.dataset_storage.root_dir)
    queue_root = _resolve_path(settings.queue.root_dir)
    custom_nodes_root = _resolve_path(settings.custom_nodes.root_dir)
    local_buffer_root = _resolve_path(settings.local_memory.root_dir)
    return {
        "os": platform_module.platform(),
        "system": platform_module.system(),
        "release": platform_module.release(),
        "version": platform_module.version(),
        "machine": platform_module.machine(),
        "processor": platform_module.processor(),
        "hostname": socket.gethostname(),
        "cpu_count": os.cpu_count(),
        "memory": _build_memory_summary(),
        "disk": {
            "working_directory": _build_disk_summary(cwd),
            "data_root": _build_disk_summary(data_root),
            "object_store_root": _build_disk_summary(object_store_root),
        },
        "working_directory": str(cwd),
        "data_root_dir": str(data_root),
        "object_store_root_dir": str(object_store_root),
        "queue_root_dir": str(queue_root),
        "custom_nodes_root_dir": str(custom_nodes_root),
        "local_buffer_root_dir": str(local_buffer_root),
    }


def _build_python_runtime_diagnostics(*, probe_imports: bool = False) -> dict[str, object]:
    """构造 Python 运行时与关键依赖摘要。

    返回：
    - dict[str, object]：Python 运行时诊断摘要。
    """

    dependencies = [
        _build_dependency_status(package, module)
        for package, module in (
            ("fastapi", "fastapi"), ("pydantic", "pydantic"),
            ("sqlalchemy", "sqlalchemy"), ("opencv-python", "cv2"),
            ("numpy", "numpy"), ("torch", "torch"),
            ("onnxruntime", "onnxruntime"), ("openvino", "openvino"),
            ("tensorrt", "tensorrt"), ("pyzmq", "zmq"),
        )
    ]
    accelerator = _read_release_accelerator()
    for dependency in dependencies:
        if accelerator is not None and dependency["import_name"] in _CHECKED_IMPORT_NAMES:
            dependency["required"] = accelerator == "nvidia"
    if probe_imports:
        _check_runtime_imports(dependencies)

    return {
        "python_version": sys.version,
        "python_version_info": list(sys.version_info[:3]),
        "executable": sys.executable,
        "prefix": sys.prefix,
        "base_prefix": sys.base_prefix,
        "conda_env": os.environ.get("CONDA_DEFAULT_ENV"),
        "conda_prefix": os.environ.get("CONDA_PREFIX"),
        "virtual_env": os.environ.get("VIRTUAL_ENV"),
        "bundled_python": _is_bundled_python(sys.executable),
        "dependencies": dependencies,
    }


def _read_release_accelerator() -> str | None:
    """仅在当前发行目录具有唯一发布清单时读取其加速器类型。"""

    manifests = sorted((Path.cwd() / "manifests" / "release-profiles").glob("*.json"))
    if len(manifests) != 1:
        return None
    try:
        manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
        kind = manifest["accelerator"]["kind"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return kind if isinstance(kind, str) else None


def _check_runtime_imports(dependencies: list[dict[str, object]]) -> None:
    """用单独解释器检查固定依赖，防止原生库异常中断服务。"""

    candidates = [
        dependency for dependency in dependencies
        if dependency["import_name"] in _CHECKED_IMPORT_NAMES and dependency["installed"]
    ]
    if not _DEPENDENCY_IMPORT_LOCK.acquire(blocking=False):
        for dependency in candidates:
            dependency["import_status"] = "busy"
        return
    try:
        for dependency in candidates:
            _check_runtime_import(dependency)
    finally:
        _DEPENDENCY_IMPORT_LOCK.release()


def _check_runtime_import(dependency: dict[str, object]) -> None:
    """更新一条依赖的导入检查状态及可供排查的简短详情。"""

    module = dependency["import_name"]
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-c", f"import {module}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=20,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        dependency["import_status"] = "timeout"
    except OSError as error:
        dependency.update(import_status="failed", import_error=str(error)[:400])
    else:
        dependency["import_status"] = "passed" if result.returncode == 0 else "failed"
        if result.returncode != 0:
            lines = result.stderr.decode(errors="replace").strip().splitlines()
            dependency["import_error"] = lines[-1][:400] if lines else f"Exit code {result.returncode}"


def build_device_diagnostics() -> dict[str, object]:
    """合并同时进行的设备探测，每次返回独立摘要；完成后不保留缓存。

    返回：
    - dict[str, object]：当前这一轮设备诊断的独立副本。
    """

    global _DEVICE_DIAGNOSTICS_PENDING
    with _DEVICE_DIAGNOSTICS_LOCK:
        pending = _DEVICE_DIAGNOSTICS_PENDING
        owner = pending is None
        if pending is None:
            pending = Future()
            _DEVICE_DIAGNOSTICS_PENDING = pending
    if owner:
        try:
            pending.set_result(_collect_device_diagnostics())
        except BaseException as error:
            # 所有等待者得到同一轮失败；下一次刷新可以立即重试。
            pending.set_exception(error)
            raise
        finally:
            with _DEVICE_DIAGNOSTICS_LOCK:
                if _DEVICE_DIAGNOSTICS_PENDING is pending:
                    _DEVICE_DIAGNOSTICS_PENDING = None
    return deepcopy(pending.result())


def _collect_device_diagnostics() -> dict[str, object]:
    """实际探测主机、GPU 和推理运行时，不读取业务主体或项目数据。"""

    onnxruntime_summary = _build_onnxruntime_summary()
    tensorrt_summary = _build_dependency_status("tensorrt", "tensorrt")
    requires_nvidia = _read_release_accelerator() == "nvidia"
    if requires_nvidia:
        tensorrt_summary["required"] = True
    nvidia_smi_devices, nvidia_probe = _probe_nvidia_smi_devices()
    torch_cuda_devices, torch_probe = _probe_torch_cuda_devices()
    gpu_devices = nvidia_smi_devices or torch_cuda_devices
    gpu_probe_state = (
        "available" if gpu_devices
        else "not_detected" if "not_detected" in (nvidia_probe, torch_probe)
        else "failed" if "failed" in (nvidia_probe, torch_probe)
        else "not_probed"
    )
    return {
        "host": _build_host_summary(),
        "cpu": _build_cpu_summary(),
        "gpu": {
            "available": bool(gpu_devices),
            "devices": gpu_devices,
            "probe": _select_gpu_probe(nvidia_smi_devices, torch_cuda_devices),
            "probe_state": gpu_probe_state,
        },
        "cuda": {
            "available": bool(gpu_devices),
            "device_count": len(gpu_devices),
            "probe_state": torch_probe,
            **({"required": True} if requires_nvidia else {}),
            "cuda_path": os.environ.get("CUDA_PATH"),
            "toolkit_configured": bool(os.environ.get("CUDA_PATH")),
            "visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        },
        "openvino": _build_openvino_summary(),
        "tensorrt": tensorrt_summary,
        "onnxruntime": onnxruntime_summary,
        "npu_runtime": {
            "available": bool(
                util.find_spec("rknn")
                or util.find_spec("acl")
                or util.find_spec("onnxruntime_cann")
            ),
            "providers": [
                provider
                for provider in onnxruntime_summary.get("providers", [])
                if "NPU" in provider or "CANN" in provider
            ],
        },
    }


def _build_service_diagnostics(
    *,
    request: Request,
    settings: BackendServiceSettings,
    principal: AuthenticatedPrincipal,
    unit_of_work: UnitOfWork,
) -> dict[str, object]:
    """构造 backend-service 内部组件运行摘要。

    参数：
    - request：当前 HTTP 请求。
    - settings：backend-service 当前配置。
    - principal：当前调用主体。
    - unit_of_work：当前请求级 Unit of Work。

    返回：
    - dict[str, object]：服务组件运行摘要。
    """

    workflow_runtime_worker_manager = getattr(
        request.app.state, "workflow_runtime_worker_manager", None
    )
    trigger_source_supervisor = getattr(
        request.app.state, "trigger_source_supervisor", None
    )
    return {
        "backend_service": {
            "status": "ok",
            "app_name": settings.app.app_name,
            "app_version": settings.app.app_version,
            "request_id": request.state.request_id,
        },
        "database": _build_database_diagnostics(unit_of_work),
        "auth": {
            "mode": settings.auth.mode,
            "principal_id": principal.principal_id,
            "principal_type": principal.principal_type,
            "scopes": list(principal.scopes),
            "bearer_auth_enabled": settings.auth.bearer_auth_enabled(),
        },
        "backend_worker": _build_backend_worker_diagnostics(settings),
        "inference_daemon": _build_inference_daemon_summary(
            request=request,
            settings=settings,
        ),
        "local_message": _build_local_message_summary(
            request=request,
            settings=settings,
        ),
        "websocket": {
            "status": "configured",
            "query_token_enabled": settings.auth.websocket_query_token_enabled,
        },
        "zeromq": _build_zeromq_service_summary(trigger_source_supervisor),
        "local_buffer_broker": build_local_buffer_broker_health(request),
        "workflow_runtime_worker_manager": _build_workflow_runtime_manager_summary(
            workflow_runtime_worker_manager
        ),
        "trigger_source_supervisor": _build_trigger_source_supervisor_summary(
            trigger_source_supervisor
        ),
        "queue": {
            "root_dir": str(_resolve_path(settings.queue.root_dir)),
            "lease_timeout_seconds": settings.queue.lease_timeout_seconds,
            "completed_retention_seconds": settings.queue.completed_retention_seconds,
            "failed_retention_seconds": settings.queue.failed_retention_seconds,
            "file_operation_retry_timeout_seconds": (
                settings.queue.file_operation_retry_timeout_seconds
            ),
        },
        "object_store": {
            "kind": "local-filesystem",
            "root_dir": str(_resolve_path(settings.dataset_storage.root_dir)),
        },
        "database_url": _sanitize_database_url(settings.database.url),
    }


def _build_database_diagnostics(unit_of_work: UnitOfWork) -> dict[str, object]:
    """执行轻量数据库连通性检查。

    参数：
    - unit_of_work：当前请求级 Unit of Work。

    返回：
    - dict[str, object]：数据库连通性摘要。
    """

    try:
        health_value = unit_of_work.scalar(text("SELECT 1"))
    except Exception as error:  # pragma: no cover - 只在数据库异常时进入
        return {"status": "error", "database": "unreachable", "error": str(error)}
    return {"status": "ok", "database": "reachable", "scalar": health_value}


def _build_backend_worker_diagnostics(
    settings: BackendServiceSettings,
) -> dict[str, object]:
    """读取独立 backend-worker 的本地心跳摘要。

    参数：
    - settings：backend-service 当前配置。

    返回：
    - dict[str, object]：backend-worker 进程健康摘要。
    """

    return read_backend_worker_health_summary(
        worker_runtime_root_dir=_resolve_path(DEFAULT_WORKER_RUNTIME_ROOT)
    )


def _build_inference_daemon_summary(
    *,
    request: Request,
    settings: BackendServiceSettings,
) -> dict[str, object]:
    """通过短超时 ping 报告独立 inference daemon 的真实可达性。"""

    runtime_owner = settings.inference_daemon.runtime_owner
    summary: dict[str, object] = {
        "runtime_owner": runtime_owner,
        "service_id": settings.inference_daemon.service_id,
        "independent_process": runtime_owner == "daemon",
    }
    if runtime_owner != "daemon":
        return {**summary, "status": "embedded", "reachable": True}
    client = getattr(
        request.app.state,
        "detection_sync_deployment_process_supervisor",
        None,
    )
    ping = getattr(client, "ping", None)
    if not callable(ping):
        return {**summary, "status": "unavailable", "reachable": False}
    try:
        result = ping(timeout_seconds=1.0)
    except Exception as error:  # noqa: BLE001 - 诊断端点必须返回降级摘要
        return {
            **summary,
            "status": "unavailable",
            "reachable": False,
            "error_type": error.__class__.__name__,
        }
    reachable = bool(result.get("ready")) if isinstance(result, dict) else False
    response = {
        **summary,
        "status": "ok" if reachable else "unavailable",
        "reachable": reachable,
    }
    mailbox = result.get("mailbox") if isinstance(result, dict) else None
    if isinstance(mailbox, dict):
        response["mailbox"] = dict(mailbox)
    return response


def _build_local_message_summary(
    *,
    request: Request,
    settings: BackendServiceSettings,
) -> dict[str, object]:
    """汇总本进程拥有的 Trigger Mailbox 与 Training EventRing 健康状态。"""

    trigger_supervisor = getattr(
        request.app.state,
        "workflow_trigger_mailbox_supervisor",
        None,
    )
    if trigger_supervisor is None:
        trigger_summary: dict[str, object] = {
            "configured": False,
            "running": False,
        }
    else:
        try:
            trigger_status = trigger_supervisor.build_status()
        except Exception as error:  # noqa: BLE001 - 诊断端点必须可降级
            trigger_summary = {
                "configured": True,
                "running": False,
                "error_type": type(error).__name__,
            }
        else:
            trigger_summary = {
                "configured": True,
                **dict(trigger_status),
            }

    telemetry_receiver = getattr(
        request.app.state,
        "training_telemetry_receiver",
        None,
    )
    event_channels: list[dict[str, object]] = []
    if telemetry_receiver is not None:
        try:
            event_channels = [
                {
                    "channel_id": str(item.channel_id),
                    "owner_epoch": item.owner_epoch,
                    "session_id": str(item.session_id),
                    "closed": item.closed,
                    "published_sequence": item.published_sequence,
                    "dropped_total": item.dropped_total,
                    "reader_gap_total": item.reader_gap_total,
                }
                for item in telemetry_receiver.snapshot_health()
            ]
        except Exception as error:  # noqa: BLE001 - 诊断端点必须可降级
            telemetry_summary: dict[str, object] = {
                "configured": True,
                "running": False,
                "channel_count": 0,
                "channels": [],
                "error_type": type(error).__name__,
            }
        else:
            telemetry_summary = {
                "configured": True,
                "running": bool(telemetry_receiver.is_running),
                "channel_count": len(event_channels),
                "channels": event_channels,
            }
    else:
        telemetry_summary = {
            "configured": False,
            "running": False,
            "channel_count": 0,
            "channels": [],
        }

    return {
        "buffers_root": str(_resolve_path(settings.local_memory.root_dir)),
        "workflow_trigger_mailbox": trigger_summary,
        "training_telemetry_event": telemetry_summary,
        "inference_mailbox": {
            "enabled": settings.inference_daemon.mmap_mailbox.enabled,
            "health_source": "inference_daemon.mailbox",
        },
        "retained_queue_channels": [
            "workflow-runtime",
            "published-inference-gateway",
            "local-buffer-broker-control",
        ],
    }


def _build_zeromq_service_summary(
    trigger_source_supervisor: object,
) -> dict[str, object]:
    """构造 ZeroMQ 协议组件摘要。

    参数：
    - trigger_source_supervisor：当前 TriggerSourceSupervisor 实例或空值。

    返回：
    - dict[str, object]：ZeroMQ 可用性摘要。
    """

    adapters = getattr(trigger_source_supervisor, "adapters", {})
    adapter_keys = sorted(adapters.keys()) if isinstance(adapters, dict) else []
    dependency = _build_dependency_status("pyzmq", "zmq")
    dependency_installed = dependency["installed"] is True
    adapter_configured = "zeromq-topic" in adapter_keys
    if not dependency_installed:
        status = "missing"
    elif not adapter_configured:
        status = "not_configured"
    else:
        status = "available"
    return {
        "status": status,
        "available": dependency_installed and adapter_configured,
        "dependency": dependency,
        "adapter_configured": adapter_configured,
        "adapter_keys": adapter_keys,
    }


def _build_workflow_runtime_manager_summary(
    worker_manager: object,
) -> dict[str, object]:
    """构造 WorkflowRuntimeWorkerManager 摘要。

    参数：
    - worker_manager：当前 WorkflowRuntimeWorkerManager 实例或空值。

    返回：
    - dict[str, object]：worker manager 运行摘要。
    """

    monitor_thread = getattr(worker_manager, "_monitor_thread", None)
    handles = getattr(worker_manager, "_handles", {})
    return {
        "configured": worker_manager is not None,
        "monitor_running": bool(
            monitor_thread is not None and monitor_thread.is_alive()
        ),
        "runtime_count": len(handles) if isinstance(handles, dict) else None,
    }


def _build_trigger_source_supervisor_summary(supervisor: object) -> dict[str, object]:
    """构造 TriggerSourceSupervisor 摘要。

    参数：
    - supervisor：当前 TriggerSourceSupervisor 实例或空值。

    返回：
    - dict[str, object]：trigger source supervisor 摘要。
    """

    states = getattr(supervisor, "_states", {})
    adapters = getattr(supervisor, "adapters", {})
    return {
        "configured": supervisor is not None,
        "managed_count": len(states) if isinstance(states, dict) else None,
        "adapter_keys": sorted(adapters.keys()) if isinstance(adapters, dict) else [],
    }


def _build_dependency_status(package_name: str, import_name: str) -> dict[str, object]:
    """构造一个 Python 依赖的可用性摘要。

    参数：
    - package_name：Python distribution 名称。
    - import_name：顶层 import 名称。

    返回：
    - dict[str, object]：依赖安装与版本摘要。
    """

    installed = util.find_spec(import_name) is not None
    version: str | None = None
    error: str | None = None
    try:
        version = metadata.version(package_name)
    except metadata.PackageNotFoundError:
        if installed:
            version = None
    except Exception as exc:  # pragma: no cover - 依赖 metadata 异常时进入
        error = str(exc)
    return {
        "package_name": package_name,
        "import_name": import_name,
        "installed": installed,
        "version": version,
        "error": error,
    }


def _build_onnxruntime_summary() -> dict[str, object]:
    """读取 ONNX Runtime 安装状态和 provider 列表。

    返回：
    - dict[str, object]：ONNX Runtime 摘要。
    """

    summary = _build_dependency_status("onnxruntime", "onnxruntime")
    providers: list[str] = []
    if summary["installed"]:
        try:
            import onnxruntime

            providers = list(onnxruntime.get_available_providers())
        except Exception as error:  # pragma: no cover - 运行时库加载异常时进入
            summary["error"] = str(error)
    summary["providers"] = providers
    return summary


def _build_openvino_summary() -> dict[str, object]:
    """读取 OpenVINO 安装状态和本机可用 device 列表。

    返回：
    - dict[str, object]：OpenVINO 摘要，available_devices 使用 OpenVINO runtime 原始设备名。
    """

    summary = _build_dependency_status("openvino", "openvino")
    available_devices: list[str] = []
    if summary["installed"]:
        try:
            try:
                from openvino import Core
            except ImportError:
                from openvino.runtime import Core  # type: ignore[no-redef]

            core = Core()
            available_devices = [str(device) for device in core.available_devices]
        except Exception as error:  # pragma: no cover - 运行时库或设备探测异常时进入
            summary["error"] = str(error)
    normalized_devices = [device.upper() for device in available_devices]
    summary["available_devices"] = available_devices
    summary["device_count"] = len(available_devices)
    summary["supports_cpu"] = any(
        device == "CPU" or device.startswith("CPU.") for device in normalized_devices
    )
    summary["supports_gpu"] = any(
        device == "GPU" or device.startswith("GPU.") for device in normalized_devices
    )
    summary["supports_npu"] = any(
        device == "NPU" or device.startswith("NPU.") for device in normalized_devices
    )
    return summary


def _build_host_summary() -> dict[str, object]:
    """构造本机操作系统与主机平台摘要。

    返回：
    - dict[str, object]：包含 system、os_platform、os_name、hostname 与 machine 的主机信息。
    """

    system = platform_module.system()
    machine = platform_module.machine()
    return {
        "system": system,
        "os_platform": _format_os_platform(system, machine),
        "os_name": _resolve_host_os_name(system),
        "hostname": socket.gethostname(),
        "machine": machine,
    }


def _build_cpu_summary() -> dict[str, object]:
    """构造本机 CPU 核心数摘要。

    返回：
    - dict[str, object]：CPU 可用性及物理/逻辑核心数摘要。
    """

    physical_cores: int | None = None
    if util.find_spec("psutil") is not None:
        try:
            import psutil

            physical_cores = psutil.cpu_count(logical=False)
        except Exception:  # pragma: no cover - 平台探测异常时安全降级
            physical_cores = None
    return {
        "available": True,
        "physical_cores": physical_cores,
        "logical_cores": os.cpu_count(),
    }


def _format_os_platform(system: str, machine: str) -> str:
    """把系统名与 CPU 架构归一为人类可读的平台标识。

    参数：
    - system：platform.system() 返回的操作系统名称。
    - machine：platform.machine() 返回的架构名称。

    返回：
    - str：例如 ``Windows x64``、``Linux x64`` 或 ``macOS arm64``。
    """

    platform_name = "macOS" if system == "Darwin" else (system.strip() or "Unknown")
    machine_normalized = machine.strip().lower()
    if machine_normalized in {"x86_64", "amd64"}:
        arch = "x64"
    elif machine_normalized in {"aarch64", "arm64"}:
        arch = "arm64"
    elif machine_normalized in {"x86", "i386", "i686"}:
        arch = "x86"
    else:
        arch = machine.strip()
    return f"{platform_name} {arch}".strip()


def _resolve_host_os_name(system: str) -> str:
    """读取详细的主机操作系统名称与版本。

    参数：
    - system：platform.system() 返回的操作系统名称。

    返回：
    - str：人类可读的详细操作系统名称。
    """

    if system == "Windows":
        return _read_windows_os_name() or platform_module.platform()
    if system == "Linux":
        return _read_linux_os_name() or platform_module.platform()
    if system == "Darwin":
        mac_version = platform_module.mac_ver()[0].strip()
        return f"macOS {mac_version}" if mac_version else "macOS"
    return platform_module.platform()


def _read_windows_os_name() -> str | None:
    """从 Windows 注册表读取准确的 Windows 版本与 Build 信息。

    返回：
    - str | None：例如 ``Windows 11 Pro 24H2 (Build 26100)``；无法读取时返回 None。
    """

    try:
        import winreg
    except ImportError:
        return None

    key_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path)
    except OSError:
        return None

    with key:
        product_name = _read_registry_str(winreg, key, "ProductName")
        display_version = _read_registry_str(winreg, key, "DisplayVersion")
        release_id = _read_registry_str(winreg, key, "ReleaseId")
        build_number_str = _read_registry_str(
            winreg, key, "CurrentBuildNumber"
        ) or _read_registry_str(winreg, key, "CurrentBuild")
        ubr = _read_registry_int(winreg, key, "UBR")

    build_number: int | None = None
    if build_number_str and build_number_str.isdigit():
        build_number = int(build_number_str)

    # Windows 11 注册表的 ProductName 常仍为 "Windows 10 ..."，需按 build >= 22000 归一。
    if product_name:
        if build_number is not None and build_number >= 22000 and "Windows 10" in product_name:
            product_name = product_name.replace("Windows 10", "Windows 11", 1)
    elif build_number is not None:
        product_name = "Windows 11" if build_number >= 22000 else "Windows 10"
    else:
        return None

    parts = [product_name]
    version_tag = display_version or release_id
    if version_tag:
        parts.append(version_tag)
    if build_number_str:
        build_label = (
            f"{build_number_str}.{ubr}" if ubr is not None else build_number_str
        )
        parts.append(f"(Build {build_label})")
    return " ".join(parts)


def _read_registry_str(winreg: object, key: object, value_name: str) -> str | None:
    """安全读取 Windows 注册表字符串值。"""

    try:
        value, _ = winreg.QueryValueEx(key, value_name)
    except OSError:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, int):
        return str(value)
    return None


def _read_registry_int(winreg: object, key: object, value_name: str) -> int | None:
    """安全读取 Windows 注册表整数值。"""

    try:
        value, _ = winreg.QueryValueEx(key, value_name)
    except OSError:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _read_linux_os_name() -> str | None:
    """读取 Linux 发行版的 PRETTY_NAME。"""

    try:
        os_release = platform_module.freedesktop_os_release()
    except (OSError, AttributeError):
        return None
    pretty_name = os_release.get("PRETTY_NAME")
    if isinstance(pretty_name, str) and pretty_name.strip():
        return pretty_name.strip()
    return None


def _build_memory_summary() -> dict[str, object]:
    """读取当前主机内存摘要。

    返回：
    - dict[str, object]：内存容量摘要；缺少 psutil 时返回 unknown。
    """

    if util.find_spec("psutil") is None:
        return {"status": "unknown", "total_bytes": None, "available_bytes": None}
    try:
        import psutil

        memory = psutil.virtual_memory()
    except Exception as error:  # pragma: no cover - 平台探测异常时进入
        return {
            "status": "error",
            "total_bytes": None,
            "available_bytes": None,
            "error": str(error),
        }
    return {
        "status": "ok",
        "total_bytes": memory.total,
        "available_bytes": memory.available,
        "percent": memory.percent,
    }


def _build_disk_summary(path: Path) -> dict[str, object]:
    """读取指定路径所在磁盘的容量摘要。

    参数：
    - path：目标路径。

    返回：
    - dict[str, object]：磁盘容量摘要。
    """

    probe_path = _nearest_existing_path(path)
    try:
        usage = shutil.disk_usage(probe_path)
    except OSError as error:
        return {
            "path": str(path),
            "probe_path": str(probe_path),
            "status": "error",
            "error": str(error),
        }
    return {
        "path": str(path),
        "probe_path": str(probe_path),
        "status": "ok",
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
    }


def _probe_nvidia_smi_devices() -> tuple[list[dict[str, object]], str]:
    """通过 nvidia-smi 读取 GPU 摘要。

    返回：
    - GPU 摘要和探测状态。
    """

    if cuda_disabled_or_driver_missing():
        return [], "not_detected"
    if "CUDA_VISIBLE_DEVICES" in os.environ or shutil.which("nvidia-smi") is None:
        return [], "not_probed"
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,driver_version,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return [], "failed"
    if result.returncode == 6:
        return [], "not_detected"
    if result.returncode != 0:
        return [], "failed"
    devices: list[dict[str, object]] = []
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        memory_total_mib: int | None = None
        try:
            memory_total_mib = int(parts[2])
        except ValueError:
            memory_total_mib = None
        devices.append(
            {
                "name": parts[0],
                "driver_version": parts[1],
                "memory_total_mib": memory_total_mib,
            }
        )
    return devices, "available" if devices else "not_detected"


def _probe_torch_cuda_devices() -> tuple[list[dict[str, object]], str]:
    """通过 PyTorch 读取 CUDA GPU 摘要。

    返回：
    - CUDA GPU 摘要和探测状态。
    """

    if cuda_disabled_or_driver_missing():
        return [], "not_detected"
    if util.find_spec("torch") is None:
        return [], "not_probed"
    try:
        import torch

        if not torch.cuda.is_available():
            return [], "not_detected"
        devices: list[dict[str, object]] = []
        for index in range(torch.cuda.device_count()):
            memory_total_mib: int | None = None
            try:
                properties = torch.cuda.get_device_properties(index)
                memory_total_mib = int(properties.total_memory // (1024 * 1024))
            except Exception:
                memory_total_mib = None
            devices.append(
                {
                    "index": index,
                    "name": torch.cuda.get_device_name(index),
                    "driver_version": None,
                    "memory_total_mib": memory_total_mib,
                }
            )
        return devices, "available" if devices else "not_detected"
    except Exception:
        return [], "failed"


def _select_gpu_probe(
    nvidia_smi_devices: list[dict[str, object]],
    torch_cuda_devices: list[dict[str, object]],
) -> str:
    """返回当前 GPU 摘要采用的探测来源。

    参数：
    - nvidia_smi_devices：nvidia-smi 探测到的 GPU 列表。
    - torch_cuda_devices：PyTorch CUDA 探测到的 GPU 列表。

    返回：
    - str：探测来源标识。
    """

    if nvidia_smi_devices:
        return "nvidia-smi"
    if torch_cuda_devices:
        return "torch.cuda"
    return "not_detected"


def _resolve_path(value: str) -> Path:
    """把配置中的相对路径解析为当前工作目录下的绝对路径。

    参数：
    - value：配置路径字符串。

    返回：
    - Path：解析后的绝对路径。
    """

    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve(strict=False)


def _nearest_existing_path(path: Path) -> Path:
    """返回目标路径最近的已存在父路径。

    参数：
    - path：目标路径。

    返回：
    - Path：目标路径或最近已存在父路径。
    """

    current = path
    while not current.exists() and current.parent != current:
        current = current.parent
    return current


def _sanitize_database_url(value: str) -> str:
    """隐藏数据库 URL 中的密码字段。

    参数：
    - value：原始数据库 URL。

    返回：
    - str：已隐藏密码的 URL。
    """

    try:
        url = make_url(value)
    except Exception:
        return value
    if url.password is None:
        return str(url)
    return str(url.set(password="***"))


def _is_bundled_python(executable: str) -> bool:
    """判断当前 Python 是否来自应用同目录运行时。

    参数：
    - executable：当前 Python 可执行文件路径。

    返回：
    - bool：路径位于发行目录 ``python/`` 或源码 ``runtimes/python/`` 时返回 True。
    """

    executable_path = Path(executable).resolve(strict=False)
    app_root = Path.cwd().resolve(strict=False)
    bundled_roots = (
        (app_root / "python").resolve(strict=False),
        (app_root / "runtimes" / "python").resolve(strict=False),
    )
    return any(root in executable_path.parents for root in bundled_roots)


def _read_first_env(*names: str) -> str | None:
    """按顺序读取第一个非空环境变量。

    参数：
    - names：环境变量名称列表。

    返回：
    - str | None：第一个非空值。
    """

    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


def _read_git_commit() -> str | None:
    """读取当前 Git commit 短 id。

    返回：
    - str | None：可读取时返回短 id，否则返回 None。
    """

    if shutil.which("git") is None:
        return None
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            check=False,
            cwd=Path.cwd(),
            text=True,
            timeout=1.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    commit = result.stdout.strip()
    return commit or None
