"""高差节点可以执行单项或同线多基准，不改变单项证据契约。"""

from amvar_node_sdk.cloud.contracts.metrology import Contract
from amvar_node_sdk.cloud.contracts.measurement3d_parameters import MeasureStepParameters
from amvar_node_sdk.cloud.contracts.measurement3d_multi_reference import (
    MultiReferenceStepParameters,
)
from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)


class StepNodeParameters(Contract):
    """模式及全部量项原子更新。"""

    settings: (
        MeasureStepParameters
        | MultiReferenceStepParameters
        | LocalThicknessParameters
        | BilateralThicknessParameters
    )
