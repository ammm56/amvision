# 源码开发

[平台架构](../architecture/system-overview.md) · [工程结构](../architecture/project-structure.md) · [节点扩展](../nodes/README.md) · [贡献与来源](../legal/README.md)

## 环境与启动

使用 Python 3.12 的 Conda 环境。按目标运行时选择依赖文件。CPU 使用 `requirements_cpu.txt`，NVIDIA 使用 `requirements.txt`，本地 TensorRT SDK 的 Python 绑定、DLL 和 trtexec 需同版。系统依赖与安装细节见[开发环境](../deployment/development-environment.md)和[发行环境](../deployment/production-environment.md)。

```powershell
conda activate amvision
python -c "import sys; print(sys.version); print(sys.executable)"
Set-Location frontend/web-ui
npm ci
Set-Location ../..
```

完整链路按数据库迁移、backend-service、inference daemon、Worker Supervisor、Vite 的顺序启动。主服务先创建本机缓冲区，推理守护进程再恢复部署实例。仅运行 API 和 Vite 时后台任务不会推进。各终端命令见[启动顺序](../deployment/development-environment.md#启动顺序)。

## 检查与迁移

在已配置的开发环境中，从仓库根目录执行后端检查。数据库操作前应核对目标环境并备份必要数据。

```powershell
python -m ruff check backend custom_nodes tests
python -m pytest --collect-only -q
python -m pytest
python -m alembic -c backend/alembic.ini current
python -m alembic -c backend/alembic.ini check
```

表结构变更应包含 Alembic revision，核对空库升级、历史数据、索引、外键及降级边界。详见 [Python 检查](python-code-checks.md)和[跨数据库迁移](workflow-app-version-cross-database-migrations.md)。pytest 默认使用 `.tmp/pytest`，并行验证使用独立子目录。进程退出后清理本次生成的临时文件。

```powershell
Set-Location frontend/web-ui
npm run typecheck
npm run test:unit
npm run build
npm run test:e2e
Set-Location ../..
```

## 按模块查找

| 模块 | 实现与验证 |
| --- | --- |
| 工作台 | [页面规范](../design/frontend/README.md) · [用户权限](user-access.md) · [权限验收](user-access-acceptance.md) |
| 标注与数据集 | [标注工作台](../design/frontend/annotation-pages-design.md) · [样本管理](dataset-sample-management.md) · [格式](../reference/datasets/README.md) |
| 模型 | [支持矩阵](../reference/models/support-matrix.md) · [模型验证](model-validation.md) · [部署迁移](model-deployment-import-export.md) · [异常检测第一批实施与验证](anomaly-detection-implementation-plan.md) · [第二批实施与验证](anomaly-detection-batch2-plan.md) |
| 工作流 | [编辑器](../architecture/workflows/editor.md) · [应用输入](../architecture/workflows/app-inputs.md) · [运行结果显示](../architecture/workflows/runtime-display.md) |
| 节点实现 | [核心节点、自定义节点及工作流执行代码核对](workflow-node-code-map.md) |
| 工业测量 | [二维连接器](connector-inspection-2d.md) · [三维测量当前范围与专题索引](3d-metrology-remaining.md) · [工件主流程](3d-metrology-mainflow.md) |
| 工业相机 | [海康 MVS 节点包使用说明](../../custom_nodes/hikrobot_mvs_nodes/README.md) · [多光源拍摄](hikrobot-mvs-camera.md) · [曝光与拍摄 ROI](hikrobot-mvs-parameters.md) · [常连接与异常恢复设计](hikrobot-mvs-connection-lifecycle.md)（默认按 Run 连接，正式 Runtime 可选常连接，支持节点预连接、断线重连、设备监控和调试交接） |
| 运行时 | [任务执行](../architecture/platform/task-execution.md) · [结构化消息](local-message-channel-implementation.md) · [共享缓冲区](shared-memory-data-plane-reliability-implementation.md) |
| 发行验证 | [部署与启动](../deployment/README.md) · [0.1.10 验收边界](../operations/release-0.1.10-20261214.md) |

公开契约变更应同步更新文档、迁移说明和对应测试。阶段性报告中的版本号、节点数量、性能与测试范围仅适用于其记录的构建。
