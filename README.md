# amvar 工业应用开发与运行系统

amvar 支持在本地开发、部署和运行工业应用，当前主要用于外观缺陷检测、定位分拣、二维尺寸检查和三维测量。

工程师在工作台中通过可视化工作流（Workflow）组合算法、模型和判定规则，调试后将应用部署到现场工控机。操作员可以直接查看检测图像、测量值和判定结果。上位机、MES 等系统可通过接口触发检测并接收结果。

[使用文档](docs/README.md) · [典型应用](#典型应用) · [发行包使用说明](docs/deployment/quickstart/README.md) · [采购与验收](#采购与验收) · [官网](https://www.amvar.io)

> **源码公开，非开源许可。** 个人学习、教育教学、非商业研究免费。免费许可范围以外的商业使用须事先付费并取得 [amvar 商业授权](COMMERCIAL_LICENSE.md)。

## 按使用场景查找

| 需要做什么 | 从哪里开始 |
| --- | --- |
| 在设备上查看检测结果 | [现场使用](#现场使用) · [常见故障排查](docs/operations/README.md) |
| 标注图片、训练和部署模型 | [标注与数据集](docs/README.md#按工作阶段查找) · [模型与任务支持范围](docs/reference/models/support-matrix.md) · [推理部署](docs/architecture/models/deployment-runtime.md) |
| 搭建检测流程、迁移到工控机 | [工作流示例](docs/examples/workflows/README.md) · [应用导入与导出](docs/api/workflow-app-packages.md) |
| 对接上位机、MES 或设备网关 | [API 与 SDK](docs/api/README.md) · [通信协议](docs/api/communication-contracts.md) · [PLC 联调](docs/operations/plc-modbus.md) |
| 采购选型、编制招标要求或组织验收 | [采购与验收](#采购与验收) · [商业授权协议](COMMERCIAL_LICENSE.md) |
| 从源码开发或扩展节点 | [开发环境](docs/deployment/development-environment.md) · [系统总览](docs/architecture/system-overview.md) · [节点开发](docs/nodes/README.md) |

## 现场使用

### 查看已部署应用的结果

1. 服务就绪后，打开[本机工作台](http://127.0.0.1:5600)或现场提供的地址，登录并选择项目。
2. 进入「应用」，打开对应应用，在「运行实例」中核对当前工位的实例和运行状态。
3. 点击「应用模式」查看输入和结果。需要检查流程中间结果时，打开「运行监视」。

如果实例未就绪或结果没有更新，记录应用名称、发生时间和错误提示，按[排障指南](docs/operations/README.md)检查。

### 首次启动完整发行包

解压后保留目录结构，在发行目录中选择一种启动方式。

| 运行环境 | 启动方式 |
| --- | --- |
| Windows x64 CPU / NVIDIA | 运行 `start-amvision-full.bat`。如随包提供桌面启动器，也可双击 `amvar.launcher.exe` |
| Ubuntu 24.04 x64 CPU | 在本机 Linux 文件系统中运行 `./start-amvision-full.sh` |

完整发行包自带 Python 运行环境和前端文件。NVIDIA 版需另行准备兼容的显卡驱动及所需的 CUDA 环境。安装、停止和更新步骤见[部署指南](docs/deployment/README.md)。

## 典型应用

- **外观缺陷检测**　导入图片或从视频抽帧，手动、交互式或自动标注样本。划分训练集、验证集和测试集，训练并评估模型，再部署到目标设备。
- **[连接器尺寸检查](docs/development/connector-inspection-2d.md)**　通过定位、边缘提取、尺寸计算和公差判定节点检查针脚，输出测量值与判定结果。这类流程可以直接使用图像处理算法，无需先训练模型。
- **[锂电工件三维测量](docs/examples/workflows/lithium-workpiece.md)**　读取点云，建立工件坐标系，拟合几何特征并输出尺寸。

## 采购与验收

| 核对项 | 建议在招标或交付文件中明确 |
| --- | --- |
| 设备与软件环境 | 工位数量、工控机配置、操作系统、CPU 或 GPU、驱动版本及离线运行要求。参阅[首次部署清单](docs/deployment/full-first-deploy-checklist.md) |
| 交付清单 | 列明软件和应用版本。[工作流应用包](docs/api/workflow-app-packages.md)可迁移流程、运行实例和触发配置。模型权重、节点安装包、标定文件等需另行准备，并明确由谁提供 |
| 现场接口与分工 | 明确图像或点云由谁提供、如何触发、结果如何回传，以及异常时如何处理。设备驱动、实时运动控制和安全联锁由相应设备系统负责 |
| 验收条件 | 约定现场样本、参考值、判定规则和测试方法。按任务核对漏检率、误检率、测量误差、处理节拍及连续运行时间 |

[0.1.10 发布前验证记录](docs/operations/release-0.1.10-20261214.md)列出了测试环境、实样和结果。具体项目的验收应使用约定的设备、样本和工况。

## 使用许可与商业授权

- **免费使用**　[PolyForm Noncommercial 1.0.0](LICENSE) 允许非商业用途和条款列明的机构使用。amvar 另行授权[教育教学免费](NOTICE)。
- **商业使用**　免费许可范围以外的企业运营、产线使用、客户打样、投标、设备集成、交付和转售等须事先取得付费授权。投标授权不自动包含交付权。
- **授权数量**　除非另有约定，**一台设备一份授权**。例如，一条产线上有 3 台工控机运行 amvar，需购买 3 份设备授权。
- **采购咨询**　通过 [amvar 官网](https://www.amvar.io)联系时，请说明使用单位、用途和设备数量。涉及投标或交付时，请注明项目、标段（如有）和交付方式。
- **授权核验**　官网订单记录、发票、授权记录、在线账户记录、书面协议等，任选一种能证明对应授权的凭证即可，无需另签书面协议。

[商业授权协议](COMMERCIAL_LICENSE.md) · [许可英文原文](LICENSE) · [中文参考译文](LICENSE.zh-CN) · [第三方声明](docs/legal/README.md)

© 2026 amvar
