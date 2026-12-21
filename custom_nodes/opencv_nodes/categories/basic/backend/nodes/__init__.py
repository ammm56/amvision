"""OpenCV 基础节点模块集合。"""

from __future__ import annotations

from .adaptive_threshold import (
    NODE_TYPE_ID as ADAPTIVE_THRESHOLD_NODE_TYPE_ID,
    handle_node as adaptive_threshold_handler,
)
from .binary_threshold import (
    NODE_TYPE_ID as BINARY_THRESHOLD_NODE_TYPE_ID,
    handle_node as binary_threshold_handler,
)
from .canny import (
    NODE_TYPE_ID as CANNY_NODE_TYPE_ID,
    handle_node as canny_handler,
)
from .bilateral_filter import (
    NODE_TYPE_ID as BILATERAL_FILTER_NODE_TYPE_ID,
    handle_node as bilateral_filter_handler,
)
from .clahe import (
    NODE_TYPE_ID as CLAHE_NODE_TYPE_ID,
    handle_node as clahe_handler,
)
from .crop_export import (
    NODE_TYPE_ID as CROP_EXPORT_NODE_TYPE_ID,
    handle_node as crop_export_handler,
)
from .crop import (
    NODE_TYPE_ID as CROP_NODE_TYPE_ID,
    handle_node as crop_handler,
)
from .gallery_preview import (
    NODE_TYPE_ID as GALLERY_PREVIEW_NODE_TYPE_ID,
    handle_node as gallery_preview_handler,
)
from .gaussian_blur import (
    NODE_TYPE_ID as GAUSSIAN_BLUR_NODE_TYPE_ID,
    handle_node as gaussian_blur_handler,
)
from .grayscale import (
    NODE_TYPE_ID as GRAYSCALE_NODE_TYPE_ID,
    handle_node as grayscale_handler,
)
from .image_refs_statistics import (
    NODE_TYPE_ID as IMAGE_REFS_STATISTICS_NODE_TYPE_ID,
    handle_node as image_refs_statistics_handler,
)
from .image_decode import (
    NODE_TYPE_ID as IMAGE_DECODE_NODE_TYPE_ID,
    handle_node as image_decode_handler,
)
from .image_refs_slot_metrics import (
    NODE_TYPE_ID as IMAGE_REFS_SLOT_METRICS_NODE_TYPE_ID,
    handle_node as image_refs_slot_metrics_handler,
)
from .image_refs_empty_check import (
    NODE_TYPE_ID as IMAGE_REFS_EMPTY_CHECK_NODE_TYPE_ID,
    handle_node as image_refs_empty_check_handler,
)
from .image_refs_occupied_check import (
    NODE_TYPE_ID as IMAGE_REFS_OCCUPIED_CHECK_NODE_TYPE_ID,
    handle_node as image_refs_occupied_check_handler,
)
from .invert import (
    NODE_TYPE_ID as INVERT_NODE_TYPE_ID,
    handle_node as invert_handler,
)
from .laplacian import (
    NODE_TYPE_ID as LAPLACIAN_NODE_TYPE_ID,
    handle_node as laplacian_handler,
)
from .median_blur import (
    NODE_TYPE_ID as MEDIAN_BLUR_NODE_TYPE_ID,
    handle_node as median_blur_handler,
)
from .morphology import (
    NODE_TYPE_ID as MORPHOLOGY_NODE_TYPE_ID,
    handle_node as morphology_handler,
)
from .normalize import (
    NODE_TYPE_ID as NORMALIZE_NODE_TYPE_ID,
    handle_node as normalize_handler,
)
from .otsu_threshold import (
    NODE_TYPE_ID as OTSU_THRESHOLD_NODE_TYPE_ID,
    handle_node as otsu_threshold_handler,
)
from .payload_to_value import (
    NODE_TYPE_ID as PAYLOAD_TO_VALUE_NODE_TYPE_ID,
    handle_node as payload_to_value_handler,
)
from .resize import (
    NODE_TYPE_ID as RESIZE_NODE_TYPE_ID,
    handle_node as resize_handler,
)
from .sobel import (
    NODE_TYPE_ID as SOBEL_NODE_TYPE_ID,
    handle_node as sobel_handler,
)
from .slot_batch_state import (
    NODE_TYPE_ID as SLOT_BATCH_STATE_NODE_TYPE_ID,
    handle_node as slot_batch_state_handler,
)
from .apply_mask import (
    NODE_TYPE_ID as APPLY_MASK_NODE_TYPE_ID,
    handle_node as apply_mask_handler,
)
from .box_blur import (
    NODE_TYPE_ID as BOX_BLUR_NODE_TYPE_ID,
    handle_node as box_blur_handler,
)
from .brightness_contrast import (
    NODE_TYPE_ID as BRIGHTNESS_CONTRAST_NODE_TYPE_ID,
    handle_node as brightness_contrast_handler,
)
from .channel_merge import (
    NODE_TYPE_ID as CHANNEL_MERGE_NODE_TYPE_ID,
    handle_node as channel_merge_handler,
)
from .channel_select import (
    NODE_TYPE_ID as CHANNEL_SELECT_NODE_TYPE_ID,
    handle_node as channel_select_handler,
)
from .channel_split import (
    NODE_TYPE_ID as CHANNEL_SPLIT_NODE_TYPE_ID,
    handle_node as channel_split_handler,
)
from .color_convert import (
    NODE_TYPE_ID as COLOR_CONVERT_NODE_TYPE_ID,
    handle_node as color_convert_handler,
)
from .color_range_threshold import (
    NODE_TYPE_ID as COLOR_RANGE_THRESHOLD_NODE_TYPE_ID,
    handle_node as color_range_threshold_handler,
)
from .filter_2d import (
    NODE_TYPE_ID as FILTER_2D_NODE_TYPE_ID,
    handle_node as filter_2d_handler,
)
from .gabor_filter import (
    NODE_TYPE_ID as GABOR_FILTER_NODE_TYPE_ID,
    handle_node as gabor_filter_handler,
)
from .gamma_correction import (
    NODE_TYPE_ID as GAMMA_CORRECTION_NODE_TYPE_ID,
    handle_node as gamma_correction_handler,
)
from .histogram import (
    NODE_TYPE_ID as HISTOGRAM_NODE_TYPE_ID,
    handle_node as histogram_handler,
)
from .histogram_equalize import (
    NODE_TYPE_ID as HISTOGRAM_EQUALIZE_NODE_TYPE_ID,
    handle_node as histogram_equalize_handler,
)
from .image_arithmetic import (
    NODE_TYPE_ID as IMAGE_ARITHMETIC_NODE_TYPE_ID,
    handle_node as image_arithmetic_handler,
)
from .image_quality_metrics import (
    NODE_TYPE_ID as IMAGE_QUALITY_METRICS_NODE_TYPE_ID,
    handle_node as image_quality_metrics_handler,
)
from .industrial_image import (
    INDUSTRIAL_IMAGE_NODE_HANDLERS,
)
from .mask_logic import (
    NODE_TYPE_ID as MASK_LOGIC_NODE_TYPE_ID,
    handle_node as mask_logic_handler,
)
from .roi_intensity_statistics import (
    NODE_TYPE_ID as ROI_INTENSITY_STATISTICS_NODE_TYPE_ID,
    handle_node as roi_intensity_statistics_handler,
)
from .scharr import (
    NODE_TYPE_ID as SCHARR_NODE_TYPE_ID,
    handle_node as scharr_handler,
)


NODE_HANDLERS = (
    (IMAGE_DECODE_NODE_TYPE_ID, image_decode_handler),
    (COLOR_CONVERT_NODE_TYPE_ID, color_convert_handler),
    (COLOR_RANGE_THRESHOLD_NODE_TYPE_ID, color_range_threshold_handler),
    (CHANNEL_SPLIT_NODE_TYPE_ID, channel_split_handler),
    (CHANNEL_MERGE_NODE_TYPE_ID, channel_merge_handler),
    (CHANNEL_SELECT_NODE_TYPE_ID, channel_select_handler),
    (MASK_LOGIC_NODE_TYPE_ID, mask_logic_handler),
    (APPLY_MASK_NODE_TYPE_ID, apply_mask_handler),
    (IMAGE_ARITHMETIC_NODE_TYPE_ID, image_arithmetic_handler),
    (GAMMA_CORRECTION_NODE_TYPE_ID, gamma_correction_handler),
    (BRIGHTNESS_CONTRAST_NODE_TYPE_ID, brightness_contrast_handler),
    (HISTOGRAM_NODE_TYPE_ID, histogram_handler),
    (HISTOGRAM_EQUALIZE_NODE_TYPE_ID, histogram_equalize_handler),
    (ROI_INTENSITY_STATISTICS_NODE_TYPE_ID, roi_intensity_statistics_handler),
    (BOX_BLUR_NODE_TYPE_ID, box_blur_handler),
    (FILTER_2D_NODE_TYPE_ID, filter_2d_handler),
    (SCHARR_NODE_TYPE_ID, scharr_handler),
    (GABOR_FILTER_NODE_TYPE_ID, gabor_filter_handler),
    (BILATERAL_FILTER_NODE_TYPE_ID, bilateral_filter_handler),
    (CLAHE_NODE_TYPE_ID, clahe_handler),
    (CROP_NODE_TYPE_ID, crop_handler),
    (GAUSSIAN_BLUR_NODE_TYPE_ID, gaussian_blur_handler),
    (BINARY_THRESHOLD_NODE_TYPE_ID, binary_threshold_handler),
    (MORPHOLOGY_NODE_TYPE_ID, morphology_handler),
    (CANNY_NODE_TYPE_ID, canny_handler),
    (PAYLOAD_TO_VALUE_NODE_TYPE_ID, payload_to_value_handler),
    (CROP_EXPORT_NODE_TYPE_ID, crop_export_handler),
    (GALLERY_PREVIEW_NODE_TYPE_ID, gallery_preview_handler),
    (IMAGE_REFS_EMPTY_CHECK_NODE_TYPE_ID, image_refs_empty_check_handler),
    (IMAGE_REFS_OCCUPIED_CHECK_NODE_TYPE_ID, image_refs_occupied_check_handler),
    (IMAGE_REFS_SLOT_METRICS_NODE_TYPE_ID, image_refs_slot_metrics_handler),
    (IMAGE_REFS_STATISTICS_NODE_TYPE_ID, image_refs_statistics_handler),
    (SLOT_BATCH_STATE_NODE_TYPE_ID, slot_batch_state_handler),
    (GRAYSCALE_NODE_TYPE_ID, grayscale_handler),
    (LAPLACIAN_NODE_TYPE_ID, laplacian_handler),
    (RESIZE_NODE_TYPE_ID, resize_handler),
    (INVERT_NODE_TYPE_ID, invert_handler),
    (MEDIAN_BLUR_NODE_TYPE_ID, median_blur_handler),
    (NORMALIZE_NODE_TYPE_ID, normalize_handler),
    (ADAPTIVE_THRESHOLD_NODE_TYPE_ID, adaptive_threshold_handler),
    (OTSU_THRESHOLD_NODE_TYPE_ID, otsu_threshold_handler),
    (SOBEL_NODE_TYPE_ID, sobel_handler),
    *INDUSTRIAL_IMAGE_NODE_HANDLERS,
    (IMAGE_QUALITY_METRICS_NODE_TYPE_ID, image_quality_metrics_handler),
)


__all__ = ["NODE_HANDLERS"]
