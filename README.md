# amvar 工业应用开发与运行系统

amvar 支持在本地开发、部署和运行工业应用，当前主要用于物料检测与计数、定位与读码、外观检查和尺寸测量。

工程师在工作台中通过可视化工作流（Workflow）组合算法、模型和判定规则，调试后将应用部署到现场工控机。操作员可以直接查看检测图像、测量值和判定结果。上位机、MES 等系统可通过接口触发检测并接收结果。

[使用文档](docs/README.md) · [典型应用](#典型应用) · [发行包使用说明](docs/deployment/quickstart/README.md) · [采购与验收](#采购与验收) · [官网](https://www.amvar.io)

> **源码公开，非开源许可。** 个人学习、教育教学、非商业研究免费。免费许可范围以外的商业使用须事先付费并取得 [amvar 商业授权](COMMERCIAL_LICENSE.md)。

## 按使用场景查找

| 需要做什么 | 从哪里开始 |
| --- | --- |
| 在设备上查看检测结果 | [现场使用](#现场使用) · [常见故障排查](docs/operations/README.md) |
| 标注图片、训练和部署模型 | [标注与数据集](docs/README.md#按工作阶段查找) · [模型与任务支持范围](docs/reference/models/support-matrix.md) · [推理部署](docs/architecture/models/deployment-runtime.md) |
| 使用正常样本训练瑕疵检测模型 | [异常检测数据格式](docs/reference/datasets/mvtec-anomaly.md) · [训练参数](docs/reference/models/training-parameters.md) · [部署阈值与滑窗推理](docs/architecture/models/deployment-runtime.md#异常检测纯前向运行时与外部滑窗边界) |
| 搭建检测流程、迁移到工控机 | [工作流示例](docs/examples/workflows/README.md) · [应用导入与导出](docs/api/workflow-app-packages.md) |
| 对接上位机、MES 或设备网关 | [API 与 SDK](docs/api/README.md) · [通信协议](docs/api/communication-contracts.md) · [PLC 联调](docs/operations/plc-modbus.md) |
| 采购选型、编制招标要求或组织验收 | [采购与验收](#采购与验收) · [商业授权协议](COMMERCIAL_LICENSE.md) |
| 从源码开发或扩展节点 | [开发环境](docs/deployment/development-environment.md) · [系统总览](docs/architecture/system-overview.md) · [节点开发](docs/nodes/README.md) |

## 典型应用

| 现场需求 | 检查内容 | 可用方法 |
| --- | --- | --- |
| 托盘检查与物料计数 | 空盘有无残留，满盘有无缺件、翻面或错放。按槽位标出异常，分别统计有料数和合格数 | 托盘定位、网格分区、逐槽分类 |
| 定位与分拣 | 区分混放物料，统计各类数量，给出目标中心、朝向和偏移量 | 模板匹配、目标检测、旋转框检测 |
| 条码识别与追溯 | 在多件同图时定位码区，读取一维码或二维码，将码值、位置和未读状态对应到工件 | 目标检测、原图裁剪、条码解码 |
| 外观与装配检查 | 查找划痕、缺口、异物、漏装和装反，标出缺陷位置或轮廓 | 图像比对、图像分类、目标检测、实例分割 |
| 工业异常检测 | 用正常样本学习外观特征，按整图分数判断异常，通过热图和掩膜定位可疑区域 | 异常检测模型、像素阈值、可选滑窗切片 |
| 胶路与密封检查 | 检查断胶、溢胶、宽度变化和路径偏移 | 轮廓分析、边缘测量、实例分割 |
| 二维尺寸与位置测量 | 测量孔径、间距、间隙和装配偏差，按公差判定 | 相机标定、亚像素边缘提取、几何拟合、关键点定位 |
| 三维测量 | 从点云建立工件坐标系，测量高度差、距离和角度 | 点云配准、几何特征拟合 |

详见[典型应用与验收要点](docs/examples/workflows/industrial-applications.md)。各项能力可按工况组合，精度、读码率和处理节拍需要用现场样本验证。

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

## 采购与验收

| 核对项 | 建议在招标或交付文件中明确 |
| --- | --- |
| 设备与软件环境 | 工位数量、工控机配置、操作系统、CPU 或 GPU、驱动版本及离线运行要求。参阅[首次部署清单](docs/deployment/full-first-deploy-checklist.md) |
| 交付清单 | 列明软件和应用版本。[工作流应用包](docs/api/workflow-app-packages.md)可迁移流程、运行实例和触发配置。模型权重、节点安装包、标定文件等需另行准备，并明确由谁提供 |
| 现场接口与分工 | 明确图像或点云由谁提供、如何触发、结果如何回传，以及异常时如何处理。设备驱动、实时运动控制和安全联锁由相应设备系统负责 |
| 验收条件 | 约定现场样本、参考值和[分项验收方法](docs/examples/workflows/industrial-applications.md#现场验收)。按任务核对计数偏差、漏检与误检、漏读与错码、定位与测量误差，另测处理节拍和连续运行时间 |

[0.1.10 发布前验证记录](docs/operations/release-0.1.10-20261214.md)列出了测试环境、实样和结果。具体项目的验收应使用约定的设备、样本和工况。

## 使用许可与商业授权

- **免费使用**　[PolyForm Noncommercial 1.0.0](LICENSE) 允许非商业用途和条款列明的机构使用。amvar 另行授权[教育教学免费](NOTICE)。
- **商业使用**　免费许可范围以外的企业运营、产线使用、客户打样、投标、设备集成、交付和转售等须事先取得付费授权。投标授权不自动包含交付权。
- **授权数量**　除非另有约定，**一台设备一份授权**。例如，一条产线上有 3 台工控机运行 amvar，需购买 3 份设备授权。
- **采购咨询**　通过 [amvar 官网](https://www.amvar.io)联系时，请说明使用单位、用途和设备数量。涉及投标或交付时，请注明项目、标段（如有）和交付方式。
- **授权核验**　官网订单记录、发票、授权记录、在线账户记录、书面协议等，任选一种能证明对应授权的凭证即可，无需另签书面协议。

[商业授权协议](COMMERCIAL_LICENSE.md) · [许可英文原文](LICENSE) · [中文参考译文](LICENSE.zh-CN) · [第三方声明](docs/legal/README.md)

© 2026 amvar
