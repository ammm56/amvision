# 运维与排障

## 首次运行

按[首次部署清单](../deployment/full-first-deploy-checklist.md)核对发行配置、随包 Python、模型文件和必要的系统运行时。安装及启动见[部署指南](../deployment/README.md)。当前版本的验证边界见 [0.1.10 发布前记录](release-0.1.10-20261214.md)。

## 按现象排查

| 现象 | 先检查 | 详细说明 |
| --- | --- | --- |
| 启动器超时或服务退出 | 确认端口、进程归属和 `logs/full-stack/runtime-state.json` | [完整发行栈排障](release-full-troubleshooting.md) · [桌面启动器](../deployment/desktop-launcher.md) |
| 页面能打开，任务没有推进 | 查看当天迁移、推理守护进程、API 及对应 Worker 日志，核对后台任务终态 | [Worker 配置](../deployment/backend-worker-startup.md) · [服务状态](../api/system-status.md) |
| 模型或工作流未就绪 | 对照已发布版本、运行实例、设备、权重和输入输出契约 | [推理守护进程](../deployment/inference-daemon.md) · [YOLOE / SAM3 排障](yoloe-sam3-troubleshooting.md) |
| 触发后没有收到结果 | 核对触发入口、通信参数、请求标识和响应错误码 | [接口约定](../api/communication-contracts.md) · [PLC / Modbus 联调](plc-modbus.md) |
| Windows 文件加载或替换失败 | 核对路径长度、文件系统和打开文件的进程 | [长路径](windows-long-paths.md) · [文件替换](windows-file-replace-audit-20260918.md) |

健康探测使用 `/api/v1/system/health`。排查时保留原始错误码、请求标识、版本与时间，分享记录前移除令牌、客户数据及设备敏感信息。更换运行时或发行文件前应停止服务并备份数据，避免删除运行状态文件或跳过监督进程直接启动底层 Worker。

## 专题

[YOLOE / SAM3 工作流](yoloe-sam3-workflow.md) · [持续运行验证方法](yoloe-sam3-soak.md) · [大图读取与编排](linescan-front-optimization-20261030.md) · [工件坐标与结果对照](linescan-front-result-20261029.md)
