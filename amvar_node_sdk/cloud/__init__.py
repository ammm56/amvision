"""三维节点能力。数组与资产均由本次工作流持有，节点只借用当前项目的操作。"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ResourceScope:
    """本次点云计算的数组及算法缓存，不提供关闭整个运行的操作。"""

    is_closed: Callable
    register: Callable
    get_or_create: Callable
    owns: Callable
    close_resource: Callable

    @property
    def closed(self):
        """宿主已经关闭点云缓存时停止分配。"""
        return self.is_closed()


@dataclass(frozen=True, slots=True)
class CloudRuntime:
    """当前运行内分配、派生和借用点云。所有派生均沿用宿主核定的内存预算。"""

    run_id: str
    policy: object
    budget: object
    storage_scope: ResourceScope
    borrow: Callable
    borrow_derivation: Callable
    borrow_profile_rows: Callable
    original_source: Callable
    parent_reference: Callable
    producing: Callable
    profile_source: Callable
    raster_source: Callable
    register_asset: Callable
    register_derived: Callable
    register_generated: Callable
    register_ordered: Callable
    register_source: Callable
    register_subset: Callable
    restoring: Callable
    source_point_count: Callable


@dataclass(frozen=True, slots=True)
class CloudFiles:
    """只读本项目核验过的源文件及资产块，写入仅限当前调用的导出目录。"""

    root_dir: Path
    stat_object: Callable
    open_read_snapshot: Callable
    write_immutable_stream: Callable


@dataclass(frozen=True, slots=True)
class CloudAssets:
    """借用当前项目的量测资源。"""

    storage: CloudFiles
    read: Callable
    version_key: Callable
    save_cloud: Callable


@dataclass(frozen=True, slots=True)
class CloudAccess:
    """点云读写、输入预览和受控的同机传输。输入和参数为节点独立副本。"""

    inputs: dict
    parameters: dict
    runtime: CloudRuntime
    policy: object
    service: CloudAssets
    project_id: str
    cancel: Callable
    handoff: Callable
    prepare_index: Callable
    inspect_image: Callable
    display_options: dict | None
    display: Callable | None
