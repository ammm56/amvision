# 系统总览

## 产品定位

amvar 是一套面向工业现场的应用开发与运行系统，优先支持本地部署。工程师在工作台中编排工作流（Workflow），定义应用如何处理输入、调用算法和模型、执行规则并返回结果。应用发布后，运行实例加载指定版本，外部系统通过触发入口或 SDK 调用实例。

当前主要场景是工业视觉。图像标注、数据集版本管理、训练、评估、转换和推理部署为应用提供模型。二维检测与三维测量也可以直接使用算法节点和规则完成，无需先训练模型。

现场接入由协议适配器、设备网关或显式安装的受信任节点包（Node Pack）承担。amvar 负责编排与调度，设备驱动、实时运动控制和安全联锁由相应的设备系统负责。

目标部署形态为 standalone、workstation 和 edge，本地运行不依赖云对象存储、外部 Redis/MQ、系统 Python、系统 Node.js 或在线 CDN。

## 长期方向

以下为规划目标，当前版本的可用能力以实际安装的节点、协议适配器和公开接口为准。

| 方向 | 预期使用方式 |
| --- | --- |
| 工业软件与设备协作 | 通过节点和协议扩展接入传感器采集、设备控制与运动控制系统。例如，工作流可按工位信号获取测量值，结合检测结果提出分拣请求，再根据控制器回执记录处理结果。 |
| 大语言模型生成应用 | 工程师描述输入、处理要求和预期输出。模型依据目标环境的节点目录和端口契约生成工作流草稿，工程师可检查参数、试跑并按现有版本流程发布。 |
| AI Agent 参与 amvar 开发 | 智能体根据需求、运行反馈或测试失败定位问题，修改 amvar 自身的代码、节点和文档，运行回归测试并提交变更供审查。代码变更与现场应用发布分别管理。 |

## 当前拓扑

```text
Browser / SDK / HMI / MES / PLC gateway
                  │ REST / WebSocket / ZeroMQ
                  ▼
            backend-service
        ┌─────────┼──────────┐
        │         │          │
        ▼         ▼          ▼
 Database +   Outbox       LocalBufferBroker
 ObjectStore  Dispatcher    (mmap data plane)
                  │
                  ▼
             QueueBackend
                  │
                  ▼
          six Worker Profiles

 backend-service ──control──> inference daemon
        │                         │
        │                         └─ Deployment processes
        └─ Workflow manager
              ├─ Workflow Runtime processes
              └─ Trigger Source adapters
```

完整发行由 full Supervisor 管理迁移、进程、日志、健康检查与恢复。Alembic 迁移完成后先启动 backend-service，主 LocalBufferBroker 就绪后再启动 inference daemon。完整服务还需核对部署恢复、HTTP 就绪身份与六类 Worker 心跳，详见[生产启动](../deployment/production-environment.md)。

## 模块职责

### Web UI

Vue 3 + TypeScript + Vite 前端，提供项目、任务、标注、数据集、模型、部署、推理、工作流编辑、应用、集成、节点和设置工作台。前端只通过版本化 API、WebSocket 和公开协议访问后端。

### backend-service

FastAPI 控制面，负责：

- 本地鉴权、Project scope 和公开 API；
- 标注作业、数据集、任务、模型、部署、Workflow 与 Trigger 资源；
- 同一事务写 Task/事件/Outbox，由 Dispatcher 可靠提交 QueueBackend，并提供状态查询；
- inference daemon 与 Workflow Runtime 控制；
- ObjectStore、LocalBuffer 和事件流装配；
- 版本发布、恢复、归档、回滚和 mutation fence。

它不消费后台任务队列，也不在 HTTP handler 中运行长时训练、转换或正式 Workflow。

### Worker Profiles

独立 Profile 分别消费 dataset-import、dataset-export、training、conversion、evaluation 和 batch-inference。持久任务先按 `task_id + attempt_no` 原子领取 TaskAttempt，再执行 Runner 并回写 Task/Attempt/Event；重复投递或失去 lease 的旧执行者不能重复副作用或覆盖终态。Worker 不拥有公开 API。

### inference daemon 与 Deployment

inference daemon 是 DeploymentInstance 进程的唯一控制 owner。模型通过 PyTorch、ONNXRuntime、OpenVINO 或 TensorRT predictor 长期加载，支持 sync/async、warmup、health、reset、stop 和进程恢复。

Training/CUDA Conversion 使用跨进程独占 GPU/MIG lease，CUDA Deployment 在实例生命周期持有共享 reservation；单次 inference 请求不获取 OS 锁。

Deployment 数量表示已发布实例，不等于同时调用数。OpenVINO CPU effective thread 只按当前 deployment 自身 instance_count 和主机能力计算；不同空闲 deployment 不静态瓜分全部物理核心。

### Workflow Runtime 与 Trigger

Workflow App 草稿发布为不可变 Version。稳定 Runtime id 通过 revision/generation 选择版本，Trigger 和第三方 SDK 始终绑定 Runtime。切版和回滚不改变第三方调用地址。

编辑态 Preview 由 backend-service 管理内存会话，在独立、可复用的 Preview Worker 进程中执行；节点进度及结果通过 WebSocket 交付页面。模型节点通过既有部署网关调用已部署服务，不在 Preview Worker 中重新加载部署模型。过程数据使用内存，仅显式保存节点产生业务文件；显示图片使用 JPEG，WebSocket 禁用 permessage-deflate。

生产 Workflow 在独立常驻 Runtime 进程执行。请求固定 version/revision/generation/fingerprint/worker epoch，旧进程事件不能污染当前状态。Preview 不占用正式 Runtime 的执行权，但调用同一部署时共同遵守模型实例容量限制。

### Runtime 显示与 App Mode

Runtime 完成后通过独立有界观察通道交接预览节点结果，backend 经 WebSocket 发送到只读画布和 App Mode。App Mode 使用发布版 App Entry 的全部公开输入，显示配置随 App Version 保存；打开页面不执行 Workflow、不启停 Runtime。多客户端大图广播的 P95/P99 尾延迟仍是已知未通过项，见[Runtime 显示](workflows/runtime-display.md)。

### LocalBufferBroker

同机大图片和视频帧使用 mmap 与 BufferRef/FrameRef 传输。JSON/ZeroMQ 控制消息不复制整张图片。需要持久化的输入输出使用 ObjectStore 或显式磁盘保存位置。

### 结构化消息 IPC

训练遥测已经迁移到通用 LocalMessage EventRing，Inference daemon 与 Workflow Trigger 已分别迁移到通用 LocalMessage Mailbox；三者仍各自持有独立文件、owner epoch、容量和故障边界。Workflow Runtime 使用 `multiprocessing.Queue`，自身没有独立 mmap mailbox。[ADR-0009](../decisions/ADR-0009-local-message-channel.md) 已按链路原子迁移公共 header、CRC、Mailbox guard/page-chain、恢复和 health 基础设施，不合并物理 Channel 的 owner 或容量。

LocalMessageChannel 只传 JSON、UTF-8 文本、控制元数据、结构化结果和 BufferRef/FrameRef。图片 bytes 继续由 LocalBuffer 承担；数据库、Outbox、LocalFileQueue 和 ObjectStore 继续承担持久状态。详细阶段与门禁只在[LocalMessage 通道验收](../development/local-message-channel-implementation.md)维护。基准已裁决保留 Workflow Runtime Queue 及 Gateway/Broker 的现有 Queue/pipe；不为形式统一强制替换。完整分工见[本机结构化消息通道](platform/local-message-channel.md)。

### Node Pack

核心节点位于 `backend/nodes/`。行业规则、协议、硬件桥接、YOLOE、SAM3、LocateAnything 等扩展的作者源码位于 `custom_nodes/`。默认运行时从[本机安装库](../api/node-pack-installation.md)加载启用的节点包，工作台按需加载匹配的预编译界面。每个包必须有 manifest、version、capabilities、schema、timeout 和启用边界。源码迁移、工作流切版和现场验收分别记录在[节点包与 SDK 实施进度](../nodes/node-pack-progress.md)中。

## 端到端链路

### 标注与数据集

```text
图片包 / 视频抽帧 / 已有数据集版本 → 标注作业 → 手动、交互或自动标注 → 保存并发布数据集版本
已标注数据集 ZIP → DatasetImport + Task → 解压、校验、统一化 → DatasetVersion
DatasetVersion → 按任务与目标格式导出 → DatasetExport
```

[标注工作台](../design/frontend/annotation-implementation-progress.md)支持保存快照、直接发布和从快照发布。已部署模型可辅助单图预测与批量标注，本地工作流可提供交互式分割和文本定位。作业类型、数据集格式与可训练任务分别校验，见[数据格式参考](../reference/datasets/README.md)。训练读取经过校验的 DatasetVersion 或 DatasetExport，不直接读取原始 ZIP。

### 模型

```text
训练输入 → 训练或标定 → ModelVersion → 验证与评估
ModelVersion → PyTorch 直接部署，或转换为 ONNX / OpenVINO / TensorRT ModelBuild 后部署
DeploymentInstance → 同步推理 / 异步推理 / 工作流调用
```

模型和任务组合以运行时注册表与 [模型支持矩阵](../reference/models/support-matrix.md) 为准，架构文档不复制第二份静态矩阵。

### Workflow

```text
edit graph + application
  -> Preview
  -> publish immutable App Version
  -> create/select stable Runtime revision
  -> start worker
  -> bind Trigger Source
  -> sync/async/trigger invoke
  -> Workflow Run provenance
```

Workflow 节点可调用已发布 Deployment，也可执行 OpenCV、逻辑、协议和自定义节点。模型 session 不嵌入 Workflow JSON；图只保存稳定资源引用和节点参数。

### 外部系统

当前公开入口包括 REST、WebSocket、ZeroMQ Trigger、本机共享内存 Trigger、Modbus TCP polling、directory-poll 与 directory-watch。未实现的 MQTT、gRPC、其他 PLC driver 或相机直连不进入 capability；需要时通过新的 Trigger adapter 或 Node Pack 实现。

## 数据与追溯

- Database 保存元数据、状态、版本和引用关系；
- ObjectStore 保存由 amvar 管理的文件。
- LocalBuffer 保存执行期共享内存数据；
- Task/Attempt/Event 追溯后台任务；
- ModelVersion/Build 追溯训练和转换产物；
- App Version/Runtime Revision/Run 追溯 Workflow；
- manifest、fingerprint、generation、operation id 和 worker instance id 提供并发 fence。

历史资源不可通过更新“伪装成新版本”。发布、回滚、重试和恢复都创建或保留可审计记录。

## 稳定性原则

- 重任务与长期模型/Workflow 进程和 API 控制面分离；
- 满载立即返回明确冲突，不引入隐藏排队和重试；
- 控制面使用短事务 CAS，文件 I/O 和进程启动不持长事务；
- heartbeat/health 使用精确 topology、revision 和 epoch；
- 日志按 `YYYYMMDD` 每日文件追加；
- schema 只由 Alembic 演进；
- 发行目录由 assemble-release 生成，不手工修改；
- `projectsrc/` 只用于参考审计，不进入运行时。

## 当前实现与验收边界

| 领域 | 已实现与验证范围 |
| --- | --- |
| 模型 | [支持矩阵](../reference/models/support-matrix.md)列出 15 个模型家族、6 类任务和 28 个模型与任务组合。其中 YOLOX、YOLOv8/11/26、RF-DETR 共 18 组，异常检测 10 组。预训练档位另计。 |
| 异常检测 | 两批离线模型均已接入标注、训练或标定、评估、部署、推理和工作流。9 个家族支持静态转换，AnomalyVFM 仅支持 PyTorch。部署时固定整图和像素阈值，见[运行时配置](models/deployment-runtime.md#异常检测纯前向运行时与外部滑窗边界)。 |
| 工业测量 | [二维连接器检查](../development/connector-implementation-validation.md)和[三维工件主流程](../development/3d-metrology-remaining.md)已接通。实样对照仅覆盖记录中的配方，现场精度和节拍仍需按工况验证。 |
| 应用运行 | 已支持工作流预览、版本发布与回滚、运行监视和应用模式。16 个客户端持续接收大图时，资源稳定性检查通过，调用 P95/P99 延迟未达标，见[运行结果显示](workflows/runtime-display.md)。 |
| 发行验证 | [开发服务 30 分钟混合调用](../operations/release-0.1.10-20261214.md)与已有 NVIDIA 发行包的启动恢复检查分别完成。[目标发行环境的 30 分钟混合运行](../development/local-message-channel-implementation.md)仍待验证。 |

CoreML、ARM NPU 与在线服务属于长期规划。

## 文档入口

- [项目结构](project-structure.md)
- [Backend Service](platform/backend-service.md)
- [任务系统](platform/task-system.md)
- [模型工作流边界](models/workflow-boundaries.md)
- [Workflow Runtime](workflows/runtime.md)
- [数据与文件](platform/data-and-files.md)
- [部署指南](../deployment/README.md)
- [API 与集成](../api/README.md)
