"""验证性能夹具只向本次拥有且身份一致的启动器发送停止请求。"""

import json

import pytest

from scripts.benchmark_full_stack_startup import request_shutdown


class Process:
    """模拟 Windows venv 转发进程与实际启动器的父子关系。"""

    def __init__(self, pid, birth, children=()):
        """保存进程身份与后代。"""
        self.pid, self.birth, self.descendants = pid, birth, children

    def create_time(self):
        """返回稳定出生时间。"""
        return self.birth

    def children(self, recursive=False):
        """返回测试进程树。"""
        assert recursive
        return self.descendants


@pytest.mark.parametrize("root_pid,birth,expected", [(10, 100., True), (11, 101., True), (12, 102., False), (11, 99., False)])
def test_shutdown_checks_owned_process_and_birth(tmp_path, root_pid, birth, expected):
    """允许直接或转发启动，拒绝无关 PID 和复用后的 PID。"""
    path = tmp_path / "runtime-state.json"
    identity = {"pid": root_pid, "create_time": birth, "birth_identity": "test-identity"}
    path.write_text(json.dumps({"root_process": identity}), encoding="utf-8")
    parent = Process(10, 100., [Process(11, 101.)])
    assert request_shutdown(path, parent) is expected
    output = path.with_name("runtime-state.shutdown-request.json")
    assert output.exists() is expected
    if expected:
        assert json.loads(output.read_text())["root_process"] == identity
