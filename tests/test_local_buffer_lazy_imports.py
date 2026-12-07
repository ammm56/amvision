"""LocalBuffer 公共导出按需加载及进程间类身份回归。"""

import subprocess
import sys

import pytest


@pytest.mark.parametrize("statement", [
    "from backend.service.application.local_buffers import LocalBufferBrokerSettings",
    "from backend.service.application.local_buffers.broker_settings import LocalBufferBrokerSettings",
    "from backend.service.settings import BackendServiceSettings, LocalBufferBrokerSettings; "
    "assert BackendServiceSettings.model_json_schema()",
])
def test_settings_import_does_not_load_broker_implementations(statement: str) -> None:
    """独立解释器内读取配置和校验几何，不应加载 Broker 或 mmap 实现。"""
    result = subprocess.run([sys.executable, "-c", statement + '''
import sys
from pydantic import ValidationError
settings = LocalBufferBrokerSettings()
assert settings.arena_id == 'local-buffer-main'
try:
    LocalBufferBrokerSettings(arena_id='other')
except ValidationError:
    pass
else:
    raise AssertionError('配置校验失效')
for suffix in ('direct_mmap_reader', 'local_buffer_broker_supervisor',
               'local_buffer_broker_process', 'local_buffer_client'):
    assert 'backend.service.application.local_buffers.' + suffix not in sys.modules
for suffix in ('mmap_buffer_arena', 'local_buffer_arena_pool'):
    assert 'backend.service.infrastructure.local_buffers.' + suffix not in sys.modules
'''], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


def test_direct_reader_import_does_not_load_broker_owner() -> None:
    """deployment 子进程读取器不应通过包入口顺带加载 Broker owner。"""
    result = subprocess.run([sys.executable, "-c", '''
import sys
from backend.service.application.local_buffers import DirectMmapLocalBufferReader
assert DirectMmapLocalBufferReader.__name__ == 'DirectMmapLocalBufferReader'
for suffix in ('local_buffer_broker_supervisor', 'local_buffer_broker_process'):
    assert 'backend.service.application.local_buffers.' + suffix not in sys.modules
'''], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("module_name", [
    "backend.service.application.local_buffers",
    "backend.service.infrastructure.local_buffers",
])
def test_exports_preserve_identity_discovery_and_pickle(module_name: str) -> None:
    """公共导入、星号导入、名称发现及 pickle 均返回原实现类。"""
    result = subprocess.run([sys.executable, "-c", f'''
import importlib
import pickle
module = importlib.import_module({module_name!r})
assert set(module.__all__).issubset(dir(module))
for name in module.__all__:
    value = getattr(module, name)
    original = getattr(importlib.import_module(value.__module__), name)
    assert value is original
    assert getattr(module, name) is value
    assert pickle.loads(pickle.dumps(value)) is value
namespace = {{}}
exec('from {module_name} import *', namespace)
assert all(namespace[name] is getattr(module, name) for name in module.__all__)
assert not hasattr(module, 'not_a_public_export')
'''], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
