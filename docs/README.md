# amvar 工业应用开发与运行系统 · 使用文档

amvar 优先支持本地部署，当前主要用于工业视觉。开发应用时，可以从标注和训练开始，也可以直接用已有模型与算法[编排工作流](examples/workflows/README.md)，再[发布并迁移应用](api/workflow-app-packages.md)。设备接入边界和长期方向见[系统总览](architecture/system-overview.md)。

首次使用请先看[发行包启停与登录](deployment/quickstart/README.md)或[源码开发指南](deployment/development-environment.md)。免费使用范围见[许可总览](legal/README.md)。采购、投标与客户交付请查看[商业授权协议](../COMMERCIAL_LICENSE.md)。

## 按工作阶段查找

| 阶段 | 操作指南 | 需要核对的内容 |
| --- | --- | --- |
| 选择检测方法 | [典型应用与验收要点](examples/workflows/industrial-applications.md) | 物料计数、定位读码、外观与装配检查、尺寸测量的输入和输出 |
| 安装与启动 | [发行包](deployment/production-environment.md) · [桌面启动器](deployment/desktop-launcher.md) · [源码开发](deployment/development-environment.md) | 操作系统、运行时、设备驱动和服务状态 |
| 准备数据 | [格式说明](reference/datasets/README.md) · [标注工作台](design/frontend/annotation-pages-design.md) · [标注 API](api/annotations.md) | 任务类型、类别、样本范围和版本划分 |
| 检查外观异常 | [异常样本与掩膜](reference/datasets/mvtec-anomaly.md) · [自动标注](design/frontend/auto-annotation-design.md) · [异常检测 API](api/anomaly.md) | 正常样本、缺陷区域、整图判定、像素阈值与部署方式 |
| 训练与评估 | [模型参数](reference/models/README.md) · [支持矩阵](reference/models/support-matrix.md) · [评估报告](api/model-evaluation-reports.md) | 模型与任务组合、输入尺寸和指标口径 |
| 转换与部署 | [运行时配置](architecture/models/deployment-runtime.md) · [实例迁移](api/model-deployment-transfers.md) | 模型版本、目标硬件、精度和推理通道 |
| 设计工作流 | [编辑器](architecture/workflows/editor.md) · [可复用示例](examples/workflows/README.md) · [应用导入与导出](api/workflow-app-packages.md) · [本地辅助模型](architecture/workflows/yoloe-sam3-assets.md) | 输入输出、节点依赖和已发布应用版本 |
| 复用设备 | [项目设备](architecture/workflows/project-devices.md) | 独立与共用连接、通道权限、动作确认和故障恢复 |
| 扩展节点 | [实施进度和后续步骤](nodes/node-pack-progress.md) · [作者 SDK](nodes/author-sdk-v1.md) · [安装和管理](api/node-pack-installation.md) · [工作台扩展与示例](nodes/node-pack-workbench.md) · [发行验证](nodes/node-pack-release.md) · [无硬件验收](nodes/node-pack-acceptance.md#工作台无硬件验收) | 节点包迁移、后端和界面独立更新、页面与面板、参数编辑器、故障恢复 |
| 测量工件 | [二维尺寸检查](development/connector-inspection-2d.md) · [点云测量流程](examples/workflows/lithium-workpiece.md) · [三维测量覆盖范围](development/3d-metrology-remaining.md) | 标定、坐标系、单位、无效值和现场精度 |
| 接入外部系统 | [API 与 SDK](api/README.md) · [通信契约](api/communication-contracts.md) · [服务状态](api/system-status.md) | 权限、超时、失败重试和结果关联 |
| 上线与排障 | [首次部署](deployment/full-first-deploy-checklist.md) · [运维手册](operations/README.md) · [发布前验证](operations/release-0.1.10-20261214.md) | 服务启停、资源回收和现场复验 |

## 开发与维护

- [系统总览](architecture/system-overview.md)和[代码结构](architecture/project-structure.md)介绍服务、任务、运行时与存储的职责。[架构索引](architecture/README.md)和[决策记录](decisions/README.md)说明设计取舍。
- [源码开发](development/README.md)包含检查与迁移命令。[节点开发](nodes/README.md)说明扩展方式。[前端设计](design/frontend/README.md)说明界面规则。
- [许可与第三方声明](legal/README.md)汇总各组件来源。[版本与权属核对](legal/provenance.md)说明发布归档、授权核验与来源争议处理。

## 版本与验证范围

当前源码的功能范围与待验收项见[系统总览](architecture/system-overview.md#当前实现与验收边界)。[0.1.10 发布前验证](operations/release-0.1.10-20261214.md)记录的是 2026-12-14 的构建。后续加入的异常检测模型和启动恢复改动需在重新装配的目标发行包上复验。

导入[工作流示例](examples/workflows/README.md)前，请核对目标环境的节点和输入资源。示例索引位于仓库的 `docs/examples/workflows/README.md`。本机大图传递使用 [LocalBufferBroker](architecture/platform/local-buffer-broker.md)，运行时的缓冲区引用不能随应用包迁移。

接口字段以运行版本的 `/openapi.json` 为准，节点和端口以该环境的 Node Catalog 为准。示例只描述对应的输入、模型与设备。带日期的实测数据仅代表该次环境，设计稿和历史测试记录不能证明当前发行包已通过现场验收。
