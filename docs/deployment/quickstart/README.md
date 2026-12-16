# amvar 发行包使用说明

以下步骤适用于已包含 Python 运行环境和前端文件的完整发行包。解压后保留目录结构，在发行包根目录操作。无需另装 Python、Conda 或 Node.js。

## 启动与停止

同一目录选择一种启动方式。使用脚本时，另开终端在同一目录执行停止命令。

| 运行方式 | 启动 | 停止 |
| --- | --- | --- |
| Windows 桌面启动器（如随包提供） | 双击 `amvar.launcher.exe` | 在系统托盘选择「退出」 |
| Windows 命令行 | `.\start-amvision-full.bat` | `.\stop-amvision-full.bat` |
| Ubuntu 24.04 x64 CPU | `./start-amvision-full.sh` | `./stop-amvision-full.sh` |

- Windows NVIDIA 版使用支持 CUDA 13.0 的驱动。训练使用随包 PyTorch 和 cuDNN，TensorRT 转换和推理使用 CUDA 13 版 SDK，按交付清单配置系统运行库。更换显卡架构后在目标机重新构建引擎。不要将其他版本的 cuDNN 复制到 Python 目录或加入系统 PATH。
- Ubuntu 版应解压到本机 Linux 文件系统，避免在 Windows 挂载目录中运行。

桌面启动器默认等待服务就绪 300 秒。关闭窗口会隐藏到托盘。「退出」只会停止本次由启动器启动的服务。

## 打开工作台

1. 服务就绪后，打开本机工作台 <http://127.0.0.1:5600>。修改过端口时使用实际端口。
2. 使用现场管理员提供的账号登录，创建或选择项目。需要标注图片时，进入「标注」，选择「新建标注作业」。
3. 对接外部系统时，在本机查看 [API 文档](http://127.0.0.1:5600/docs)。

无法打开页面时，先查看[服务健康状态](http://127.0.0.1:5600/api/v1/system/health)，检查端口是否被占用，再查看 `logs/`。更新前请停止服务，备份数据和配置，避免直接覆盖运行目录。

## NVIDIA 版首次使用或升级

在发行目录打开 PowerShell，执行以下检查。看到 `valid: True` 后，再用一小组图片完成训练、转换和推理。

```powershell
.\launchers\maintenance\invoke-backend-maintenance.bat -- validate-layout --output text
```

| 现象 | 处理方法 |
| --- | --- |
| 提示部署租约时间异常 | 核对 Windows 日期、时间和时区，校时后重启。保留原数据库。 |
| 识别到显卡，训练时报 `no kernel image` | 检查发行包是否支持该显卡。RTX 5060 需要架构列表包含 `sm_120`。 |
| 卷积报 `CUDNN_STATUS_SUBLIBRARY_VERSION_MISMATCH` | 检查系统 PATH 是否包含其他 cuDNN。请维护人员核对启动脚本、后端和 Python 依赖是否配套更新。 |

## 使用许可

个人学习、教育教学、非商业研究免费。PolyForm 许可与教学授权未覆盖的商业使用须事先付费并取得 amvar 授权。除非另有约定，一台设备一份授权。

在工作台「设置 → 系统环境 → 关于」或桌面启动器「关于」中打开「许可与商业授权」，可离线查看全文。发行包根目录也提供以下文件。

- `LICENSE` 为 PolyForm Noncommercial License 1.0.0 英文原文，`LICENSE.zh-CN` 为中文参考译文。
- `NOTICE` 说明版权、商标和教育教学免费授权。
- `COMMERCIAL_LICENSE.md` 列明商业用途、设备授权和有效凭证。
- `licenses/` 保存第三方声明。
