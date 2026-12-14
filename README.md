# amvar

**本地部署的工业视觉平台**

在一套工作台中完成图像标注、模型训练、推理部署和视觉测量。支持二维图像与三维点云，可通过 REST、WebSocket、ZeroMQ 或 SDK 接入现场系统。

[使用文档](docs/README.md) · [安装部署](docs/deployment/README.md) · [API 与 SDK](docs/api/README.md) · [工作流示例](docs/examples/workflows/README.md) · [官网](https://www.amvar.io)

> **源码公开，非开源许可。** 个人学习、教育教学、非商业研究免费。免费许可范围以外的商业使用须事先付费并取得 [amvar 商业授权](COMMERCIAL_LICENSE.md)。

## 能做什么

| 功能 | 应用场景 |
| --- | --- |
| [标注与数据集](docs/design/frontend/annotation-pages-design.md) | 导入图片、视频抽帧，手动或自动标注，划分训练集、验证集和测试集 |
| [模型训练与评估](docs/reference/models/support-matrix.md) | 图像分类、目标检测、旋转框、分割、关键点等任务 |
| [模型转换与部署](docs/architecture/models/deployment-runtime.md) | 在目标设备上配置推理实例，通过 [SDK](docs/api/model-deployment-sdks.md) 调用 |
| [视觉工作流](docs/examples/workflows/README.md) | 组合图像处理、定位、检测、测量和规则判定 |
| [三维测量](docs/examples/workflows/lithium-workpiece.md) | 读取点云，建立工件坐标系，拟合特征并输出尺寸 |

## 首次使用

已有完整发行包时，解压后在发行目录中选择一种方式启动。启动和停止步骤见[发行包使用说明](docs/deployment/quickstart/README.md)。

| 环境 | 启动方式 |
| --- | --- |
| Windows x64 CPU / NVIDIA | 运行 `start-amvision-full.bat`。含桌面启动器时也可双击 `amvar.launcher.exe` |
| Ubuntu 24.04 x64 CPU | 在 Ubuntu 原生文件系统中运行 `./start-amvision-full.sh` |
| 源码开发 | 按[开发指南](docs/deployment/development-environment.md)启动后端服务和前端 |

服务就绪后打开[本机工作台](http://127.0.0.1:5600)或 [API 文档](http://127.0.0.1:5600/docs)。首次部署参阅 [Windows 检查清单](docs/deployment/full-first-deploy-checklist.md)或 [Ubuntu CPU 部署说明](docs/deployment/cpu-offline-release.md)。

## 使用许可与商业授权

- [PolyForm Noncommercial 1.0.0](LICENSE) 允许非商业用途和条款列明的机构使用。amvar 另行授权[教育教学免费](NOTICE)。
- 超出上述范围的企业运营、工厂产线、设备集成、客户打样、投标、项目交付、贴牌销售和在线服务等商业用途须购买授权。
- 除非 amvar 另有约定，**一台设备一份授权**。
- 官网订单记录、发票、授权记录、在线账户记录、书面协议等，**任一能证明对应授权的凭证均可**，无需另签协议。

[商业授权协议](COMMERCIAL_LICENSE.md) · [中文参考译文](LICENSE.zh-CN) · [English original](LICENSE) · [第三方声明](docs/legal/README.md)

© 2026 amvar
