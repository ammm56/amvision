"""通用 App 核心选择、拓扑歧义和实际进程隔离回归。"""

import json
import subprocess
import sys

import psutil
import pytest
from pydantic import ValidationError

from backend.contracts.workflows.workflow_graph import (
    CPU_CORE_POLICY_NODE,
    WorkflowGraphNode,
    WorkflowGraphTemplate,
)
from backend.runtime.processes import cpu_cores as cpu
from backend.nodes.core_nodes.logic.control.cpu_core_policy import CORE_NODE_SPEC
from backend.service.api.rest.v1.routes.workflows.node_catalog_helpers import (
    _with_effective_parameter_ui_schema,
)


def test_policy_document_and_editor():
    """发布和保存重开沿用相同参数；没有数据线也能声明整张图策略。"""
    selector = WorkflowGraphNode(
        node_id="policy",
        node_type_id=CPU_CORE_POLICY_NODE,
        parameters={"core_type": "efficiency"},
    )
    graph = WorkflowGraphTemplate(
        template_id="a", template_version="1", display_name="a", nodes=(selector,)
    )
    assert (
        WorkflowGraphTemplate.model_validate_json(graph.model_dump_json())
        .cpu_core_policy()
        .core_type
        == "efficiency"
    )
    for other, valid in (
        (selector.model_copy(update={"node_id": "other"}), False),
        (selector.model_copy(update={"node_id": "other", "enabled": False}), True),
    ):
        data = {**graph.model_dump(), "nodes": [selector, other]}
        if valid:
            assert (
                WorkflowGraphTemplate.model_validate(data).cpu_core_policy().core_type
                == "efficiency"
            )
        else:
            with pytest.raises(ValidationError, match="只能启用一个"):
                WorkflowGraphTemplate.model_validate(data)
    with pytest.raises(ValidationError):
        WorkflowGraphTemplate.model_validate(
            {
                **graph.model_dump(),
                "nodes": [
                    {**selector.model_dump(), "parameters": {"core_type": "fastest"}}
                ],
            }
        )
    assert (
        graph.model_copy(
            update={"nodes": (selector.model_copy(update={"enabled": False}),)}
        )
        .cpu_core_policy()
        .core_type
        == "auto"
    )
    definition = _with_effective_parameter_ui_schema(CORE_NODE_SPEC.node_definition)
    assert not definition.input_ports and not definition.output_ports
    (field,) = definition.parameter_ui_schema.fields
    assert field.default_value == "auto"
    assert [o.value for o in field.enum_options] == [
        "auto",
        "performance",
        "efficiency",
        "low-power-efficiency",
    ]
    assert "低功耗" in field.enum_options[-1].label


def test_windows_three_tiers_and_ambiguous_small_cores():
    """不按逻辑编号或 P 核内部的调度等级识别 LP-E。"""
    rows = {3: 0, 4: 1, 1: 0, 0: 1}
    caches = ({0, 1, 3, 4}, {0, 3, 4})
    for model in (0xAA, 0xCC):
        assert cpu._windows_classes(rows, model, caches) == {
            "performance": {0, 4},
            "efficiency": {3},
            "low-power-efficiency": {1},
        }
    assert cpu._windows_classes(rows, None) == {}
    assert cpu._windows_classes(rows, 0xCC, ({0, 1, 4}, {0, 4})) == {}
    assert cpu._windows_classes(rows, 0xB7)["efficiency"] == {1, 3}
    assert cpu._windows_classes(rows, 0xBD)["low-power-efficiency"] == {1, 3}
    assert cpu._windows_classes({1: 0, 3: 1, 4: 2}, 0xCC, ({1, 3, 4}, {3, 4})) == {
        "performance": {4},
        "efficiency": {3},
        "low-power-efficiency": {1},
    }
    assert cpu._windows_classes({1: 0, 3: 0}, None) == {}


def test_linux_pmu_and_guest(tmp_path, monkeypatch):
    """独立 sysfs 三类；不能将未分类的 Atom 或 WSL vCPU 冒称 LP-E。"""
    monkeypatch.setattr(cpu.platform, "release", lambda: "native")
    for name, value in (
        ("cpu_core", "1-3,8"),
        ("cpu_atom", "0,4"),
        ("cpu_lowpower", "6-7"),
    ):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "cpus").write_text(value)
    info = tmp_path / "cpuinfo"
    info.write_text("vendor_id\t: GenuineIntel\ncpu family\t: 6\nmodel\t\t: 170\n")
    assert cpu._linux_topology(tmp_path, info) == {
        "performance": {1, 2, 3, 8},
        "efficiency": {0, 4},
        "low-power-efficiency": {6, 7},
    }
    (tmp_path / "cpu_lowpower" / "cpus").unlink()
    assert cpu._linux_topology(tmp_path, info) == {"performance": {1, 2, 3, 8}}
    info.write_text("vendor_id\t: GenuineIntel\ncpu family\t: 6\nmodel\t\t: 183\n")
    assert cpu._linux_topology(tmp_path, info)["efficiency"] == {0, 4}
    monkeypatch.setattr(cpu.platform, "release", lambda: "Microsoft-WSL")
    assert cpu._linux_topology(tmp_path, info) == {}


@pytest.mark.parametrize(
    "kind", ["auto", "performance", "efficiency", "low-power-efficiency"]
)
def test_actual_child_affinity(kind):
    """核对操作系统实际进程掩码，失败不能扩大原亲和性。"""
    if sys.platform not in ("win32", "linux"):
        pytest.skip("当前平台没有物理核心绑定")
    original = psutil.Process().cpu_affinity()
    groups = (
        cpu._windows_topology() if sys.platform == "win32" else cpu._linux_topology()
    )
    expected = (
        set(original)
        if kind == "auto"
        else set(original).intersection(groups.get(kind, set()))
    )
    script = "import json,psutil,sys; from backend.runtime.processes.cpu_cores import bind_workflow_cpu_cores; bind_workflow_cpu_cores(sys.argv[1]); print(json.dumps(psutil.Process().cpu_affinity()))"
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", script, kind],
        capture_output=True,
        encoding="utf-8",
        timeout=15,
    )
    if expected:
        assert result.returncode == 0, result.stderr
        assert set(json.loads(result.stdout)) == expected
    else:
        assert result.returncode != 0 and kind in result.stderr
    assert psutil.Process().cpu_affinity() == original


@pytest.mark.skipif(sys.platform != "linux", reason="Linux per-thread affinity")
def test_linux_preexisting_threads_and_inheritance():
    """原生线程掩码机制也可在 WSL 内核验证，但不将其解释成宿主物理核。"""
    script = """
import os, threading
from backend.runtime.processes.cpu_cores import _bind_linux
done = threading.Event()
before = threading.Thread(target=done.wait)
before.start()
try:
    selected = {min(os.sched_getaffinity(0))}
    _bind_linux(selected)
    assert os.sched_getaffinity(before.native_id) == selected
    inherited = []
    after = threading.Thread(target=lambda: inherited.append(os.sched_getaffinity(0)))
    after.start()
    after.join()
    assert inherited == [selected]
finally:
    done.set()
    before.join()
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=15)
