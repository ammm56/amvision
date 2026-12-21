# 架构决策记录

ADR 记录已经接受的关键取舍及未采用方案。ADR 可以处于待实现状态；当前行为始终由对应架构文档和代码说明，ADR 只回答“为什么这样设计”。

## 当前决策

- [ADR-0001：模块化单体与独立 Worker](ADR-0001-modular-monolith-with-workers.md)
- [ADR-0002：Bundled Python Runtime](ADR-0002-bundled-python-runtime.md)
- [ADR-0003：Node Pack 扩展模型](ADR-0003-node-pack-extension-model.md)
- [ADR-0004：模型 Deployment Runtime 参数](ADR-0004-model-deployment-runtime-options.md)
- [ADR-0005：稳定 Workflow Runtime 与不可变 App Version](ADR-0005-workflow-app-versioned-runtime.md)
- [ADR-0006：任务终态、转换发布与节点超时治理](ADR-0006-task-execution-and-runtime-reliability.md)
- [ADR-0007：本机共享内存 Workflow Trigger](ADR-0007-local-shared-memory-workflow-trigger.md)
- [ADR-0008：LocalBuffer 固定总容量与动态分配](ADR-0008-local-buffer-fixed-arena-allocation.md)
- [ADR-0009：本机结构化消息共享内存通道](ADR-0009-local-message-channel.md)
- [ADR-0010：Workflow App Entry 多类型输入契约](ADR-0010-workflow-app-entry-multi-input-contract.md)
- [ADR-0011：工业二维视觉节点覆盖与节点粒度](ADR-0011-industrial-vision-node-coverage.md)
- [ADR-0012：资源删除与存储清理](ADR-0012-resource-deletion.md)：统一删除、依赖阻塞、事务恢复与存储清理边界。

- [ADR-0013：Workflow 多节点选择与复制](ADR-0013-workflow-multi-node-copy.md)：已实现，验证范围见关联验收文档。
- [ADR-0014：二维连接器检查与测量扩展](ADR-0014-connector-inspection-2d.md)记录节点包与通用能力的分工。已实现 PIN 阵列定位、测量资源和工作台编辑，见[工程验证](../development/connector-implementation-validation.md)。
- [ADR-0015：3D Metrology 节点包与三维测量边界](ADR-0015-3d-metrology.md)记录点云、测量与结果交付的边界。工件主流程已接通，见[当前范围与剩余清单](../development/3d-metrology-remaining.md)。
- [ADR-0016：工业异常与瑕疵检测架构与算法栈](ADR-0016-anomaly-detection-architecture.md)记录离线模型、训练标定、导出和部署阈值的设计。两批模型已接入，见[模型支持矩阵](../reference/models/support-matrix.md)。

## 记录规则

- ADR 包含状态、背景、决策、未采用方案和影响。
- 已接受决策不保留“后续动作”任务清单；实现结果进入架构/API/开发文档。
- 决策被替代时保留原 ADR，并标记 superseded 及替代 ADR。
- 命令、故障排查和逐步操作不写入 ADR。
