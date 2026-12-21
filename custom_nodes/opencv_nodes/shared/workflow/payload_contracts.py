"""OpenCV shared payload 规则 读取辅助。"""

from __future__ import annotations

import json
from pathlib import Path

from backend.contracts.workflows.workflow_graph import WorkflowPayloadContract
from amvar_node_sdk.cloud.contracts.metrology import (
    FeatureObservations,
    PlanarCalibration,
    PoseObservation,
)


def get_shared_workflow_dir() -> Path:
    """返回 OpenCV shared workflow 目录。"""

    return Path(__file__).resolve().parent


def get_shared_payload_contracts_path() -> Path:
    """返回共享 payload 规则 JSON 文件路径。"""

    return get_shared_workflow_dir() / "payload_contracts.json"


def load_shared_opencv_payload_contracts_payload() -> list[object]:
    """读取共享 OpenCV payload 规则 JSON 数组。"""

    payload = json.loads(
        get_shared_payload_contracts_path().read_text(encoding="utf-8")
    )
    if not isinstance(payload, list):
        raise ValueError("OpenCV shared payload_contracts.json 必须是数组")
    # 新计量契约独立命名，旧 measurements/localizations/calibration 消费者保持原语义。
    for key, name, model in (
        ("geometric-features.v1", "Geometric Features", FeatureObservations),
        ("image-pose.v1", "Image Pose", PoseObservation),
        ("planar-calibration.v1", "Planar Calibration", PlanarCalibration),
    ):
        payload.append(
            WorkflowPayloadContract(
                payload_type_id=key,
                display_name=name,
                transport_kind="inline-json",
                json_schema=model.model_json_schema(),
            ).model_dump(mode="json")
        )
    return payload


def merge_payload_contracts_for_validation(
    *,
    core_payload_contracts: tuple[WorkflowPayloadContract, ...],
    custom_payload_contracts: tuple[WorkflowPayloadContract, ...],
) -> tuple[WorkflowPayloadContract, ...]:
    """自定义类型必须独立声明，禁止覆盖宿主数据契约。"""
    contracts = (*core_payload_contracts,*custom_payload_contracts)
    if len({c.payload_type_id for c in contracts}) != len(contracts):
        raise ValueError("数据类型重复声明")
    return contracts
