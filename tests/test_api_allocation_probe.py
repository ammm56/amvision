"""验证隔离分配探针只在 API 生命周期内启停，避免 spawn 导入重复采样。"""

import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tracemalloc


def test_probe_starts_only_with_lifespan_and_closes(tmp_path):
    """导入与安装无线程副作用；快照具有唯一进程身份，退出结束追踪。"""
    source = Path(__file__).resolve().parents[1] / "scripts/benchmark_api_allocations.py"
    spec = importlib.util.spec_from_file_location("allocation_probe", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    transitions = []

    @asynccontextmanager
    async def original(app):
        """记录真实生命周期的进入与退出。"""
        transitions.append("start")
        try:
            yield {"original": True}
        finally:
            transitions.append("stop")

    app = SimpleNamespace(router=SimpleNamespace(lifespan_context=original))
    output = tmp_path / "allocations"
    module.install(app, output)
    assert not output.exists()
    assert not tracemalloc.is_tracing()

    async def check():
        """等待明确采样结果，不依赖固定启动延时。"""
        async with app.router.lifespan_context(app) as state:
            assert state == {"original": True}
            module.publish(output / "command.json", {"sequence": 1, "action": "start"})
            for _ in range(500):
                if (output / "result-1.json").exists():
                    break
                await asyncio.sleep(.01)
            result = json.loads((output / "result-1.json").read_text())
            owner = json.loads((output / "owner.json").read_text())
            assert result["pid"] == owner["pid"] == os.getpid()
            assert not result.get("error")
            assert result["snapshot"] == f"api-{os.getpid()}-1.snapshot"
            assert (output / result["snapshot"]).is_file()
            assert transitions == ["start"]

    asyncio.run(check())
    assert transitions == ["start", "stop"]
    assert not tracemalloc.is_tracing()
