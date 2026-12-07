"""服务配置不能因为点云容量类型而加载资产读写实现。"""

from pathlib import Path
import subprocess
import sys


def test_settings_import_keeps_cloud_asset_implementation_out_of_bootstrap():
    """在新解释器中检查导入边界，并确认旧导入路径仍为同一策略类型。"""
    result = subprocess.run(
        [sys.executable, "-c", """
import sys
from backend.service.settings import BackendServiceSettings
assert BackendServiceSettings.model_fields
assert 'backend.contracts.workflows.point_cloud_assets' not in sys.modules
assert 'backend.service.application.workflows.documents.cloud_resource_blobs' not in sys.modules
from backend.service.application.workflows.point_cloud.policy import CloudAssetPolicy
from backend.service.application.workflows.documents.cloud_resource_blobs import CloudAssetPolicy as ExistingPolicy
assert ExistingPolicy is CloudAssetPolicy
assert ExistingPolicy(max_asset_bytes=10, max_archive_bytes=20, chunk_bytes=10).chunk_bytes == 10
for size in (0, -1, True, 1.5, 11):
    try:
        CloudAssetPolicy(max_asset_bytes=10, max_archive_bytes=20, chunk_bytes=size)
    except ValueError:
        pass
    else:
        raise AssertionError('invalid resource budget accepted')
"""],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
