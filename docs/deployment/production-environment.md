# Windows / Ubuntu 发行与生产启动

## 节点 SDK 与预装包

装配前按[开发环境](development-environment.md)安装 `requirements_nodes.txt`。CPU 与 NVIDIA 均从源码装配 SDK 运行模块、共用库和两个独立官方 ZIP。发行程序从 `app` 导入模块，不依赖作者示例、开发机可编辑安装或系统 Python。现场模型、驱动和额外运行库按各包清单核对。

首次初始化新安装库时使用 `app/official-node-packs` 中的系统业务和工作台界面包。已有安装库不会被重新预装。缺少时通过「节点 → 安装节点包」选择相应 ZIP，核对依赖并启用。已有应用不会自动切换版本。详见[节点包进度](../nodes/node-pack-progress.md)。

当前可交付 profile：

- `full-windows-x64-cpu`
- `full-windows-x64-nvidia`
- `full-ubuntu-x64-cpu`

Ubuntu CPU 已接入同一装配器与 full Supervisor；原生库、同目录 Python 和操作步骤见 [CPU 离线发行](cpu-offline-release.md)。Ubuntu NVIDIA 仍为预留。以下桌面 EXE 与 PowerShell 示例仅适用 Windows。

Windows 文件存储当前验证为支持 FileRenameInfoEx / POSIX 替换语义的本地 NTFS；网络共享、其他文件系统或旧系统需单独验证。Bundled Python 通过标准库 ctypes 调用 kernel32，无新增 DLL 或 pip 依赖。文件并发与故障处理见[文件替换验证](../operations/windows-file-replace-audit-20260918.md)。

以下 CPU/NVIDIA 完整装配命令包含桌面启动器，构建、托盘生命周期和配置见 [amvar launcher 部署](desktop-launcher.md)。完整装配省略 `--launcher-publish-dir` 时不会生成桌面 EXE。已有用户数据的目录不能整目录重建。

## 1. 准备构建环境

从仓库根目录执行：

```powershell
conda activate amvision
python -c "import sys; print(sys.version); print(sys.executable)"
Set-Location frontend/web-ui
npm ci
Set-Location ../..
```

当前 Windows 发行及验证使用 Python 3.12.x；HTTP accept 适配会拒绝未经验证的其他 Python 主次版本。Node.js 要求以 `frontend/web-ui/package.json` 为准。
CPU 和 NVIDIA requirements 均锁定 `uvicorn[standard]==0.48.0`，与 Windows HTTP loop factory 的发行校验一致。准备 bundled Python 时按对应 requirements 安装，不单独升级 Uvicorn；旧环境若带入其他版本，需在新的发行目录中修正并重新执行 `validate-layout`。
`assemble-release` 会执行正式 `npm run build`，不需要预先手工生成 `dist/`；这里的 `npm ci` 只负责按 lockfile 准备构建依赖。

## 2. 组装发行目录

首次装配前，先按[第 3 节](#3-准备-bundled-python)将验证过的 Python 环境放入对应目录。已放好且依赖未变时直接执行装配命令。

| 发行目录 | 预放环境 | 解释器位置 |
|---|---|---|
| Windows NVIDIA | `amvision` | `release/full-windows-x64-nvidia/python/python.exe` |
| Windows CPU | `amvision_cpu` | `release/full-windows-x64-cpu/python/python.exe` |

目标目录不存在、为空或仅含 `python/` 时，使用下方命令，无需 `--force`。预放环境保留在原位。没有预放环境时，装配器只建空的 `python/` 占位目录，交付前仍需补齐并校验。

先在仓库根目录发布启动器。构建机需要 .NET 10 SDK，并将 Fixed Version WebView2 x64 解压到 `runtimes/third_party/webview2/win-x64/`，目录直接包含 `msedgewebview2.exe`。

```powershell
$launcherPublishDirectory = Join-Path (Get-Location) ('launcher/bin/publish/win-x64-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
./launcher/publish-win-x64.ps1 -OutputDirectory $launcherPublishDirectory
```

成功后在同一终端选择所需 profile；两个 profile 可复用此次启动器输出。

CPU：

```powershell
python -m backend.maintenance.main assemble-release --profile-id full-windows-x64-cpu --release-root .\release --launcher-publish-dir $launcherPublishDirectory --output text
```

NVIDIA：

```powershell
python -m backend.maintenance.main assemble-release --profile-id full-windows-x64-nvidia --release-root .\release --launcher-publish-dir $launcherPublishDirectory --output text
```

组装会先构建前端，再复制当前 backend、config 模板、Node Pack、前端 `dist`、launcher、manifest 和对应 runtime 工具。`release/<profile-id>/app/` 是生成结果，不能直接修改。前端构建失败时不会进入本轮发行目录覆盖步骤。

输出根包含 `amvar.launcher.exe`，启动器依赖位于 `launcher/`。

**重建已有构建输出**时，先停止相关进程。确认旧输出可清除后，在上方对应命令末尾追加 `--force`。该选项保留 `python/` 和 `launcher/config/launcher.json`，其余内容重新装配。含用户数据或现场日志的目录应另选输出位置。

## 3. 准备 bundled Python

Windows 构建机按[开发依赖](development-environment.md#windows-依赖)准备并验证 Python 3.12 x64 环境，包含三维节点依赖。NVIDIA 使用 `amvision`，CPU 使用 `amvision_cpu`。

1. 首次装配前准备环境。若已预放且依赖未变，直接执行第 3 步。仅在更换环境时退出启动器、停止服务，将旧 `python/` 整体移到发行目录外备份。
2. 激活对应环境，用 `python -c "import sys; print(sys.prefix)"` 确认来源。手动将该目录的全部内容复制到空的 `release/<profile-id>/python/`。不要在旧文件上合并，也不要多套一层环境目录。
3. 从对应发行根目录执行下列检查。检查通过后，从仓库根目录执行第 2 节的装配命令，最后按第 4 节校验。已完成装配且仅替换同版本 Python 环境时可直接校验。

```powershell
.\python\python.exe -I -m pip check
.\python\python.exe -I -c "import sys, torch, torchvision; print(sys.executable, torch.__version__, torchvision.__version__, torch.version.cuda)"
```

CPU 预期为 `2.12.1+cpu`、`0.27.1+cpu` 和 `None`。NVIDIA 预期为 `2.12.1+cu130`、`0.27.1+cu130` 和 `13.0`。目标机不依赖系统 Python 或 Conda。`--force` 保留原有 `python/`，不会同步开发环境。

### Windows NVIDIA 运行库

| 组件 | 版本及来源 |
|---|---|
| PyTorch / torchvision | 2.12.1+cu130 / 0.27.1+cu130，使用 PyTorch 自带 cuDNN |
| CUDA Toolkit | 基线为 13.0 Update 2，系统单独安装。发行包不复制 Toolkit |
| TensorRT | [10.16.1.11 Windows CUDA 13.0～13.2 ZIP](https://developer.nvidia.com/tensorrt/download/10x)，整体使用同一 SDK 的 bin、doc、python |
| 独立工具的 cuDNN | [9.21.1.3 CUDA 13.x](https://docs.nvidia.com/deeplearning/cudnn/backend/v9.21.1/reference/support-matrix.html)，仅装配 `bin/13.2/x64` |
| CUDA Python | `cuda-python==13.0.3` 和 `cuda-bindings==13.0.3` |

构建机从 `runtimes/tensorrt_bin/` 和 `runtimes/cudnn_dll/` 装配到 `tools/tensorrt/` 和 `tools/cudnn/`。现场使用 GPU 时需准备兼容驱动和独立工具需要的系统运行库。CPU 版无需这些资产。

### Windows NVIDIA 训练验证

在目标显卡上从发行根目录运行以下检查。

```powershell
.\python\python.exe -I -c "import torch; print(torch.cuda.get_arch_list(), torch.cuda.get_device_name(0), torch.ones(2, device='cuda:0').sum().item())"
```

RTX 5060 的架构列表应含 `sm_120`，核对设备名称与计算结果 `2.0`。多卡机器按实际训练卡修改设备编号。

Windows Python 进程使用 PyTorch 自带的 cuDNN。外部 cuDNN 目录只供独立工具使用，避免将其加入系统 PATH。混用不同版本的子库会导致卷积报 `CUDNN_STATUS_SUBLIBRARY_VERSION_MISMATCH`，即使简单张量运算正常。升级旧包需同步更新启动脚本和后端。TensorRT SDK 和 CUDA Python 保持各自版本约束。默认 ONNX Runtime 使用 CPU，GPU 推理可选 TensorRT。

交付前在目标机执行下方布局校验、短训练、转换和部署推理。保留原模型和 ONNX，在目标环境新建 TensorRT 转换任务，核对输出后再切换部署。跨显卡架构迁移时不要直接复用旧引擎。

## 4. 校验布局

从仓库根目录进入发行目录。已在发行根目录时跳过 `Set-Location`。

```powershell
Set-Location release/full-windows-x64-cpu
.\launchers\maintenance\invoke-backend-maintenance.bat -- validate-layout --output text
```

NVIDIA 环境替换为对应目录。布局校验失败必须修正发行资产，不能通过删除 manifest 或绕过 launcher 启动。

该命令使用发行包自己的 Python 校验目录、Python 3.12/Windows x64、requirements 直接依赖和目标 accelerator。CPU 包必须使用 CPU-only PyTorch。NVIDIA 包必须能访问 CUDA/cuDNN，且 SDK wheel、Python 绑定、核心 `nvinfer` DLL 和 `trtexec` 的完整版本一致，包含构建号。失败时退出码为非零。

## 5. 启动完整服务

完成布局和运行时校验后，双击发行根的 `amvar.launcher.exe`，或运行：

```powershell
.\amvar.launcher.exe
```

启动器默认启动并管理本次创建的完整服务，工作台地址为 `http://127.0.0.1:5600`。随系统启动的模型部署、应用运行实例和触发入口就绪后开放工作台，设为后台恢复的其余资源随后加载。生产调用前应检查[业务就绪状态](../api/system-status.md)。已有外部服务时只连接。关闭窗口隐藏至托盘，托盘“退出”才会停止本次启动的服务并退出。只连接第三方服务可将 `launcher/config/launcher.json` 中 `manage_service` 设为 `false`。

需要终端方式运行时使用以下脚本，不需要同时启动两种入口：

```powershell
.\start-amvision-full.bat
```

默认监听地址为 `0.0.0.0`，默认端口为 `5600`。只有需要改变监听范围或端口时才传 `--host`、`--port`。

full 脚本通过 service launcher 默认选择 `--ws wsproto`，固定传入 `--ws-per-message-deflate false`，同时启用 Windows HTTP accept 修复所用的专用事件循环。`wsproto==1.3.2` 随 Python 依赖一起分发；服务端不协商 WebSocket 数据压缩，保留发送背压。无需给 `start-amvision-full.bat` 或桌面启动器追加这些 Uvicorn 参数；full 脚本不提供它们的透传入口。生产不启用 `--reload`，API 保持单进程，Preview 和正式 Workflow 使用各自执行进程。已有发行包需要重新 assemble 才包含更新后的 launcher，单纯重启旧包不会更新脚本。

full 启动器的 `--worker-ready-timeout-seconds` 默认值为 120 秒，仅用于等待每个 worker 完成初始化并报告就绪，不改变推理、Trigger 或 Workflow 调用超时。CPU 和 NVIDIA 发行包共用后端进程管理代码。受管子进程完成归属登记后再加载业务入口，空闲 Worker 按需加载训练和后处理依赖。进程登记成功不代表模型已就绪，验收时仍须检查部署恢复、预热结果和全部 Worker 心跳。更新后端代码后，需要为相应发行目录重新执行 `assemble-release`。

默认发行保留 `frontend/runtime-config.template.json`，Backend 按浏览器当前请求来源返回 `/runtime-config.json`，API/WebSocket 随实际端口和 HTTP/HTTPS 协议变化，不改写静态文件。这样同机多个发行实例不会因固定的 `5600` 地址而误连。需要前后端独立地址时，组装前显式提供 `runtime-config.json`；显式配置保持原值。

源码开发态由 Backend 托管 `frontend/web-ui/dist` 时沿用相同的模板响应规则；已有 `runtime-config.json` 或 `runtime-config.local.json` 优先使用显式地址。发行组装不隐式携带开发态 local 配置，Vite 开发态的独立后端地址配置不受影响。

完整启动需要通过以下检查。部署预热、HTTP 身份核对与部分 Worker 初始化可以重叠。

1. Alembic `upgrade head`，SQLite schema 变化前创建一致性备份；
2. backend-service 启动，独立 probe 确认主 LocalBufferBroker owner/layout 可用；
3. inference daemon 恢复并预热 Deployment，通过完整 mmap ready/probe。预热期间日志显示首轮已就绪数和目标数。`--service-ready-timeout-seconds` 默认 120 秒，在此阶段只计算连续无进展时间。只有首轮已就绪数创新高才重置计时，重复心跳、失败和重试均不重置。桌面启动器的等待提示仍由 `startup_timeout_seconds` 控制；
4. backend-service 连续两次通过 liveness，就绪响应的进程身份与受管服务匹配；
5. 六个 Worker Profile 启动并通过本次启动的心跳检查。有部署已就绪、HTTP 身份核对通过且启动并发配置允许时，数据集导入、导出、训练、转换和评估可提前启动。批量推理等待推理守护进程完整就绪；
6. 写入 `logs/full-stack/runtime-state.json`。

任一关键步骤失败都会回收已经启动的组件并返回非零。启动完成后 full Supervisor 持续检查 HTTP liveness 和服务身份，确认故障后按现有恢复策略处理，不仅检查进程是否存活。根脚本保持前台运行；直接按 `Ctrl+C` 会按逆序停止进程树。

## 6. 验收

```powershell
Invoke-RestMethod http://127.0.0.1:5600/api/v1/system/liveness
Invoke-RestMethod http://127.0.0.1:5600/api/v1/system/health
```

liveness 的 `phase` 应为 `ready`；health 中主 LocalBufferBroker 应健康。二者不代替模型推理和业务任务验收。

同时核对：

- `http://127.0.0.1:5600/docs` 可用；
- 发行静态前端可加载并完成登录/bootstrap；
- Settings 服务页显示 daemon、service 和六个 Profile healthy；
- `runtime-state.json` 中 pid、创建时间、命令行和日志路径完整；
- 当天已创建 `*-YYYYMMDD.log`；
- 数据集/训练/转换/评估/异步推理中至少一个目标 smoke 能从 queued 到终态；
- 目标 Deployment 和 Workflow Runtime 能 start、health、invoke、stop。

新机器完整清单见 [首次部署](full-first-deploy-checklist.md)。

## 7. 停止

在发行目录的另一终端执行：

```powershell
.\stop-amvision-full.bat
```

stop 会先写入绑定当前根进程完整身份的优雅停止请求，由 full Supervisor 关闭自动恢复并统一回收 Worker、backend-service 和 inference daemon。等待超时后先封闭归属登记并停止已核实的调度 owner，再按登记的受管组回收，不使用父子快照或 PID-only 降级。只有全部组退出才删除 runtime state 和停止请求；返回非零时保留状态和归属用于核对和重试。升级顺序与平台边界见[进程归属与恢复准入](../architecture/platform/process-ownership.md)。

不要手工删除 `runtime-state.json`、只按 PID 杀进程或直接运行低层 Worker 来绕过失败。

## 日志

```text
logs/full-stack/
├─ database-migration-YYYYMMDD.log
├─ inference-daemon-YYYYMMDD.log
├─ backend-service-YYYYMMDD.log
├─ backend-worker-<profile>-YYYYMMDD.log
└─ runtime-state.json
```

同一天持续 append 到当天文件；本地日期变化后的第一段输出切换到新文件。日志和排障见 [完整发行栈排障](../operations/release-full-troubleshooting.md)。

## 发行内容边界

- 包含应用代码、配置模板、前端、Node Pack、launcher、manifest 和 profile 对应 runtime 工具；
- 不包含开发数据库、Project/Dataset/Workflow 业务数据、预训练权重或本地调试文件；
- `data/` 初始为空，由目标环境初始化；
- NVIDIA driver 和明确列出的系统依赖不随包复制；
- 源码更新后必须重新 build/assemble/validate，不在发行目录打补丁。

相关文档：[发布 Profile](runtime-profiles.md)、[Backend Service](backend-service-startup.md)、[Worker Topology](backend-worker-startup.md)、[Inference Daemon](inference-daemon.md)。
