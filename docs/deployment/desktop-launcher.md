# amvar launcher 部署

Windows x64 启动器采用 .NET 10 self-contained、Avalonia 和随包 Fixed Version WebView2。开发输出全部位于 `launcher/` 项目内；正式发行入口为 `release/<profile-id>/amvar.launcher.exe`。网页固定为 `http://127.0.0.1:5600`。

## 构建

开发需要 .NET 10 SDK；Python 回归使用 `conda activate amvision` 后的解释器。下载 Microsoft 官方 Fixed Version WebView2 x64，解压到 `runtimes/third_party/webview2/win-x64/`，该目录直接包含 `msedgewebview2.exe`。这些本地二进制不进入 Git。

```powershell
dotnet test launcher/Amvar.Launcher.slnx -c Release
./launcher/publish-win-x64.ps1 -OutputDirectory launcher/bin/publish/win-x64
```

输出目录必须尚不存在。脚本输出 EXE、.NET/Avalonia 依赖、`launcher/tools/webview2/win-x64/`、`launcher-build-info.json` 和带 SHA-256 摘要的 `launcher-release.json`。不启用 trimming、AOT 或单文件打包。WebView2 与应用资源支持本地载入，目标机不需要额外安装 .NET、Node 或 Evergreen WebView2。

启动器嵌入 `LICENSE`、`LICENSE.zh-CN`、`NOTICE` 和 `COMMERCIAL_LICENSE.md`。独立打包时，脚本也将四份文件放入 `launcher/` 并纳入发布清单。更新许可后需重新构建启动器和前端，再装配发行包。

开发构建和发布只写 `launcher/` 项目内部，不再提供写入仓库根的选项。输出根只有 `amvar.launcher.exe` 和 `launcher/`。正式发行布局为：

```text
release/full-windows-x64-cpu/     # NVIDIA 为 full-windows-x64-nvidia/
├─ amvar.launcher.exe
├─ launcher/
│  ├─ amvar.launcher.dll、coreclr.dll 等依赖
│  ├─ launcher-build-info.json、launcher-release.json
│  ├─ tools/webview2/win-x64/
│  ├─ config/launcher.json
│  ├─ data/launcher/webview/
│  └─ logs/launcher/
├─ python/
├─ app/
└─ start-amvision-full.bat 等视觉服务文件
```

根 EXE 使用 .NET SDK CreateAppHost 直接定位子目录程序集，没有额外引导进程。清单版本为 `amvar.launcher-release.v2`，位于 `launcher/`，文件路径相对发行根；v1 平铺包需重新构建。`project_root="."` 指向 EXE 所在的发行根。

## 完整发行包

桌面组件由组装命令显式选择，原有 profile 无需修改；省略参数保持纯视觉服务发行方式。

```powershell
conda activate amvision
python -m backend.maintenance.main assemble-release --profile-id full-windows-x64-cpu --launcher-publish-dir launcher/bin/publish/win-x64
```

完整 Python 依赖和静态前端准备步骤仍见 [生产环境](production-environment.md)及[同目录 Python](bundled-python-deployment.md)。启动服务时必须具备发行 full 脚本、`python/python.exe`、`launchers/inspect_process.py`、发行 manifest 和静态前端。GPU 驱动、CUDA Toolkit 和厂商运行时遵循对应 profile 的系统依赖边界。

组装检查清单格式、路径、文件摘要、必要资产，并检查启动器、CoreCLR 和 WebView2 的实际 PE 架构。`release_manifest.json` 记录桌面组件清单，布局校验也会重新校验这些文件。

正式组装以 `backend/version.py` 为发布版本基准。前端构建前检查 `frontend/web-ui/package.json`，选用桌面组件时检查 `launcher/launcher-build-info.json` 的 `Version`。版本不一致会在覆盖原目录前停止。启动器版本更新后应重新构建，并将 `--launcher-publish-dir` 指向新产物。

已有桌面发行目录的 `data/`、`logs/`、`launcher/data/` 或 `launcher/logs/` 非空时，拒绝使用整目录 `--force` 重建。更新应先组装到新目录并验收，再在服务和启动器退出后按程序文件清单更新；保留用户配置、业务数据、WebView 数据和日志。当前没有自动更新器。空数据目录重建仍保留已有 `launcher/config/launcher.json` 原始内容。

## 配置与生命周期

配置路径基于启动器程序目录，而非终端工作目录。缺少配置时使用默认值；示例见 [launcher.example.json](../../launcher/config/launcher.example.json)。使用强类型模型与 Newtonsoft.Json 读写，不通过字符串拼接 JSON。

启动器默认启动等待时间为 300 秒。超过等待时间后可继续等待或查看日志。已有配置显式填写的 `startup_timeout_seconds` 优先于默认值。该设置与 full 启动器判断部署恢复是否停滞的计时分别生效。

数据库和基础记录就绪后，主图像缓冲区初始化与工作流节点装配并行执行。两项均成功后才恢复工作流和触发入口。Windows 完整发行包在至少有 8 个逻辑处理器、可用内存至少 8 GiB 时同时初始化最多 3 个 Worker，其他环境最多 2 个。满足上述 Windows 资源条件时，首个部署预热成功并连续两次确认工作台实例身份后，可提前启动数据集导入、导出、训练、转换和评估队列，最多同时初始化 2 个。批量推理队列仍等待推理守护进程和 HTTP 服务正式就绪。全部 Worker 的本次心跳核对通过后，完整栈才会标记为运行中。

| 情况 | 启动 | 托盘退出 |
| --- | --- | --- |
| `manage_service=false` | 直接载入页面，不检查服务资产和启停状态 | 只退出启动器 |
| 默认 true，已有外部服务 | 连接页面，不接管服务 | 只退出启动器 |
| 默认 true，服务未运行 | 从 `project_root` 启动完整发行服务，显示真实启动阶段 | 停止本次创建的 full 栈，确认结束后退出 |

管理方式与项目目录下次启动生效，主题立即生效。手动 conda/Uvicorn/Vite 开发进程和第三方服务不受启动器管理。服务身份依据进程创建时间、可执行路径和本次进程祖先链确认；不能仅凭端口或旧 PID 文件停止进程。

正式发行默认 `manage_service=true`、`project_root="."`。本机监听表确认 5600 空闲时，启动发行根的 full 脚本。端口已有监听但健康检查或页面异常时，启动器报告错误，避免重复创建服务。不能仅凭 2 秒 TCP 超时判断服务是否存在。

桌面窗口先绘制启动界面。WebView2 初始化与服务启动并行，确认受管端口及 HTTP 服务身份后加载本地静态资源。进入工作台前显示本次启动的必需检查进度。[随系统启动](backend-service-startup.md)的资源就绪后才显示业务页面，其余资源继续在后台恢复。完整栈启动以 Supervisor 的 `running` 状态为准，外部程序调用前还需核对[业务就绪状态](../api/system-status.md)。

开发环境继续使用 Conda 和 Vue 3，CPU 与 NVIDIA 发行包共用上述启动顺序、同目录 Python 和离线前端，更新需重新装配。

开发调试仍使用终端启动 conda 后端和 Vite；启动器关闭服务管理后只显示 5600 页面。是否允许启动由配置决定，实际启动目标由发行文件和项目目录确定，不根据 EXE 文件名或目录名称猜测开发/生产模式。日志分别记录“管理服务”配置和“服务归属”；尚未创建服务或连接外部服务时没有停止权限，并不表示配置被关闭。

`start_fullscreen` 默认 false，设置中的“启动时全屏”在下次启动生效。F11 临时进入/退出全屏，恢复原普通/最大化状态，不改动启动偏好。旧 schema v1 配置缺少该字段时按 false 读取，无需迁移。

关闭主窗口或 Alt+F4 会隐藏至托盘，保留 WebView 和未保存内容。再次运行同一安装的启动器会恢复原窗口。托盘菜单依次为“显示窗口／关于／退出”。停止失败保留启动器并显示问题，可查看日志和重试退出。

普通窗口保留 5 DIP 的边缘缩放区域，八个方向使用 Windows 标准命中测试、缩放光标和拖动行为；WebView 不覆盖该区域。最大化和全屏时取消边缘留白。支持 DWM 圆角的 Windows 使用小圆角及系统阴影，并隐藏默认浅色描边；圆角外观由系统能力决定。顶部按钮采用独立主题和不透明背景，悬停颜色与前端一致。

`launcher/logs/launcher/` 保存启动器日志；`logs/full-stack/` 保存 full 服务日志、`runtime-state.json` 和 `launcher-status.json`。构建信息同时写入程序集和发行 JSON；“关于”的许可证来自内嵌资源，不需要联网。

## 启动慢或窗口退出

1. 查看 `launcher/logs/launcher/` 中的当日日志。`desktop.owned-listener` 记录本次启动的服务取得监听端口的时间。确认健康检查和首页可访问后才导航到工作台。浏览器可以同时初始化。
   `desktop.full-stack-ready` 记录启动器从发起启动到确认全部服务就绪的时间。它不含 WebView 首屏耗时。连接已有服务时不会重新启动后端。
   桌面日志另有三个从启动器进程创建时起算的时间点。`desktop.first-frame` 表示初始窗口已经过一次完整渲染周期，`desktop.page-visible` 表示 WebView 展开后的首帧，可能仍是登录页。`desktop.workbench-ready` 需要已登录、项目目录加载成功且工作台内容完成渲染。此项只在页面展开后的前 300 秒内采样，未记录时不能用登录页时间代替。计时不影响登录、导航和服务启停。
   生产业务就绪以 `GET /api/v1/system/status` 的 `ready` 和各类依赖计数为准。比较整栈耗时时应使用同一台机器、相同数据和相同启动入口，区分开发模式、空库测试及现场数据恢复。
2. 在 `logs/full-stack/` 中对照数据库迁移、主缓冲区初始化、节点装配和各 Worker 的耗时。首次启动会创建数据库及图像缓冲文件。各阶段有重叠，不能直接相加。
3. 如果服务已就绪但窗口消失，查看 Windows 事件查看器中的“应用程序”日志。若 .NET Runtime 事件 1026 包含 `Unable to create child window for native control host`，核对根目录 EXE 是否包含 Windows 兼容性声明。按上面的构建流程更新启动器，保留配置和数据。后端可能仍在运行，重开窗口会连接已有服务。

## 验收边界

本机已验证 self-contained 根目录运行、随包 WebView2、外部服务连接、隐藏恢复及单实例、原生关于和许可证、文件导入与 JSON 下载。受控进程测试覆盖完整栈所有权、启动期间退出、无关监听进程隔离。详细结果见 [实施记录](../architecture/desktop-launcher-implementation.md)。

CPU/NVIDIA 真实发行包已验证冷启动、完整栈就绪和退出回收；NVIDIA 另验证正式 EXE 载入和托盘退出。带正在执行的业务任务退出、干净离线机器、多屏 DPI、Explorer 重启和系统关机仍需专项验收。其他平台适配尚未完成。
