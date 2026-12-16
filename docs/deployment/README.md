# 启动与部署

已有完整发行包时，直接按[发行包使用说明](quickstart/README.md)启动。构建发行包和从源码开发的步骤见下表。

## 入口

| 场景 | 文档 |
| --- | --- |
| 从源码完整启动开发环境 | [开发环境](development-environment.md) |
| 组装并启动发行包 | [生产环境](production-environment.md) |
| 准备或更换 Windows CPU、NVIDIA 随包 Python | [开发依赖](development-environment.md#windows-依赖) · [手动替换环境](production-environment.md#3-准备-bundled-python) |
| 0.1.10 发布前核对、3D 实样与 30 分钟运行 | [2026-12-14 验收记录](../operations/release-0.1.10-20261214.md) |
| Windows / Ubuntu CPU 三维离线包 | [CPU 离线发行](cpu-offline-release.md) |
| backend-service 参数与健康检查 | [backend-service](backend-service-startup.md) |
| Worker Supervisor、Profile 和 Topology | [backend-worker](backend-worker-startup.md) |
| inference daemon | [inference daemon](inference-daemon.md) |
| 数据库迁移与维护命令 | [维护命令](backend-maintenance.md) |
| bundled Python | [同目录 Python](bundled-python-deployment.md) |
| 发布 profile 与目录 | [运行时 profile](runtime-profiles.md) |
| 新机器首次验收 | [首次部署清单](full-first-deploy-checklist.md) |
| 同机点云调用与工件配方生成 | [点云调用工具](../../runtimes/clients/point_cloud/README.md#发行目录调用) |
| 桌面启动器构建、配置与发行 | [桌面启动器部署](desktop-launcher.md) |
| 桌面启动器分步实施与验收记录 | [详细实施步骤](../architecture/desktop-launcher-implementation.md) |

## 源码开发

开发环境使用 conda 中的 Python 和 Vite，不进入 `release/`：

```text
Alembic
  → backend-service（Uvicorn reload，创建主 LocalBuffer）
  → inference daemon（恢复并预热 Deployment）
  → backend.workers.supervisor（六个 Profile）
  → Vite
```

完整命令与停止顺序见 [开发环境](development-environment.md)。只启动 Uvicorn 和 Vite 是 API/UI 局部调试，不是完整业务链路。

## 生产发行

进入 `assemble-release` 输出的完整发行目录。Windows 运行 `start-amvision-full.bat`，Ubuntu 运行 `./start-amvision-full.sh`。默认监听 `0.0.0.0:5600`。只供本机使用时可给启动脚本传入 `--host 127.0.0.1`。完整步骤见[生产环境](production-environment.md)。

## 日志

发行日志位于 `logs/full-stack/`，按本地日期追加：

- `database-migration-YYYYMMDD.log`
- `inference-daemon-YYYYMMDD.log`
- `backend-service-YYYYMMDD.log`
- `backend-worker-<profile>-YYYYMMDD.log`
- `runtime-state.json`

跨日写入新的日志文件，避免单文件无限增长。排障顺序见 [运维文档](../operations/README.md)。

## 边界

- 项目运行时只支持64-bit进程；发行 profile 支持 Windows x64 CPU/NVIDIA 与 Ubuntu x64 CPU。backend、worker、Broker、独立运行时和仓库内.NET SDK不提供32-bit兼容、容量协商或降级路径。
- Ubuntu/WSL 验收与生产运行数据使用 Ubuntu 原生文件系统，包括数据库、对象存储、控制文件、IPC/LocalBuffer 目录及运行临时文件；不使用 `/mnt/c`、`/mnt/w` 等 DrvFS/9p Windows 挂载目录。源码和只读输入样本可保留在 Windows 盘，不自动迁移现有数据。CPU bundled 的独立验收见 [A12 记录](../development/3d-metrology-offline-release.md)，不扩称所有 Linux 平台认证。
- backend-service 不消费后台队列。
- 源码开发由 `python -m backend.workers.supervisor` 注入 Worker Topology；不要直接运行低层 `backend.workers.main`。
- 生产由发行包 full Supervisor 管理 daemon、service 和 Worker Profile。
- 发行包不依赖系统 Python、conda、Node.js 或外网 CDN。
- `release/<profile-id>/` 是组装产物；代码修改发生在源码目录，然后重新组装。
