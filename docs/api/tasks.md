# 通用任务列表与详情

`GET /api/v1/tasks` 要求 `tasks:read` 权限。显式 `project_id` 必须可访问；未指定项目时查询主体授权的项目集合，拥有全项目权限的主体仍需显式选择项目。列表按 `created_at`、`task_id` 降序排列，支持通用 `offset`、`limit` 与分页响应头。

## 列表精简模式

API v1 新增可选参数 `compact`，默认 `false`，保留既有响应内容。前端任务目录使用 `compact=true`，减少首屏下载、JSON 解析和状态存储负载。

```http
GET /api/v1/tasks?project_id=project-1&offset=0&limit=50&compact=true
```

精简模式保持响应结构、任务状态、时间、权限范围、分页总数、`detail_target` 和 `status_path` 不变，仅投影下列对象：

| 对象 | 保留的字段 |
| --- | --- |
| `progress` | `percent`、`progress_percent`、`progress` |
| `metadata`、`result` | `dataset_import_id`、`source_import_id`、`dataset_export_id`、`source_export_id`、`task_type`、`model_task_type`、`source_task_type` |

不存在的字段不会补入对象，显式 `null` 和原 JSON 值类型保持不变。训练指标、推理样本、结果数组和配置等其他负载不在精简列表中返回。`detail_target` 保持原有解析规则，从任务规格、元数据和结果中的路由线索确定，路由线索同时保留供历史数据回退使用。客户端不应把精简列表对象当作完整详情。

筛选参数 `task_kind`、`state`、`worker_pool`、`created_by`、`parent_task_id`、`dataset_id` 和 `source_import_id` 与默认模式一致。`source_import_id` 优先匹配任务规格中的 `dataset_import_id`，仅在缺失或为 null 时回退元数据。

## 详情与事件

`GET /api/v1/tasks/{task_id}` 返回完整进度、结果、元数据和 `task_spec`；不受列表精简模式影响。默认不携带历史事件，需要时传 `include_events=true` 或分页读取 `GET /api/v1/tasks/{task_id}/events`。状态订阅见 [WebSocket 使用](websocket-usage.md)。

此变更是 v1 的可选查询能力，不更改已有客户端的默认响应，也不改变数据库结构。
