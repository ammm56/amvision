"""在新解释器中验证维护命令不装配无关的操作依赖。"""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("command", ["help", "version", "migrate-database"])
def test_maintenance_command_loads_only_needed_operations(tmp_path: Path, command: str) -> None:
    """真实解析和迁移必须成功；无关实现一旦被导入就使子进程失败。"""
    root = Path(__file__).resolve().parents[1]
    config = tmp_path / "config"
    config.mkdir()
    defaults = json.loads((root / "config/backend-service.json").read_text(encoding="utf-8"))
    (config / "backend-service.json").write_text(json.dumps({"zeromq_trigger": defaults["zeromq_trigger"]}), encoding="utf-8")
    code = r'''
import importlib.abc
import io
import json
import sys
from contextlib import redirect_stdout
sys.path.insert(0, sys.argv[1])
command = sys.argv[2]
forbidden = (
    "backend.maintenance.release_assembly", "backend.maintenance.release_runtime_validation",
    "backend.maintenance.task_runtime_upgrade", "backend.maintenance.pycache_maintenance",
    "backend.maintenance.development_model_reset", "backend.maintenance.development_workflow_reset",
    "backend.maintenance.workflow_save_location_migration", "backend.maintenance.extension_pretrained_manifests",
)
if command != "migrate-database":
    forbidden += ("backend.maintenance.database_migrations", "backend.service.settings", "sqlalchemy", "alembic")
class RejectUnrelatedImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == prefix or fullname.startswith(prefix + ".") for prefix in forbidden):
            raise AssertionError("unrelated import: " + fullname)
sys.meta_path.insert(0, RejectUnrelatedImports())
from backend.maintenance.main import main
if command == "help":
    try:
        main(["--help"])
    except SystemExit as error:
        assert error.code == 0
    else:
        raise AssertionError("help must exit")
else:
    outputs = []
    for _ in range(2 if command == "migrate-database" else 1):
        output = io.StringIO()
        with redirect_stdout(output):
            assert main([command]) == 0
        text = output.getvalue()
        outputs.append(json.loads(text[text.index("{"):]))
    assert outputs[0]["command"] == command
    if command == "migrate-database":
        assert outputs[0]["changed"] is True
        assert outputs[1]["changed"] is False
        assert outputs[0]["current_revisions"] == outputs[1]["current_revisions"]
'''
    env = {key: value for key, value in os.environ.items() if not key.startswith("AMVISION_")}
    result = subprocess.run([sys.executable, "-c", code, str(root), command], cwd=tmp_path,
        env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
