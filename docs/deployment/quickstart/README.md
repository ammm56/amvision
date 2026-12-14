# amvar 工业视觉平台 · 发行包使用说明

以下步骤适用于已包含 Python 运行环境和前端文件的完整发行包。解压后保留目录结构，在发行包根目录操作。无需另装 Python、Conda 或 Node.js。

## 启动与停止

同一目录选择一种启动方式。使用脚本时，另开终端在同一目录执行停止命令。

| 运行方式 | 启动 | 停止 |
| --- | --- | --- |
| Windows 桌面启动器（如随包提供） | 双击 `amvar.launcher.exe` | 在系统托盘选择「退出」 |
| Windows 命令行 | `.\start-amvision-full.bat` | `.\stop-amvision-full.bat` |
| Ubuntu 24.04 x64 CPU | `./start-amvision-full.sh` | `./stop-amvision-full.sh` |

- Windows NVIDIA 版需安装兼容的显卡驱动，并按交付要求准备 CUDA Toolkit 等系统依赖。
- Ubuntu 版应解压到本机 Linux 文件系统，避免在 Windows 挂载目录中运行。

桌面启动器默认等待服务就绪 300 秒。关闭窗口会隐藏到托盘。「退出」只会停止本次由启动器启动的服务。

## 打开工作台

1. 服务就绪后，打开本机工作台 <http://127.0.0.1:5600>。修改过端口时使用实际端口。
2. 使用现场管理员提供的账号登录，创建或选择项目。需要标注图片时，进入「标注」，选择「新建标注作业」。
3. 对接外部系统时，在本机查看 [API 文档](http://127.0.0.1:5600/docs)。

无法打开页面时，先查看[服务健康状态](http://127.0.0.1:5600/api/v1/system/health)，检查端口是否被占用，再查看 `logs/`。更新前请停止服务，备份数据和配置，避免直接覆盖运行目录。

## 使用许可

个人学习、教育教学、非商业研究免费。商业使用须事先付费并取得 amvar 授权。除非另有约定，一台设备一份授权。

在发行包根目录查看商业授权说明 `COMMERCIAL_LICENSE_REQUIRED.md`。中英文许可分别为 `LICENSE.zh-CN` 和 `LICENSE`，第三方声明位于 `licenses/`。
