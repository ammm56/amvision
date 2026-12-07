"""空闲探针不能将 PID 重用或进程退出误报为低 CPU。"""

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def probe(monkeypatch):
    """从脚本目录导入探针及其只读辅助模块。"""
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("idle_probe_test", scripts / "benchmark_service_idle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def row(pid, birth, cpu):
    """构造固定进程采样。"""
    return {"pid": pid, "birth": birth, "parent_pid": 0, "entry": "test", "cpu_seconds": cpu, "rss_mib": 1, "threads": 1, "thread_cpu": [{"id": 1, "seconds": cpu}]}


def test_compare_distinguishes_pid_reuse_and_lifecycle(probe):
    """重用 PID 不相减，新建及退出进程必须显式保留。"""
    result = probe.compare([row(1, 10, 100), row(2, 10, 20), row(3, 10, 4)], [row(1, 11, 1), row(2, 10, 25), row(4, 12, 2)], 10)
    assert result["persistent_process_occupied_cores"] == .5
    assert {r["pid"] for r in result["ended"]} == {1, 3}
    assert {r["pid"] for r in result["started"]} == {1, 4}
    assert result["processes"][0]["persistent_thread_cpu"] == [{"id": 1, "cpu_seconds": 5}]


def test_negative_cpu_is_not_hidden(probe):
    """时钟或采样错误不能被归零后宣称为节省 CPU。"""
    with pytest.raises(ValueError, match="倒退"):
        probe.compare([row(1, 10, 3)], [row(1, 10, 2)], 10)


def test_process_label_excludes_arguments(probe):
    """日志中只保留入口，不保存 token 等启动参数。"""
    assert probe.process_label([sys.executable, "-m", "backend.workers.main", "--token", "secret"]) == "backend.workers.main"
    assert probe.process_label([sys.executable, "-c", "secret"]) == "python-child"
    assert probe.process_label([sys.executable, "bootstrap.py", "--python", "-m", "uvicorn", "--token", "secret"]) == "backend-service:uvicorn"


def test_snapshot_caches_only_immutable_identity(probe):
    """命令参数只读取一次，CPU 与线程数仍刷新；PID 重用必须重新读取身份。"""
    class Process:
        """提供同一 PID 的两个生命周期和可变资源值。"""

        pid, birth, command_reads, cpu, thread_count = 7, 1., 0, 1., 2

        def children(self, recursive):
            return []

        def oneshot(self):
            from contextlib import nullcontext
            return nullcontext()

        def create_time(self):
            return self.birth

        def ppid(self):
            return 0

        def cmdline(self):
            self.command_reads += 1
            return ["python", "-m", "backend.workers.main"]

        def cpu_times(self):
            return SimpleNamespace(user=self.cpu, system=0.)

        def memory_info(self):
            return SimpleNamespace(rss=1024**2)

        def threads(self):
            return [SimpleNamespace(id=n, user_time=0., system_time=0.) for n in range(self.thread_count)]

    process, identities = Process(), {}
    assert probe.snapshot(process, identities)[0]["threads"] == 2
    process.cpu, process.thread_count = 2., 3
    sample = probe.snapshot(process, identities)[0]
    assert (sample["cpu_seconds"], sample["threads"], process.command_reads) == (2., 3, 1)
    process.birth = 2.
    probe.snapshot(process, identities)
    assert process.command_reads == 2


def test_load_resources_keep_process_identity_and_matching_totals(probe):
    """负载采样保留逐进程归因，缓存不吞掉变化，也不保存命令参数。"""
    from contextlib import nullcontext
    from benchmark_mixed_inference_load import resource_sample

    class Process:
        """提供可变资源及 PID 复用，用于核对聚合与缓存。"""

        pid, birth, reads, rss = 7, 1., 0, 1024**2

        def children(self, recursive):
            return []

        def oneshot(self):
            return nullcontext()

        def create_time(self):
            return self.birth

        def ppid(self):
            return 1

        def cmdline(self):
            self.reads += 1
            return ["python", "-m", "backend.inference_daemon.main", "--token", "secret"]

        def cpu_times(self):
            return SimpleNamespace(user=2., system=1.)

        def memory_info(self):
            return SimpleNamespace(rss=self.rss)

        def num_handles(self):
            return 4

        def num_threads(self):
            return 2

    process, cache = Process(), {}
    for rss in (1024**2, 2 * 1024**2):
        process.rss = rss
        sample = resource_sample(process, cache)
        rows = sample["process_resources"]
        assert len(rows) == sample["processes"] == 1
        for key in ("rss_mib", "cpu_seconds", "handles", "threads"):
            assert sample[key] == sum(row[key] for row in rows)
        assert rows[0]["rss_mib"] == rss / 1024**2
        assert rows[0]["entry"] == "backend.inference_daemon.main"
        assert "secret" not in str(sample)
    assert process.reads == 1
    process.birth = 2.
    assert resource_sample(process, cache)["process_resources"][0]["birth"] == 2.
    assert process.reads == 2
