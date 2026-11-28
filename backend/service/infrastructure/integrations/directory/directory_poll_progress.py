"""目录轮询进度文件和规则校验。"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from backend.service.infrastructure.integrations.directory._directory_trigger_support import (
    DIRECTORY_POLL_PROGRESS_KEY,
    DirectoryPollTriggerConfig,
)

CHECKPOINT_FORMAT_ID = "amvision.directory-poll-checkpoint.v1"
SCAN_FIELDS = (
    "last_scan_at",
    "last_visible_count",
    "last_new_candidate_count",
    "last_batch_file_count",
)


def progress_metadata(metadata: dict[str, object]) -> dict[str, object]:
    """读取服务管理的目录轮询进度信息。"""

    value = metadata.get(DIRECTORY_POLL_PROGRESS_KEY)
    return value if isinstance(value, dict) else {}


def batch_namespace(progress: dict[str, object]) -> str:
    """读取批次标识的命名空间，旧进度沿用原批次格式。"""

    value = progress.get("batch_namespace", progress.get("epoch"))
    return value if isinstance(value, str) else ""


def scan_rules(config: DirectoryPollTriggerConfig) -> dict[str, object]:
    """返回决定扫描范围、文件资格和去重进度的规范化规则。"""

    return {
        "directory_path": os.path.normcase(str(config.directory_path)),
        "recursive": config.recursive,
        "include_hidden": config.include_hidden,
        "glob_pattern": config.glob_pattern,
        "extensions": sorted(set(config.extensions)),
        "dedupe_by": config.dedupe_by,
        "min_stable_age_seconds": config.min_stable_age_seconds,
        "persist_checkpoint": config.persist_checkpoint,
    }


def _rules_fingerprint(config: DirectoryPollTriggerConfig) -> str:
    """计算规则指纹，防止不同规则的进度被混用。"""

    encoded = json.dumps(scan_rules(config), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _read_json(path: Path) -> dict[str, object] | None:
    """读取 JSON 对象，用空字典表示损坏、None 表示不存在。"""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_json(path: Path, payload: dict[str, object]) -> None:
    """在同目录写入临时文件，再原子替换目标。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as output:
            temporary_path = Path(output.name)
            json.dump(payload, output, ensure_ascii=False)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def read_checkpoint(
    config: DirectoryPollTriggerConfig,
    source_id: str,
    *,
    backup: bool = False,
    allow_legacy: bool = False,
) -> tuple[str, dict[str, object]]:
    """读取并校验当前或备份 checkpoint 的来源、规则和数据。"""

    path = config.checkpoint_path
    payload = _read_json(path.with_suffix(".backup.json") if backup else path)
    if payload is None:
        return "missing", {}
    sequence = payload.get("sequence_id")
    identities = payload.get("seen_identity_keys")
    if (
        payload.get("format_id") != CHECKPOINT_FORMAT_ID
        or type(sequence) is not int
        or sequence < 0
        or not isinstance(identities, list)
        or any(not isinstance(key, str) or not key.strip() for key in identities)
    ):
        return "invalid", {}
    fingerprint = payload.get("rules_fingerprint")
    if payload.get("trigger_source_id") != source_id or (
        fingerprint != _rules_fingerprint(config)
        and not (
            fingerprint is None
            and allow_legacy
            and path.parent.parent.name != "scan-progress"
        )
    ):
        return "incompatible", {}
    return "ready", payload


def save_checkpoint(
    config: DirectoryPollTriggerConfig,
    source_id: str,
    sequence_id: int,
    identities: set[str],
) -> None:
    """保存当前进度与一份可验证的备份。"""

    payload = {
        "format_id": CHECKPOINT_FORMAT_ID,
        "trigger_source_id": source_id,
        "adapter_kind": "directory-poll",
        "rules_fingerprint": _rules_fingerprint(config),
        "sequence_id": sequence_id,
        "seen_identity_keys": sorted(identities),
        "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    path = config.checkpoint_path
    _write_json(path.with_suffix(".backup.json"), payload)
    _write_json(path, payload)


def read_scan_summary(config: DirectoryPollTriggerConfig) -> dict[str, object]:
    """读取上次已完成扫描的统计。"""

    payload = (
        _read_json(config.checkpoint_path.with_name("directory-poll-scan.json")) or {}
    )
    if payload.get("rules_fingerprint") != _rules_fingerprint(config):
        return {}
    if not isinstance(payload.get("last_scan_at"), str) or any(
        type(payload.get(field)) is not int or payload[field] < 0
        for field in SCAN_FIELDS[1:]
    ):
        return {}
    return {field: payload[field] for field in SCAN_FIELDS}


def save_scan_summary(
    config: DirectoryPollTriggerConfig, summary: dict[str, object]
) -> None:
    """保留扫描统计和规则指纹，停用后仍可查询。"""

    _write_json(
        config.checkpoint_path.with_name("directory-poll-scan.json"),
        {**summary, "rules_fingerprint": _rules_fingerprint(config)},
    )
