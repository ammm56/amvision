"""仅在隔离进程中实测生产宿主 GC 生命周期，不冻结 pytest 解释器。"""

import subprocess
import sys
from pathlib import Path


def test_gc_boundary_in_dedicated_process():
    """覆盖新循环回收、启动失败、嵌套启动冲突、外部已有冻结和正常停止。"""
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_workflow_production_gc"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")


async def _exercise():
    """单独解释器中验证生产宿主的进程级状态变化。"""
    import gc
    import weakref
    from contextlib import asynccontextmanager

    import pytest
    from fastapi import FastAPI

    from backend.service.api.production_gc import install_production_gc

    class Link:
        """模拟一次请求中形成的循环引用。"""

    @asynccontextmanager
    async def lifespan(app):
        """验证初始化开始前已完成静态对象分代。"""
        assert gc.get_freeze_count() > 0
        if app.state.fail:
            raise ValueError("模拟启动中断")
        yield {"bound": True}

    app = FastAPI(lifespan=lifespan)
    app.state.fail = True
    limits = gc.get_threshold()
    shared = app.router.lifespan_context
    assert install_production_gc(app) is app
    assert app.router.lifespan_context is shared
    assert install_production_gc(app, dedicated=True) is app
    original = app.router.lifespan_context
    assert install_production_gc(app, dedicated=True).router.lifespan_context is original
    with pytest.raises(ValueError, match="模拟启动中断"):
        async with original(app):
            pytest.fail("不可启动")
    assert gc.get_freeze_count() == 0
    app.state.fail = False
    async with original(app) as state:
        assert state == {"bound": True} and app.state.production_gc_frozen > 0
        assert gc.get_threshold() == limits and gc.isenabled()
        with pytest.raises(RuntimeError, match="独立生产宿主"):
            async with original(app):
                pytest.fail("不可双开")
        item = Link()
        item.ref = item
        ref = weakref.ref(item)
        del item
        gc.collect(2)
        assert ref() is None
    assert gc.get_freeze_count() == 0
    gc.freeze()
    try:
        other = FastAPI(lifespan=lifespan)
        other.state.fail = False
        async with install_production_gc(other).router.lifespan_context(other):
            assert not hasattr(other.state, "production_gc_frozen")
        assert gc.get_freeze_count() > 0
    finally:
        gc.unfreeze()


if __name__ == "__main__":
    import asyncio

    asyncio.run(_exercise())
