"""按静态节点表和读码预设登记独立条码包。"""

from amvar_node_sdk import Registrar

from ..categories.compose.backend.nodes import crop_decode, qr_crop_decode_remap
from ..categories.display.backend.nodes import display_response
from ..categories.logic.backend.nodes import (
    barcode_match_exists,
    filter_barcode_results,
    summarize_barcode_results,
)
from ..categories.render.backend.nodes import draw_barcode_results
from ..categories.transform.backend.nodes import results_to_value
from ..shared.backend.runtime.decode import build_registered_decode_handler
from ..shared.backend.runtime.presets import list_barcode_decode_presets


def register(context: Registrar) -> None:
    """登记全部解码制式以及组合、逻辑、渲染和结果节点。"""
    for preset in list_barcode_decode_presets():
        context.register_python_callable(
            preset.node_type_id,
            build_registered_decode_handler(node_type_id=preset.node_type_id),
        )
    for module in (
        crop_decode,
        qr_crop_decode_remap,
        display_response,
        barcode_match_exists,
        filter_barcode_results,
        summarize_barcode_results,
        draw_barcode_results,
        results_to_value,
    ):
        context.register_python_callable(module.NODE_TYPE_ID, module.handle_node)
