"""通过实际导入 API 和一次性 Worker 生成两个有图片的数据集版本。"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import shutil
import sys
import zipfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    """新建隔离测试库；只保存版本身份，不导出登录凭据。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    destination = args.directory.resolve()
    if (
        not destination.is_relative_to(ROOT / ".tmp/performance")
        or destination.exists()
    ):
        parser.error("必须使用 .tmp/performance 中的新目录")
    destination.mkdir(parents=True)
    from tests.api_test_support import create_api_test_context
    from tests.test_dataset_import_api import (
        _build_coco_zip_bytes,
        _build_dataset_write_headers,
        _load_dataset_objects,
        _run_import_worker_once,
    )

    seed = destination / "seed"
    seed.mkdir()
    context = create_api_test_context(
        seed,
        database_name="amvision.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    versions = []
    try:
        with context.client as client:
            for number in (1, 2):
                package = io.BytesIO()
                with (
                    zipfile.ZipFile(io.BytesIO(_build_coco_zip_bytes())) as source,
                    zipfile.ZipFile(package, "w") as target,
                ):
                    for name in source.namelist():
                        payload = source.read(name)
                        if name.endswith(".json"):
                            payload = (
                                payload.decode()
                                .replace("train-1.jpg", f"version-{number}.jpg")
                                .replace("bolt", f"category-{number}")
                                .encode()
                            )
                        target.writestr(
                            name.replace("train-1.jpg", f"version-{number}.jpg"),
                            payload,
                        )
                response = client.post(
                    "/api/v1/datasets/imports",
                    headers=_build_dataset_write_headers(),
                    data={
                        "project_id": "project-1",
                        "dataset_id": "version-navigation",
                        "task_type": "detection",
                    },
                    files={
                        "package": (
                            f"version-{number}.zip",
                            package.getvalue(),
                            "application/zip",
                        )
                    },
                )
                assert response.status_code == 202, response.text
                assert _run_import_worker_once(
                    session_factory=context.session_factory,
                    dataset_storage=context.dataset_storage,
                    queue_backend=context.queue_backend,
                )
                _, version = _load_dataset_objects(
                    session_factory=context.session_factory,
                    dataset_import_id=response.json()["dataset_import_id"],
                )
                assert version is not None and len(version.samples) == 1
                assert version.samples[0].file_name == f"version-{number}.jpg"
                assert version.categories[0].name == f"category-{number}"
                versions.append(version.dataset_version_id)
    finally:
        context.session_factory.engine.dispose()
    data = destination / "data"
    data.mkdir()
    shutil.copyfile(seed / "amvision.db", data / "amvision.db")
    shutil.copytree(seed / "dataset-files", data / "files")
    (destination / "dataset-version-seed.json").write_text(
        json.dumps(
            {
                "dataset_id": "version-navigation",
                "versions": versions,
                "samples_per_version": 1,
                "distinct_images_and_categories": True,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        json.dumps({"dataset_id": "version-navigation", "versions": versions}),
        flush=True,
    )


if __name__ == "__main__":
    main()
