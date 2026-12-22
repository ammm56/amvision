# release 首次部署检查清单

## 文档目的

本文档用于把 `release/<profile_id>/` 的首次部署验收步骤收敛到一页，按顺序覆盖 layout、service、worker、health、OpenAPI 文档和最小任务 smoke test。

## 适用范围

- 已通过 `assemble-release` 生成 `release/full-windows-x64-nvidia/` 或 `release/full-windows-x64-cpu/`
- 需要在一台新机器或新目录上完成首次可运行验证

## 执行前提

- 当前工作目录切到实际发行目录，例如 `release/full-windows-x64-nvidia/` 或 `release/full-windows-x64-cpu/`
- `python/` 下已经存在可执行 Python，并已安装 `app/requirements.txt` 中的依赖
- `config/backend-service.json`、`config/backend-worker.json` 已按现场路径和端口要求检查过一遍
- 准备一个体积较小的 zip 数据集样本，用于 DatasetImport smoke test

如果当前 `assemble-release` 已按标准 maintenance 配置执行，`frontend/` 应该已经被自动填充；`python/` 则应来自已有发布目录的保留回迁或事先准备好的 bundled Python。这里如果仍缺少 Python 或前端构建产物，优先回到 release 组装阶段排查。

## 0. 目录快照检查

先确认下面这些路径已经存在：

- `app/backend`
- `app/requirements.txt`
- `config/backend-service.json`
- `config/backend-worker.json`
- `launchers/maintenance/invoke-backend-maintenance.bat`
- `launchers/inference/start-inference-daemon.bat`
- `start-amvision-full.bat`
- `start_amvision_full.py`
- `stop-amvision-full.bat`
- `stop_amvision_full.py`
- `manifests/release-profiles/<profile_id>.json`
- `manifests/worker-profiles/dataset-import.json`
- `python/python.exe`
- `frontend/index.html`
- `frontend/runtime-config.template.json`（默认按当前服务地址响应）或显式 `frontend/runtime-config.json`

如果当前是 `full-windows-x64-nvidia`，还应存在：

- `tools/tensorrt`
- `tools/cudnn`

如果当前是 `full-windows-x64-cpu`，则不应存在 `tools/tensorrt` 和 `tools/cudnn`，`app/requirements.txt` 中也不应包含 TensorRT、`cuda-python` 或 `cuda-bindings`。

两个 Windows 包都应存在根目录 `README.md`、`python/python.exe`、`tools/ffmpeg/windows-x64/`，并且不应混入 Linux `.sh` launcher、`tools/ffmpeg/linux-x64/` 或 `python/bin/python3`。

如果目录结构不完整，先停止后续步骤，回到 release 组装阶段排查。

## 1. 先跑 layout 校验

```powershell
.\launchers\maintenance\invoke-backend-maintenance.bat -- validate-layout --output text
```

通过标准：

- `config`、`data`、`launchers`、`manifests/release-profiles`、`manifests/worker-profiles` 都能被识别
- 不出现缺目录、缺 manifest 或 Python 入口找不到的报错
- `valid=true`，命令退出码为 0
- `runtime.requirements_valid=true`
- CPU 包的 PyTorch 不带 CUDA。Windows NVIDIA 包的 PyTorch 和 torchvision 均为 cu130 构建，目标显卡通过卷积反向传播和 NMS 检查，TensorRT SDK wheel、Python 绑定、DLL 和 `trtexec` 完整版本一致。

如果这一步失败，优先检查：

- 当前终端工作目录是否就是实际发行目录
- `python/` 是否已经放到正确位置
- 根据发行清单 `provenance` 核对源码和脚本来源。手动替换 `python/` 后，使用包内解释器执行 `pip check` 并重新运行 `validate-layout`。
- 当前命令是否确实由这份发行目录的 `python/python.exe` 执行

## 2. 启动 backend-service

默认推荐直接执行 full 根目录一键启动，而不是手工分开起 service 和 worker。

在第一个终端执行：

```powershell
.\start-amvision-full.bat
```

通过标准：

- 根启动脚本保持常驻，不立即退出
- 控制台依次输出数据库迁移、inference daemon、backend-service 和多个 worker 的就绪结果
- `logs/full-stack/` 下出现 `database-migration-YYYYMMDD.log`、`inference-daemon-YYYYMMDD.log`、`backend-service-YYYYMMDD.log` 和各 Worker Profile 的当日日志

当前 service 只承担控制面，不消费任务队列；deployment 子进程由独立 inference daemon 托管；一键启动脚本会把当前 release profile 里的 worker 一起拉起。

## 3. 检查进程与业务就绪状态

在第二个终端执行：

```powershell
Invoke-RestMethod http://127.0.0.1:5600/api/v1/system/health
Invoke-RestMethod http://127.0.0.1:5600/api/v1/system/liveness
Invoke-RestMethod http://127.0.0.1:5600/api/v1/system/status
```

分别核对主服务健康、HTTP 进程和业务资源。`liveness` 的 `phase=ready` 表示 HTTP 已就绪。`status` 返回 HTTP 200 且 `ready=true` 表示当前要求运行的资源及可确定的依赖就绪。返回 503 时检查[服务状态](../api/system-status.md)中的阻塞项及启动日志。工作台已打开时仍需完成这些检查。

如果 health 不通，先只排查 service：

- 端口是否被占用
- `config/backend-service.json` 是否指向了无权限路径
- SQLite 文件和 `data/` 目录是否可写

## 4. 检查 OpenAPI 文档

在浏览器打开：

- `http://127.0.0.1:5600/docs`
- `http://127.0.0.1:5600/openapi.json`

通过标准：

- Swagger UI 能正常打开
- OpenAPI JSON 能返回 200
- `POST /api/v1/datasets/imports`
- `GET /api/v1/tasks/{task_id}`
- `GET /api/v1/tasks/{task_id}/events`

都已经出现在文档里。

交付异常检测功能时，另核对 `POST /api/v1/models/anomaly/training-tasks` 和 `POST /api/v1/models/anomaly/evaluation-tasks/from-model`。使用目标机的离线权重、实际部署和已知正常及异常样本，复验整图判定、热图、掩膜与结果回看。核对所用模型、档位、后端和阈值，详见[异常检测 API](../api/anomaly.md)。

## 5. 确认 worker 已经被一键启动脚本拉起

当前根目录脚本会默认拉起 release manifest 中声明的全部 worker。

通过标准：

- `logs/full-stack/backend-worker-dataset-import-YYYYMMDD.log` 已经生成
- `logs/full-stack/backend-worker-inference-YYYYMMDD.log` 等当前 profile 需要的目标 Worker 日志已经生成
- 根启动脚本控制台没有出现 worker profile 缺失、队列目录不可写或配置解析错误

如果需要定位某一个 Worker，使用设置页当前 Topology 明细和对应日期日志；不脱离 Supervisor 单独启动。

## 6. 执行最小任务 smoke test

推荐先做 DatasetImport，因为它同时覆盖文件上传、正式 TaskRecord 建立、队列落盘和 worker 消费。

如果当前数据库为空，服务首次启动会自动初始化默认本地用户；初始化数据由启动期默认用户初始化器写入数据库，不在 backend-service.json 中配置。执行 smoke test 时应填写当前环境实际 Bearer token。

### 方案 A：直接用 Swagger UI

在 `http://127.0.0.1:5600/docs` 中调用 `POST /api/v1/datasets/imports`，至少填写：

- header：`Authorization=Bearer <token>`
- form：`project_id=project-1`
- form：`dataset_id=dataset-1`
- form：`task_type=detection`
- form：`package=<一个 zip 文件>`

### 方案 B：直接用 curl

```bash
curl -X POST "http://127.0.0.1:5600/api/v1/datasets/imports" \
  -H "Authorization: Bearer <token>" \
  -F "project_id=project-1" \
  -F "dataset_id=dataset-1" \
  -F "task_type=detection" \
  -F "package=@sample.zip"
```

通过标准：

- 返回 `202 Accepted`
- 响应里能拿到 `dataset_import_id`
- 响应里能拿到 `task_id`
- `processing_state=queued`

## 7. 跟踪任务状态

拿到上一步返回的 `task_id` 后，继续查询：

- `GET /api/v1/tasks/{task_id}`
- `GET /api/v1/tasks/{task_id}/events`
- `GET /api/v1/datasets/imports/{dataset_import_id}`

建议检查顺序：

1. 先看 `GET /api/v1/tasks/{task_id}`，确认任务是否从 `queued` 进入 `running` 或 `succeeded`
2. 再看 `GET /api/v1/tasks/{task_id}/events`，确认 worker 已经写入事件流
3. 最后看 `GET /api/v1/datasets/imports/{dataset_import_id}`，确认导入状态不再停留在 `received`

通过标准：

- 任务状态至少能从 `queued` 推进到 `running`
- 正常情况下最终进入 `succeeded`，DatasetImport 进入 `completed`

如果任务一直停在 `queued`，优先检查：

- `start-amvision-full.bat` 所在终端是否仍在运行
- `logs/full-stack/backend-worker-dataset-import-YYYYMMDD.log` 是否出现启动异常
- `data/queue` 是否在 service 与 worker 之间共用同一目录
- `config/backend-worker.json` 是否被本地覆盖文件改掉了队列路径

## 8. 首次验收通过标准

下面五项同时满足时，可认为当前 release 首次部署通过最小验收：

1. `validate-layout` 通过
2. `start-amvision-full.bat` 常驻运行且 health 返回 `status=ok`
3. `/docs` 和 `/openapi.json` 正常可访问
4. 当前 release profile 中需要的目标 worker 已由根启动脚本拉起
5. 至少一个 DatasetImport 任务成功经历提交、入队、消费和状态推进

## 9. 停止整套进程

验收完成后，如果需要从另一个终端回收整套进程，执行：

```powershell
.\stop-amvision-full.bat
```

通过标准：

- stop 命令执行后，`start-amvision-full.bat` 所在终端退出
- `logs/full-stack/runtime-state.json` 被清理
- backend-service、inference daemon、各 worker 及其实际业务子进程均已退出
- `http://127.0.0.1:5600/api/v1/system/health` 不再响应，服务端口已释放
- backend-service 和各 worker 不再继续写入对应日志文件

如果 stop 返回非零退出码，状态文件会保留。此时不能直接删除状态文件或重复启动，应先根据输出中的 pid 排查仍存活的进程树。

## 持续运行与交付记录

记录源码修订、装配时间、发行配置、运行时和目标设备。使用目标发行包自带的 Python，按[本机消息通道验收](../development/local-message-channel-implementation.md)完成 30 分钟混合调用与资源检查，留存失败分类、延迟和资源变化记录。涉及三维测量的交付还需按现场工件核对测量值、有效性、单位和节拍。历史对照见[0.1.10 发布前验证](../operations/release-0.1.10-20261214.md)。

## 后续文档入口

- service 启动细节：`backend-service-startup.md`
- worker 启动细节：`backend-worker-startup.md`
- maintenance 命令：`backend-maintenance.md`
- full 发布目录结构：`runtime-profiles.md`
- DatasetImport 接口字段：`../api/datasets-imports.md`
