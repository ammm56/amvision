# API 与集成

本目录解释已公开 REST、WebSocket、ZeroMQ、Trigger Source 和 SDK 的调用语义。字段和 endpoint 的最终事实来源是 backend-service 当前生成的 `/openapi.json`；文档不手工复制一份容易失真的完整路由表。

## 软件许可信息

`GET /api/v1/system/diagnostics` 的 `about.license` 和 `about.license_spdx` 分别返回 `PolyForm Noncommercial License 1.0.0` 和 `PolyForm-Noncommercial-1.0.0`。这两个字段仅标识公开许可，不能用于判断某台设备是否已获商业授权。

新增的 `about.license_documents` 给出发行包根目录中的文件名。旧版本可能没有此字段。

| 字段 | 文件 |
| --- | --- |
| `original` | [LICENSE](../../LICENSE) 英文原文 |
| `translation_zh_cn` | [LICENSE.zh-CN](../../LICENSE.zh-CN) 中文参考译文 |
| `notice` | [NOTICE](../../NOTICE) 版权、商标和教学授权 |
| `commercial` | [COMMERCIAL_LICENSE.md](../../COMMERCIAL_LICENSE.md) 商业授权协议 |

## 开始调用

1. 按 [开发环境](../deployment/development-environment.md) 或 [生产环境](../deployment/production-environment.md) 启动完整服务。
2. 打开 `/docs` 或 `/openapi.json` 核对当前契约。
3. 完成本地登录或创建长期调用 token。
4. 初始化或选择 Project。
5. 按资源专题和示例发起调用。

鉴权、分页、错误和幂等规则见 [通用约定](conventions.md)。

## 平台

- [视觉服务运行状态与 .NET 同步查询](system-status.md)
- [本地鉴权](local-auth.md)
- [Project](projects.md)
- [通用任务列表与详情](tasks.md)
- [通信契约](communication-contracts.md)
- [WebSocket](websocket-usage.md)
- [SDK 配置包](sdk-config-packages.md)

## 数据集与模型

- [标注作业、草稿、自动标注与版本](annotations.md)
- [训练与转换任务提交回执](model-task-submissions.md)
- [DatasetImport](datasets-imports.md)
- [DatasetExport](datasets-exports.md)
- [资源删除与清理状态](resource-deletions.md)
- [模型部署实例导出与导入](model-deployment-transfers.md)
- [平台基础模型](platform-base-models.md)
- [Detection 训练、评估、转换、部署与推理](detection-training.md)
- [异常检测训练、标定、评估、转换与推理](anomaly.md)
- [模型评估报告与样本](model-evaluation-reports.md)
- [模型 Deployment SDK](model-deployment-sdks.md)

模型/任务组合以 [模型支持矩阵](../reference/models/support-matrix.md) 为准。

## Workflow

| 资源 | 文档 |
| --- | --- |
| Template、Application、Node Catalog | [Workflow](workflows.md) |
| 编辑态执行 | [Preview Run](workflow-preview-sessions.md) |
| 不可变发布物 | [App Version](workflow-app-versions.md) |
| 三维配方携资源搬运 | [配方资源包](workflow-cloud-packages.md) |
| 稳定生产实例 | [App Runtime](workflow-app-runtimes.md) |
| Runtime 只读画布显示 | [Runtime 预览监视](workflow-runtime-preview.md) |
| 同步和异步执行 | [Workflow Run](workflow-runs.md) |
| 量值与产品三态 | [判定结果契约](workflow-inspection-results.md) |
| 执行默认值 | [Execution Policy](workflow-execution-policies.md) |
| 外部触发 | [Trigger Source](workflow-trigger-sources.md) |
| .NET 调用 | [Workflow SDK](workflow-sdks.md) |

App Runtime 的 JSON、文本、图片、文件和多文件统一输入契约见 [Workflow App 输入契约](../architecture/workflows/app-inputs.md)。HTTP Runtime 支持六类输入，ZeroMQ/本机共享内存支持图片引用、JSON 值和文本；API 字段以当前 OpenAPI 为准。

revision、generation、worker epoch 和稳定 id 的内部设计见 [Workflow App 版本管理](../architecture/workflows/app-versioning.md)。

## 示例与调试

- `docs/api/examples/workflows/`：可直接提交的请求体。
- `docs/examples/workflows/`：可复用 Template/Application 源文档。
- [Postman 使用](postman/README.md)
- [full-chain collection 本地调试数据包说明](postman/local-debug-assets.md)：本地调试资产约定，仓库路径为 `docs/api/postman/local-debug-assets.md`。
- `docs/api/postman/detection-full-chain.postman_collection.json`
- `docs/api/postman/classification-full-chain.postman_collection.json`
- `docs/api/postman/segmentation-full-chain.postman_collection.json`
- `docs/api/postman/pose-full-chain.postman_collection.json`
- `docs/api/postman/obb-full-chain.postman_collection.json`

`01-*` 到 `15-*` 这些目录只覆盖 workflow/runtime 场景面；`12-*` 到 `15-*` 继续只表示 segmentation / classification / pose / OBB 的 workflow/runtime 使用面。完整模型业务链以根级 full-chain collection 为准。

Postman 调试资产位于 `data/files/postman-assets/`，不纳入 git；固定 id、token 和本地路径必须替换为当前环境值。

## 维护边界

- 不保存完整 endpoint 镜像、内部 Repository 细节、实施计划或会话记录。
- OpenAPI 变化同步更新对应专题、SDK contract test 和请求示例。
- 客户端按稳定错误码和结构化 `details` 分支，不解析中文 message。
- 列表调用显式处理 `offset`/`limit`，不能假设默认页包含全部资源。
