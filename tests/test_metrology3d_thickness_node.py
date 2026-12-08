"""T4 使用正式 Catalog、handler 与 GraphExecutor，不替换执行入口。"""

from dataclasses import replace

import pytest

from backend.contracts.workflows.measurement3d_evidence import MeasurementEvidence3d
from backend.contracts.workflows.geometry3d_observations import Features3d
from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.graph_executor import (
    WorkflowGraphExecutor,
    WorkflowNodeExecutionRequest,
    WorkflowNodeRuntimeRegistry,
)
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from custom_nodes.metrology3d_nodes.backend.entry import HANDLERS
from custom_nodes.metrology3d_nodes.shared.step_node_parameters import (
    StepNodeParameters,
)
from custom_nodes.metrology3d_nodes.workflow.catalog_builder import (
    build_custom_node_catalog_document,
)
from tests.integration.metrology3d.test_nodes import execution_policy
from tests.point_cloud_support import create_resource_service
from tests.test_metrology3d_local_thickness import fixture


def request_for(tmp_path, runtime, scope, cloud, data):
    """借用完整独立真值输入的同一运行 Scope，策略显式传入。"""
    policy = execution_policy().model_copy(update={"io": runtime.policy})
    context = WorkflowServiceNodeRuntimeContext(
        session_factory=None,
        dataset_storage=create_resource_service(tmp_path).storage,
        point_cloud_policy=policy,
    )
    definition = next(
        d
        for d in build_custom_node_catalog_document().node_definitions
        if d.node_type_id.endswith(".measure-step")
    )
    return WorkflowNodeExecutionRequest(
        node_id="thickness",
        node_definition=definition,
        parameters=StepNodeParameters(settings=data).model_dump(mode="json"),
        execution_metadata={
            "project_id": "test",
            "workflow_run_id": runtime.run_id,
            "_workflow_resource_scope": scope,
        },
        runtime_context=context,
        input_values={"target": cloud.model_dump(mode="json")},
    )


@pytest.mark.parametrize("failure", [False, True])
def test_formal_graph_keeps_all_windows_and_same_outputs(tmp_path, failure):
    scope, runtime, cloud, data = fixture(tilted=True)
    if failure:
        data["side_quality_policy"]["rules"][0]["lower"] = 99
    request = request_for(tmp_path, runtime, scope, cloud, data)
    registry = WorkflowNodeRuntimeRegistry()
    registry.register_python_callable(request.node_definition, HANDLERS["measure-step"])
    graph = WorkflowGraphTemplate.model_validate(
        dict(
            template_id="thickness-test",
            template_version="1.0.0",
            display_name="Thickness",
            nodes=[
                dict(
                    node_id="thickness",
                    node_type_id=request.node_definition.node_type_id,
                    parameters=request.parameters,
                )
            ],
            edges=[],
            template_inputs=[
                dict(
                    input_id="cloud",
                    display_name="Cloud",
                    payload_type_id="point-cloud-ref.v1",
                    target_node_id="thickness",
                    target_port="target",
                )
            ],
            template_outputs=[
                dict(
                    output_id=port,
                    display_name=port,
                    payload_type_id=kind,
                    source_node_id="thickness",
                    source_port=port,
                )
                for port, kind in [
                    ("measurements", "numeric-table.v1"),
                    ("evidence", "measurement-evidence3d.v1"),
                    ("features", "features3d.v1"),
                ]
            ],
        )
    )
    try:
        result = WorkflowGraphExecutor(registry=registry).execute(
            template=graph,
            input_values={"cloud": cloud.model_dump(mode="json")},
            execution_metadata=request.execution_metadata,
            runtime_context=request.runtime_context,
        )
        evidence = MeasurementEvidence3d.model_validate(result.outputs["evidence"])
        features = Features3d.model_validate(result.outputs["features"])
        assert (
            evidence.numeric_table().model_dump(mode="json")
            == result.outputs["measurements"]
        )
        assert evidence.items[0].valid is not failure
        assert len(evidence.items[0].windows) == len(features.items) == 2
        assert [f.feature_id for f in features.items] == ["w0", "w1"]
        if not failure:
            assert evidence.items[0].value == pytest.approx(0.2)
        assert features.run_id == runtime.run_id
    finally:
        assert not scope.close() and runtime.budget.used == 0
        assert not request.runtime_context.close()


@pytest.mark.parametrize("port", ["target", "reference", "features", "pose"])
def test_wrong_inputs_rejected_before_computation(tmp_path, port):
    scope, runtime, cloud, data = fixture()
    request = request_for(tmp_path, runtime, scope, cloud, data)
    inputs = dict(request.input_values)
    if port == "target":
        inputs.pop(port)
    else:
        inputs[port] = {"invalid": "must reject before parsing or fitting"}
    before = runtime.budget.used
    try:
        with pytest.raises(InvalidRequestError, match="局部厚度仅接受"):
            HANDLERS["measure-step"](replace(request, input_values=inputs))
        assert runtime.budget.used == before
    finally:
        assert not scope.close() and runtime.budget.used == 0
        assert not request.runtime_context.close()
