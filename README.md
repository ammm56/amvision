# amvar 工业应用开发与运行系统

**在工作台中编排和调试工业应用，在现场工控机上部署和运行。**

amvar 优先支持本地部署。工程师通过可视化工作流（Workflow）连接数据源、算法、模型和业务规则，发布应用版本并配置触发入口。上位机、MES 等现场系统可以通过 API、SDK 或消息协议调用应用并获取结果。

目前主要用于工业视觉。缺陷检测可以从标注样本、训练模型开始，再将模型部署到工控机。[连接器尺寸检查](docs/development/connector-inspection-2d.md)则可以直接组合定位、测量和公差判定节点，向产线系统返回尺寸和判定结果。

[使用文档](docs/README.md) · [安装部署](docs/deployment/README.md) · [API 与 SDK](docs/api/README.md) · [工作流示例](docs/examples/workflows/README.md) · [官网](https://www.amvar.io)

> **源码公开，非开源许可。** 个人学习、教育教学、非商业研究免费。免费许可范围以外的商业使用须事先付费并取得 [amvar 商业授权](COMMERCIAL_LICENSE.md)。

## 当前能力

| 功能 | 应用场景 |
| --- | --- |
| [标注与数据集](docs/design/frontend/annotation-pages-design.md) | 导入图片、视频抽帧，手动或自动标注，划分训练集、验证集和测试集 |
| [模型训练与评估](docs/reference/models/support-matrix.md) | 图像分类、目标检测、旋转框、分割、关键点等任务 |
| [模型转换与部署](docs/architecture/models/deployment-runtime.md) | 在目标设备上配置推理实例，通过 [SDK](docs/api/model-deployment-sdks.md) 调用 |
| [工作流编排](docs/examples/workflows/README.md) | 连接节点、配置参数、试跑流程，查看中间结果 |
| [三维测量](docs/examples/workflows/lithium-workpiece.md) | 读取点云，建立工件坐标系，拟合特征并输出尺寸 |
| [应用发布与迁移](docs/api/workflow-app-packages.md) | 发布版本、配置运行实例和触发入口，将应用配置从开发电脑迁移到现场工控机 |

## 长期方向

- **工业软件与设备集成**　扩展到传感器数据采集、设备控制和运动控制，让同一套工作流能协调多种设备与业务系统。
- **用自然语言创建应用**　根据需求描述，由大语言模型选择节点、连接端口、配置参数，生成可编辑、可试跑的工作流应用。
- **用智能体迭代 amvar**　让 AI Agent 根据需求和运行反馈修改 amvar 的代码、执行测试并提交可审查的变更。

当前接入方式和能力边界见[系统总览](docs/architecture/system-overview.md)。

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
