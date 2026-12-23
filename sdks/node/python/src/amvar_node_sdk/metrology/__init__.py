"""计量数据契约可独立使用。仅在调用原数组接口时加载视觉包共用库。"""

__all__ = [
    "EdgePairSettings",
    "extract_edge_pair",
    "extract_band_pairs",
    "prepare_gray",
    "map_points",
    "measure_section",
    "fit_planar_calibration",
]


def __getattr__(name):
    """保持 1.x 公开的数组接口，避免数据契约依赖算法模块。"""
    if name not in __all__:
        raise AttributeError(name)
    import amvar_metrology

    return getattr(amvar_metrology, name)
