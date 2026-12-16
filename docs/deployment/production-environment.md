# Windows / Ubuntu 发行与生产启动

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

### 已有同版本 Windows NVIDIA 目录

仅更新 Python 后端、启动脚本、依赖清单和随包说明时，先退出桌面启动器，停止服务，备份配置和数据。确认包内已具备第 3 节的 CUDA 13 SDK、cuDNN 和 Python 依赖。旧 CUDA 12 目录需要完整装配，增量更新不替换 GPU 工具。然后在源码仓库根目录运行以下命令。

```powershell
conda activate amvision
python -m backend.maintenance.main assemble-release --profile-id full-windows-x64-nvidia --release-root .\release --refresh-runtime --output text
```

更新过程会检查进程占用、产品版本和后端文件清单，仅替换有差异的运行文件，随后用包内 Python 执行 `validate-layout`。检查 `valid: True` 和 `updated_files`。更新或校验报错时会尝试还原被替换的文件。命令不安装依赖，不复制 Python，不重建前端，不改动桌面程序、配置、节点包和业务数据。

此操作仅用于同版本构建目录的运行文件修复，不能与 `--force` 或 `--launcher-publish-dir` 同用。跨版本、后端文件增删、数据库迁移或更换前端、节点、SDK 和桌面程序时，在新目录完整装配。

### 完整装配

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

输出根包含 `amvar.launcher.exe`，启动器依赖位于 `launcher/`。目标已存在时，请另选空的输出根目录。可选的 `--force` 仅用于重建可丢弃的构建输出，仅保留既有 `python/` 和 `launcher/config/launcher.json`。首次生成只创建 Python 占位目录，需继续完成依赖准备和校验。

## 3. 准备 bundled Python

把与 profile、依赖锁一致的 Windows x64 Python 3.12.x 环境放到：

```text
release/<profile-id>/python/python.exe
```

目标机不依赖系统 Python 或 conda。详细步骤见 [Bundled Python](bundled-python-deployment.md)。

NVIDIA profile 还必须核对：

- 目标机 NVIDIA driver；
- `tools/tensorrt/`、`tools/cudnn/`；
- bundled Python 中 TensorRT wheel 与 `tools/tensorrt/bin` DLL 同版本；
- CUDA Toolkit 等不能随包提供的系统依赖。

### Windows NVIDIA 运行库

| 组件 | 版本及来源 |
|---|---|
| PyTorch / torchvision | 2.12.1+cu130 / 0.27.1+cu130，使用 PyTorch 自带 cuDNN |
| CUDA Toolkit | 开发和验收使用 13.0 Update 2，系统单独安装。发行包不复制 Toolkit |
| TensorRT | [10.16.1.11 Windows CUDA 13.0～13.2 ZIP](https://developer.nvidia.com/tensorrt/download/10x)，整体使用同一 SDK 的 bin、doc、python |
| 独立工具的 cuDNN | [9.21.1.3 CUDA 13.x](https://docs.nvidia.com/deeplearning/cudnn/backend/v9.21.1/reference/support-matrix.html)，仅装配 `bin/13.2/x64` |
| CUDA Python | `cuda-python==13.0.3` 和 `cuda-bindings==13.0.3` |

开发环境激活 `amvision` 后使用 `python` 和 `runtimes/tensorrt_bin/python/`。发行环境从发行根目录使用以下命令。SDK wheel 对应依赖清单中的 `tensorrt-cu13`，选择 SDK 时跳过清单中的这个包，避免两个分发包同时管理同名模块。

```powershell
.\python\python.exe -m pip install cuda-python==13.0.3 cuda-bindings==13.0.3
.\python\python.exe -m pip install --force-reinstall --no-deps .\tools\tensorrt\python\tensorrt-10.16.1.11-cp312-none-win_amd64.whl
.\python\python.exe -m pip check
```

已有专用环境迁移时，先确认其他包不再依赖 CUDA 12，再卸载 `tensorrt-cu12`、`tensorrt-cu12-bindings`、`tensorrt-cu12-libs` 和 `nvidia-cuda-runtime-cu12`，最后安装 SDK wheel。两种 SDK 的构建号相同，发行校验还会检查核心 DLL 的 NVRTC 引用。现场按实际功能验证 GPU 驱动、CUDA 13 运行库、TensorRT 构建与推理。不能仅凭 PyTorch 可用判断独立工具已具备系统依赖。

CPU profile 不包含 TensorRT、外部 cuDNN、CUDA Python 和 CUDA bindings。

### Windows NVIDIA 训练依赖

构建机通过验证只能证明本机显卡可用。现场使用 [RTX 50 系列](https://developer.nvidia.com/cuda/gpus)（计算能力 12.0）时，PyTorch 2.12.1 的 cu126 构建缺少 `sm_120`。即使能列出显卡，也可能在第一轮训练前报 `no kernel image is available`。在新准备的 NVIDIA 发行目录中，使用 [PyTorch 官方 cu130 构建](https://pytorch.org/get-started/previous-versions/) 安装同版本配套包。

```powershell
.\python\python.exe -m pip install --index-url https://download.pytorch.org/whl/cu130 torch==2.12.1+cu130 torchvision==0.27.1+cu130
.\python\python.exe -m pip check
.\python\python.exe -c "import torch, torchvision; print(torch.__version__, torchvision.__version__, torch.cuda.get_arch_list()); print(torch.cuda.get_device_name(0), torch.ones(2, device='cuda:0').sum().item())"
```

在 RTX 5060 上确认版本均带 `+cu130`、架构列表含 `sm_120`、设备名称正确且计算结果为 `2.0`。多卡机器按实际训练卡修改设备编号。重新组装时会保留已有的 `python/`，仅更新应用代码不会替换旧版 CUDA 构建。

Windows NVIDIA 环境先安装上面的两个包，再安装其余依赖。开发环境激活 amvision 后改用 `python -m pip`。CPU 包仍使用 `requirements_cpu.txt`。显卡支持范围见 [PyTorch 架构表](https://github.com/pytorch/pytorch/blob/v2.12.1/RELEASE.md)。

Windows Python 进程使用 PyTorch 自带的 cuDNN。外部 cuDNN 目录只供独立工具使用，避免将其加入系统 PATH。混用不同版本的子库会导致卷积报 `CUDNN_STATUS_SUBLIBRARY_VERSION_MISMATCH`，即使简单张量运算正常。升级旧包需同步更新启动脚本和后端。TensorRT SDK 和 CUDA Python 保持各自版本约束。默认 ONNX Runtime 使用 CPU，GPU 推理可选 TensorRT。

交付前在目标机执行下方布局校验、短训练、转换和部署推理。保留原模型和 ONNX，在目标环境新建 TensorRT 转换任务，核对输出后再切换部署。跨显卡架构迁移时不要直接复用旧引擎。

## 4. 校验布局

进入发行目录：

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

启动器默认启动并管理本次创建的完整服务，服务就绪后显示 `http://127.0.0.1:5600`。已有外部服务时只连接。关闭窗口隐藏至托盘，托盘“退出”才会停止本次启动的服务并退出。只连接第三方服务可将 `launcher/config/launcher.json` 中 `manage_service` 设为 `false`。

需要终端方式运行时使用以下脚本，不需要同时启动两种入口：

```powershell
.\start-amvision-full.bat
```

默认监听地址为 `0.0.0.0`，默认端口为 `5600`。只有需要改变监听范围或端口时才传 `--host`、`--port`。

full 脚本通过 service launcher 默认选择 `--ws wsproto`，固定传入 `--ws-per-message-deflate false`，同时启用 Windows HTTP accept 修复所用的专用事件循环。`wsproto==1.3.2` 随 Python 依赖一起分发；服务端不协商 WebSocket 数据压缩，保留发送背压。无需给 `start-amvision-full.bat` 或桌面启动器追加这些 Uvicorn 参数；full 脚本不提供它们的透传入口。生产不启用 `--reload`，API 保持单进程，Preview 和正式 Workflow 使用各自执行进程。已有发行包需要重新 assemble 才包含更新后的 launcher，单纯重启旧包不会更新脚本。

full 启动器的 `--worker-ready-timeout-seconds` 默认值为 120 秒，仅用于等待每个 worker 完成初始化并报告就绪；不改变推理、Trigger 或 Workflow 调用超时，也不把尚未初始化的服务标记为可用。冷启动需要导入训练框架，不能以热启动耗时设置启动预算。

默认发行保留 `frontend/runtime-config.template.json`，Backend 按浏览器当前请求来源返回 `/runtime-config.json`，API/WebSocket 随实际端口和 HTTP/HTTPS 协议变化，不改写静态文件。这样同机多个发行实例不会因固定的 `5600` 地址而误连。需要前后端独立地址时，组装前显式提供 `runtime-config.json`；显式配置保持原值。

源码开发态由 Backend 托管 `frontend/web-ui/dist` 时沿用相同的模板响应规则；已有 `runtime-config.json` 或 `runtime-config.local.json` 优先使用显式地址。发行组装不隐式携带开发态 local 配置，Vite 开发态的独立后端地址配置不受影响。

启动器按顺序：

1. Alembic `upgrade head`，SQLite schema 变化前创建一致性备份；
2. backend-service 启动，独立 probe 确认主 LocalBufferBroker owner/layout 可用；
3. inference daemon 恢复并预热 Deployment，通过完整 mmap ready/probe；
4. backend-service 连续两次通过 liveness，就绪响应的进程身份与受管服务匹配；
5. 六个 Worker Profile 启动并通过 heartbeat；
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
