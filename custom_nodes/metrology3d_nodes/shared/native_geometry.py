"""几何原生依赖统一准入，版本与平台包名沿节点 manifest 解析。"""


import platform



from amvar_node_sdk.errors import ServiceConfigurationError
from amvar_node_sdk.controlled_dependencies import (
    require_controlled_distribution,
)


def require_open3d():
    """只加载本平台已核定的受控库；发行元数据和实际模块版本必须一致。"""
    expected = "0.20.0+amvision.1"
    require_controlled_distribution("open3d" if platform.system()=="Windows" else "open3d-cpu",expected)
    try:
        import open3d as module
    except (ImportError, OSError) as error:
        raise ServiceConfigurationError("受控 Open3D 原生库无法加载") from error
    if module.__version__ != expected:
        raise ServiceConfigurationError("Open3D 实际加载模块与受控发行版本不一致")
    return module
