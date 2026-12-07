"""任务仓储的查询条件和分页结果，不依赖数据库方言。"""

from dataclasses import dataclass, field

from backend.service.domain.tasks.task_records import TaskRecord, TaskRecordState


# 精简列表的进度与业务详情入口字段，供读取模型和响应构造共同使用。
TASK_LIST_PROGRESS_KEYS = ("percent", "progress_percent", "progress")
TASK_LIST_ROUTING_KEYS = (
    "dataset_import_id", "source_import_id", "dataset_export_id", "source_export_id",
    "task_type", "model_task_type", "source_task_type",
)


@dataclass(frozen=True)
class TaskListItem:
    """只供列表读取的任务投影，不作为可持久化的 TaskRecord。

    标识、归属、时间、状态和错误字段保持原任务含义；task_spec、metadata、
    result 仅含详情入口线索，progress 仅含列表进度。task_spec 不向列表公开，
    仅供解析跳转入口；执行规格与 publication reservation 不在此模型内。
    """

    task_id: str
    task_kind: str
    project_id: str
    display_name: str = ""
    created_by: str | None = None
    created_at: str = ""
    parent_task_id: str | None = None
    resource_profile_id: str | None = None
    worker_pool: str | None = None
    state: TaskRecordState = "queued"
    current_attempt_no: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    error_message: str | None = None
    task_spec: dict[str, object] = field(default_factory=dict)
    metadata: dict[str, object] = field(default_factory=dict)
    progress: dict[str, object] = field(default_factory=dict)
    result: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class TaskListFilters:
    """任务筛选条件。

    project_ids 是已经授权的项目集合，空集合不返回任何任务。其余字段均使用
    精确匹配；None 表示不筛选。source_import_id 优先读取 task_spec 中的
    dataset_import_id，仅当缺失或为 None 时读取 metadata.source_import_id。
    """

    project_ids: tuple[str, ...]
    task_kind: str | None = None
    state: str | None = None
    worker_pool: str | None = None
    created_by: str | None = None
    parent_task_id: str | None = None
    dataset_id: str | None = None
    source_import_id: str | None = None


@dataclass(frozen=True)
class TaskListPage:
    """任务当前页及相同筛选条件下的总数。"""

    items: tuple[TaskRecord | TaskListItem, ...]
    total_count: int
