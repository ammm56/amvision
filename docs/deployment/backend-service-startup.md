# backend-service 启动

`backend-service` 提供 REST API、WebSocket、静态前端和平台控制面。它不消费数据集、训练、转换、评估或异步推理队列。

## 进程边界

正式完整拓扑：

- full Supervisor：数据库迁移、进程拓扑和恢复。
- inference daemon：DeploymentInstance 与推理进程。
- backend-service：API、Workflow 控制面、Trigger 和前端静态资源。
- six Worker Profiles：后台任务消费。

开发 API/UI 时可以单独启动 backend-service；完整源码开发还必须分别启动 inference daemon 和源码 Worker Supervisor。生产发行由 full Supervisor 统一启动。

## 配置

默认配置文件：

```text
config/backend-service.json
```

主要配置段：

- `app`
- `cors`
- `auth`
- `database`
- `dataset_storage`
- `queue`
- `training_telemetry`
- `workflow_runtime`
- `zeromq_trigger`
- `local_memory`
- `local_buffer_broker`
- `deployment_process_supervisor`
- `deployment_runtime_reconciler`
- `inference_daemon`

配置由 Pydantic 严格解析。删除或改名的字段不会被静默忽略；发现未知/旧字段时应修改配置，不增加双格式解析分支。

首轮部署恢复的并发上限由 `deployment_runtime_reconciler.startup_parallelism` 控制，范围为 1 到 8。仓库配置为 4，省略时为 2。逻辑处理器少于 16 个时最多 3 个，少于 8 个或可用内存不足 8 GiB 时最多 2 个。设备资源有限时可设为 1。进程总数、CPU 分配与设备租约限制继续生效。日常巡检保持单线程。

在部署实例详情、应用运行实例详情和触发入口详情中选择启动方式。修改后自动保存，下次启动生效。

| 启动方式 | 加载时机 | 适用场景 |
| --- | --- | --- |
| 随系统启动（默认） | 优先加载并完成预热，检查运行版本、模型通道和触发适配器后开放工作台 | 实时检测、外部程序开机即调用 |
| 后台恢复 | 工作台开放后开始恢复 | 低频调用、非关键应用 |

系统只恢复期望运行的实例和已启用的入口。必需触发依赖的应用、必需应用依赖的模型通道会优先恢复，即使它们设置为后台恢复。同一实例的其他后台入口仍延后启用。检查失败时查看 `/api/v1/system/status?details=true` 的阻塞项和服务日志。启动方式不改变 SDK 全局就绪范围。

`workflow_runtime.runtime_startup_parallelism` 限制同时恢复的工作流实例数量，取值 1 到 8，仓库配置为 4，未配置时为 2。与部署恢复采用相同的 CPU 和内存限制。单个实例内的模型加载并发仍由 `model_startup_parallelism` 控制。

已启用的触发入口优先恢复。系统按运行快照和节点声明区分同步与异步通道。对已停止的内置模型部署，只有显式配置 `auto_start_process=true` 的依赖允许随入口临时预热。预热不会把持久启动意图改为运行。将部署 ID 加入 `deployment_runtime_reconciler.manual_deployments` 后，停止状态下的部署需要手动启动。此设置同时约束工作流推理网关。依赖未就绪时，相关入口不打开，其他入口独立恢复。

部署子进程使用数据根目录下的 `cache/openvino` 保存本机编译缓存。可以通过 `AMVISION_OPENVINO_CACHE_DIR` 指定本机缓存目录。缓存不可用时按原参数编译。日志中 `model-load`、`first-dummy-inference` 和 `warmup` 分别记录模型加载、首次模拟推理和全部模拟预热。首次模拟推理已计入预热总时长。

## 开发态启动

从仓库根目录执行。

### 1. 激活环境

```powershell
conda activate amvision
```

### 2. 数据库迁移

```powershell
python -m alembic -c backend/alembic.ini upgrade head
python -m alembic -c backend/alembic.ini current
```

禁止用 `stamp`、`create_all()` 或删除数据库绕过 migration chain。

### 3. 启动服务

热重载：

```powershell
python runtimes/launchers/service/start_backend_service.py --app-root . --host 127.0.0.1 --port 5600 --reload
```

这条命令只启动 backend-service。它不会拉起独立 inference daemon 或后台任务 Worker；默认 daemon 配置下，未单独启动 daemon 时模型相关 health 可以处于降级状态。

不带 reload 的诊断：

```powershell
python runtimes/launchers/service/start_backend_service.py --app-root . --host 127.0.0.1 --port 5600
```

工业实时通信不启用 WebSocket permessage-deflate。标准 launcher 固定关闭并拒绝开启压缩；VS Code 调试配置与手工命令保持一致。浏览器可以在握手中提出压缩扩展，但服务端不协商该扩展。

Windows 标准 launcher 同时选择 `backend.service.infrastructure.http.windows_event_loop:create_loop`，处理 WinError 64 导致的监听丢失。当前支持 Windows Python 3.12.x。若诊断时直接执行 `python -m uvicorn`，必须显式传入 `--loop backend.service.infrastructure.http.windows_event_loop:create_loop --ws-per-message-deflate false`；只传关闭压缩参数不会启用 accept 修复。

`--reload` 只用于开发。性能、稳定性、进程恢复和 Workflow/Deployment 延迟测试至少不得启用 reload，并应按开发环境文档启动完整源码进程组。

### 4. 健康检查

```powershell
Invoke-RestMethod http://127.0.0.1:5600/api/v1/system/liveness
Invoke-RestMethod http://127.0.0.1:5600/api/v1/system/health
```

liveness 的 `phase=ready` 表示 HTTP 就绪，health 提供主 LocalBuffer 健康信息。分阶段启动时可用 `GET /api/v1/system/startup` 观察恢复进度。完整开发环境还应检查 daemon probe、Worker 心跳及 `GET /api/v1/system/status` 的业务就绪状态，详见[开发环境](development-environment.md)与[服务状态](../api/system-status.md)。

文档：

- `http://127.0.0.1:5600/docs`
- `http://127.0.0.1:5600/openapi.json`

### 5. 停止

在启动终端按 `Ctrl+C`，等待 lifespan 清理完成。

## 发行态启动

生产环境不单独启动 service：

```powershell
.\start-amvision-full.bat
```

full 启动器默认监听 `0.0.0.0:5600`，并统一启动 inference daemon、backend-service 和六个 Worker Profile。

显式指定 Windows venv 的 `--python-executable` 时，HTTP 身份检查允许受管转发进程启动 `pyvenv.cfg` 中唯一声明的基础解释器；仍要求 HTTP 服务属于该受管进程树、工作目录一致，并连续两次返回相同的就绪身份。缺失、相对路径或不匹配的解释器声明不会放行。默认开发环境仍为 Conda，发行仍使用同目录 Python；此兼容处理不增加系统依赖，也不改变进程组回收方式。

完整启动器和源码 Worker Supervisor 停止时，先发布当前 Topology 的 `stopping` 状态，让 Worker 停止领取任务并完成心跳、数据库和遥测清理。所有 Worker 共用最多 5 秒的自行退出窗口；全部退出后立即继续，不按 Profile 累加等待。超时仍使用原有进程组回收机制，不改变训练或转换任务的执行超时配置。该流程同时适用于 Conda 开发环境和同目录 Python 发行环境，无额外系统依赖或数据库迁移。

低层 service launcher：

```text
launchers/service/start-backend-service.bat
```

它只供 full Supervisor 编排或受控诊断，不负责数据库迁移、daemon、Worker Profile 和完整回收。

## 启动期顺序

数据库已经由 Supervisor/Alembic 升级后，FastAPI lifespan：

1. 读取并验证配置。
2. 构建 SessionFactory、ObjectStore、Queue、LocalBuffer 和应用服务。
3. 准备数据库和 seed 数据。
4. 启动主 LocalBufferBroker，确认数据面可用。full Supervisor 此时可以启动 inference daemon。
5. 并行初始化主缓冲区与节点目录、处理器。独立启动脚本在此期间装配 HTTP 路由，等待装配和基础恢复均成功后接收请求。
6. 开放登录和进度查询，启动部署管理、预览和消息组件。
7. 恢复必需的模型和工作流实例，按依赖分组核对每个触发入口。必需检查全部通过后开放工作台和业务写入。
8. 后台恢复其他资源。外部系统通过 `/api/v1/system/status` 确认完整业务就绪。

主数据面不依赖节点处理器，因而节点装配可以与 daemon 初始化重叠；Broker 就绪不代表 HTTP 或完整业务拓扑就绪。节点初始化失败同样进入统一资源清理，启动器在等待 daemon 期间发现 backend-service 退出会立即失败，不继续等待数据面超时。原有就绪预算保持不变。

该顺序适用于 Conda 源码开发和同目录 Python 发行，不增加服务或外部依赖；现有发行目录需要从源码重新组装后生效。启动日志以 `startup_phase_started` 标识进入阶段，`startup_phase` 保留成功耗时，`startup_phase_failed` 记录失败阶段与异常类型；目录元数据和 handler 注册分别计时。

关闭时按依赖逆序停止 Trigger、Workflow worker、dispatcher、broker 和数据库 engine。

## 单实例和 LocalBufferBroker

同一 `local_memory.root_dir` 下的 `local-buffer-main` 只能有一个有效 broker。开发态重复启动相同工作区的标准 Uvicorn 入口时，可按配置验证并接管较早实例；正常操作仍应优先在原终端优雅停止。

自动接管不是通用进程清理器，也不替代 full Supervisor 的状态文件。并行 backend-service 必须使用不同端口、数据库、队列和 LocalBuffer 根目录。

## 诊断

设置页的运行状态同时读取 `GET /api/v1/system/status` 与需要 `auth:read` 的 `GET /api/v1/system/diagnostics`。前者的结构化 503 正文描述未就绪状态，繁忙和长任务本身不代表未就绪。刷新失败时页面保留各自最后一次快照和检查时间。

Python 运行时的「重新检查」请求 `GET /api/v1/system/diagnostics?probe_imports=true`。它使用服务自己的解释器（开发环境为 conda，发行环境为同目录 Python），逐个检查已安装的 `torch` 和 `tensorrt`，单项限时 20 秒。同一服务进程只并行处理一组导入检查，其余请求返回 `busy`。依赖记录可附带 `required`、`import_status` 和 `import_error`。普通诊断只读取依赖安装信息。GPU 和 CUDA 状态独立报告 `probe_state`，区分可用、未检测到设备、未探测和探测失败。检查不安装依赖，显卡驱动仍由操作系统提供。

### health 不通

- 检查端口占用。
- 查看配置 JSON 与路径权限。
- 查看 Alembic migration 日志或开发终端。
- 检查 SQLite/WAL 文件是否可写。
- 检查 broker 锁是否属于另一个有效实例。

### health 正常但任务不推进

单独 service 不消费队列。源码开发必须运行 `python -m backend.workers.supervisor`，生产环境必须运行 full Supervisor；同时检查目标 Worker Profile 心跳。

### Deployment 不可用

检查 inference daemon 状态和 probe。不要在 backend-service 中启动第二套 embedded deployment owner。

### Workflow/Trigger 启动失败

检查 bundle journal、Application lifecycle、Runtime revision/generation、worker instance 和 Trigger recovery 错误。启动期恢复失败不能通过删除 runtime 文件或状态记录绕过。

### 实例已停止，但节点包仍提示资源占用

服务启动、实例停止、重新启动、切换版本及节点包变更检查时，会复核未收到停机回执的实例。系统核对原进程组的回收结果，或根据上次开机的运行事件核对版本、快照和进程身份。确认任务、触发监听及相关节点包资源均已释放后，记录运行事件 `runtime.shutdown_recovered`。

证据不足或资源仍被占用时，保留阻止原因。可先检查对应实例的运行事件和服务日志，停用仍在监听的触发入口后重试。记录沿用现有日志管理和清理方式，排查完成前请保留相关事件。

## 相关文档

- [开发环境启动](development-environment.md)
- [Worker Topology](backend-worker-startup.md)
- [inference daemon](inference-daemon.md)
- [数据库与维护](backend-maintenance.md)
- [后端架构](../architecture/platform/backend-service.md)
