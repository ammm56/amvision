# 模型发布运行时配置

## 文档目的

本文档固定模型发布时的运行资源概念、OpenVINO CPU / GPU / NPU 参数边界，以及 TensorRT 构建期与运行期参数边界。

本文档用于避免下面几类实现偏差：

- 把 `instance_count`、`NUM_STREAMS`、`INFERENCE_NUM_THREADS` 都解释成同一种“模型实例数”
- 把 OpenVINO CPU 参数原样套到 GPU、NPU 或 TensorRT
- 把当前机器探测到的核心数永久保存成跨机器默认值
- 只修改一个 predictor，导致相同后端在不同模型或任务中行为不一致
- 为提高并发吞吐而改变工业现场同步调用、立即返回结果的语义
- 把同一进程内的多个 session 误认为进程级故障隔离

## 部署控制与状态

部署通道启动、停止、预热和重置后，控制服务在返回结果前通过现有状态监视器合并刷新依赖。依赖该通道的工作流入口按新状态决定能否接收调用。只读状态查询和普通推理不触发这项刷新。通道停止后，关闭自动启动的入口必须等待通道重新就绪。

一个部署的每个调用通道只有一个管理方。同步和异步通道分别管理。工作台与 SDK 通过 HTTP 调用[部署控制服务](../../../backend/service/application/deployments/runtime_controls.py)，正式 Workflow App 通过已有推理网关调用同一服务。默认由推理守护进程持有模型进程。开发配置选择内嵌运行时，由后端服务统一持有。

- 启动、停止、查询、预热、健康检查和重置共用项目及任务类型校验、期望状态、观测状态、代次和进程编号。应用退出只关闭自身的调用通道，不停止共用模型。
- 只有明确登记为执行后清理的临时部署才会在执行结束时申请停止两个通道。任一通道未确认停止时保留部署记录。
- 异步推理使用服务提供的调度归属。通道已停止且允许自动启动时，还需具备部署写权限。图预览不能控制部署。

## 推理请求校验

工作台与 .NET SDK 共用 HTTP 接口。Workflow App 复用发布推理网关和任务服务。通道准备可能启动调度器，必须先检查项目、任务类型、模型参数和图片来源。拒绝的请求不应改变部署期望状态。

| 入口 | 使用规则 |
|---|---|
| 同步推理 | HTTP 请求使用已启动的同步通道。工作流只读用户可调用已运行的模型，不能借助自动启动或故障恢复启动部署。工作流批次在准备进程前校验每一项，冷启动前检查存储和内存图片。共享缓冲区仍由 Worker 持有和读取 |
| 异步推理 | 工作流在图像端口、存储路径、项目文件编号中选一种。服务校验后才允许准备通道，启动后再次核对部署配置。关闭自动启动不影响复用已经就绪的通道 |
| 批量任务 | 上传、数据集版本和项目文件三种来源互斥。上传和 JSON 共用参数限制。排队后部署模型版本或构建发生变化，原任务失败并跳过待处理图片，选择当前部署重新提交 |
| 自动标注 | 仅新建且使用已就绪异步部署的任务需要准备调度器。同步来源、工作流来源和已有请求的重复提交均不创建异步调度器 |

预检只覆盖提交时可判断的错误。执行期间文件被删除、设备掉线或共享缓冲区租约失效仍按运行错误处理。

## 启动与预热

同步和异步部署启动时先加载全部模型会话，再按实例轮转执行预热推理。所有会话健康且预热成功后才开放调用。预热使用正式的预处理、推理和后处理路径。

- `runtime_configuration.lifecycle.warmup_dummy_inference_count` 优先于 `config/backend-service.json` 中的 `deployment_process_supervisor.warmup_dummy_inference_count`。
- 两处都为 `null` 时，运行目标明确为 CPU 的部署每个会话执行一次推理。加速设备和设备仍为 `auto` 的部署沿用合计 6 次的默认值。
- 显式数字表示整个部署的总次数。设为 0 时只加载会话并检查健康。需要多轮预热的工位可按首次业务请求的延迟要求配置次数。原有明确配置不会自动改写。

按同一个进程编号查看启动日志。`spawn-import` 为受管进程启动门放行后至监督器收到首个初始化消息的时间。`operator-threads` 包含推理库导入及线程配置。`model-load` 为加载会话的时间。`warmup` 包含 `first-dummy-inference`，两者不能相加。子进程预热超时详情中的 `worker_phase` 和 `last_phase` 分别指向初始化阶段和请求进度，`phase_elapsed_ms` 从最近一条请求进度算起。进度不会延长等待期限。

配置和逻辑由 Conda 开发环境与同目录 Python 发行包共用。已有发行目录在重新装配后生效，未增加系统依赖或更改模型产物。

## 无 NVIDIA 设备时启动

NVIDIA 发行包可以在没有 NVIDIA 显卡或驱动的电脑上启动。支持 CPU 的自动设备选择会使用 CPU。OpenVINO 的 GPU 和 NPU 仍按 OpenVINO 实际检测结果选择。

- 恢复部署前先检查设备。显式绑定 CUDA 的部署和 TensorRT 引擎在无可用设备时停止相应的同步、异步通道，保留原模型、精度和设备配置。此时点击启动或预热会提示缺少设备。
- 自动恢复的工作流如果固定引用上述部署，或启用的模型加载节点指定 CUDA 或强制 NF4，工作流保持停止，关联触发入口停用。动态传入的部署在调用时检查。
- 恢复显卡和驱动后，依次启动部署和工作流，确认就绪后再启用触发入口。如需在 CPU 上执行原 GPU 任务，需选择支持 CPU 的模型和运行框架。

## 当前状态

运行时配置和 OpenVINO CPU 共享线程配置已经进入公开 API、Workflow service node、Deployment 子进程、runtime adapter 和 Vue 3 发布界面。

当前已经完成：

- `DeploymentInstance.runtime_configuration` 已拆分 `execution`、`lifecycle` 和带 `kind` 判别字段的 `backend_options`。
- 旧 `instance_count` 数据列和 metadata 中的 `deployment_process` 运行配置入口已经移除；迁移会删除旧 deployment 记录，不解释旧数据。
- OpenVINO CPU、GPU、NPU、AUTO 通过统一 compile adapter 应用设备专属属性，并在 health 中返回 requested、effective 和 warnings。
- TensorRT 通过统一 helper 校验并激活 `optimization_profile_index`，pinned output buffer 仍是明确的 session 运行参数。
- health 的 `pinned_output_total_bytes` 汇总所有已加载 session 当前持有的 pinned 输出容量，不等于当前输出 tensor 的逻辑大小，也不包含厂商内部不可观测的内存。提供 `describe_memory_usage()` 的 session 必须返回非负整数 `output_host_pinned_bytes`；多输出模型先汇总各输出，混合 pinned/pageable 内存只计实际 pinned 容量。逐输出明细仍用于诊断，池层不按单一 memory kind 筛选总量。观测异常或损坏快照明确报错，不能伪装为零占用；不持有受管 host 输出的 runtime 保持零占用语义。
- TensorRT conversion 会把 `input_shape_mode`、`optimization_profile_count` 和每个 profile 的输入名及 `min/opt/max shape` 写入具体 `ModelBuild.metadata`；部署表单和后端校验都读取所选 build 的能力，不按模型名或任务类型猜测。
- capability API 按当前机器和 OpenVINO plugin 的 `SUPPORTED_PROPERTIES` 返回可用字段、设备信息和发布默认值。
- 前端只显示目标 backend/device 支持的参数，并展示运行时实际生效配置和警告。
- CPU device resource manager 在 worker 启动前按当前 deployment 自身的 `instance_count` 和物理核心数生成每实例 effective 线程数；其他已启动但空闲的 deployment 不扣减线程容量，也不阻止当前 deployment 启动。
- PyTorch/TensorRT CUDA Deployment 在进程启动边界持有 GPU/MIG `shared` reservation，停止边界释放；多个 Deployment 可并存，Training/CUDA Conversion 的 `exclusive` lease 与其双向冲突。inference 请求热路径不获取设备锁。
- Deployment 子进程按 `instance_count` 创建固定数量的常驻推理线程，单图与批量调用共用容量。只向空闲线程交接请求，满载立即返回 `deployment_inference_busy`，不维护等待队列或自动重试。线程在部署停止时退出，避免每次调用重新创建线程引起推理库线程局部资源持续增长。停机时在途调用尚未退出则不主动释放其模型和 mmap；最终退出仍受 Supervisor 的停机预算约束。

当前仍有下面这些限制：

- `isolation_level` 当前只支持 `session`；一个 deployment 的多个 session 仍位于同一个 deployment 子进程中。
- TensorRT 的 engine 共享、多 execution context、CUDA Graph 和 device memory 策略尚未作为独立字段进入公开配置。
- 多个 deployment 同时满载时的延迟与吞吐取决于 OpenVINO、操作系统调度和现场硬件；需要通过目标机器 benchmark 与 soak 确定容量，不以常驻 deployment 数量代替实时负载。

新增运行参数必须先在共享 Deployment/Runtime contract 中形成统一边界，再由各模型 predictor 适配；不得只在单个 YOLO 或 RF-DETR predictor 中增加孤立字段。

## 核心规则

模型发布运行时配置长期遵守下面这些规则：

1. `instance_count` 是本项目的部署概念，不是 OpenVINO 或 TensorRT 原生属性。
2. OpenVINO 的 `performance_hint` 是高层性能目标，不是延迟 SLA，也不固定等于某个线程数或 stream 数。
3. `inference_num_threads` 只表示 OpenVINO CPU 推理线程限制，不用于 OpenVINO GPU、NPU 或 TensorRT。
4. OpenVINO `num_streams` 在 CPU 和 GPU 上可配置；NPU 是否可写必须以目标机器插件返回的 `supported_properties` 为准，当前 OpenVINO NPU 文档将其列为只读结果。
5. TensorRT 使用 engine、execution context 和 CUDA stream 表达运行并发，不能复用 OpenVINO 字段名掩盖不同语义。
6. TensorRT engine 构建参数与部署运行参数必须分开保存；运行期不能假装修改已经固化到 engine 的构建选项。
7. OpenVINO CPU 新建发布的默认线程数取创建时主机物理核心数并作为 requested 值保存；`auto` 仍可显式选择。启动时根据当前主机物理核心数和本 deployment 的 `instance_count` 生成 effective 值，不改写 requested。
8. 运行状态同时返回请求值和实际生效值，现场性能分析不得只读取创建请求。
9. 创建和启动 OpenVINO CPU deployment 不按其他常驻 deployment 的数量或静态线程配置做准入。每个实例至少配置一个线程；多个 deployment 或多个实例同时满载时允许操作系统共享调度，并明确提示可能的延迟上升。
10. 工业同步推理保持立即执行、立即返回结果的调用边界；当前实现不引入内部等待队列，不自动把 workflow 的多次同步调用合并成 list、batch 或隐藏队列，也不自动改写显式并行分支。
11. CUDA 资源协调只发生在 Training/Conversion attempt 与 Deployment 生命周期边界；禁止在每次 inference 请求中获取 GPU lease。完整规则见 [GPU 设备资源协调](device-resource-coordination.md)。

## 概念边界

### `instance_count`

`instance_count` 表示一个 `DeploymentInstance` 期望创建多少个可独立占用的推理运行单元。它属于平台部署策略。

它不直接说明：

- OpenVINO 编译了多少个 stream
- 每个 OpenVINO CPU 模型使用多少线程
- TensorRT engine 是否共享权重
- TensorRT 有多少 auxiliary stream
- 是否存在进程级故障隔离

后续如果需要明确故障边界，应增加独立的 `isolation_level`：

- `session`：同一 deployment 进程内的独立 session 或 execution context
- `process`：每个运行单元使用独立进程

不能继续通过 `instance_count` 同时表达副本数量、并发容量和故障隔离。

### `performance_hint`

OpenVINO `performance_hint` 是设备插件可以解释的高层目标：

- `LATENCY`：优先缩短单个推理请求的响应时间。
- `THROUGHPUT`：优先提高持续并发请求的总吞吐量，单个请求延迟可能增加。
- `CUMULATIVE_THROUGHPUT`：主要用于 `AUTO` 或多设备组合，让多个设备共同提供吞吐量。
- 未设置：由目标插件使用默认行为。

`LATENCY` 不表示“固定使用全部核心”。以 CPU 为例，OpenVINO 会根据处理器拓扑、模型精度、P-core / E-core 和平台策略推导 `num_streams`、推理线程数、超线程和绑核行为。

OpenVINO ModelBuild 的 `runtime_precision` 标识 IR 权重存储精度，必须保留转换产物的 FP32/FP16 身份；不能据此拒绝在 CPU 或 AUTO 上执行 FP16 压缩 IR。实际计算精度由设备 plugin 和 `backend_options.inference_precision` 决定，推理结果记录编译后的实际精度，包括 BF16。GPU/NPU 可显式配置计算精度，CPU/AUTO 不强制设置 F16 hint。这与 OpenVINO 的[精度控制规则](https://docs.openvino.ai/2026/openvino-workflow/running-inference/optimize-inference/precision-control.html)及[IR 权重压缩接口](https://docs.openvino.ai/2025/api/ie_python_api/_autosummary/openvino.save_model.html)一致。

显式设置低层参数后，低层参数会限制或覆盖 high-level hint 推导出的部分结果。因此前端必须把 `performance_hint` 表述为“性能目标”，不能表述为“线程模式”。

### 请求值和实际值

发布配置必须分开保存或返回下面两组值：

```text
requested:
  inference_num_threads: auto
  num_streams: auto
  performance_hint: latency

effective:
  inference_num_threads: 8
  num_streams: 1
  performance_hint: latency
```

`requested` 表示发布记录的稳定意图，`effective` 表示当前目标机器、当前驱动和当前 runtime 插件上的实际结果。

从 16 核机器迁移到 6 核机器时：

- `requested=auto` 时由新机器重新解析
- requested 为显式线程数时保持该值，effective 按新机器物理核心数和本 deployment 的实例数裁剪
- 每个实例至少配置一个线程；实例数超过物理核心数时仍允许启动并提示满载延迟风险
- 其他常驻 deployment 不参与扣减，不因模型加载数量阻止当前 deployment 启动
- 健康状态和诊断结果明确显示新的实际值

用户显式填写数值时保留该请求值。目标插件不支持或目标硬件范围发生变化时，runtime adapter 应返回明确的降级或裁剪说明，不得静默伪装成原值已经生效。

## 参数支持矩阵

| 参数或概念 | 所属层次 | OpenVINO CPU | OpenVINO GPU | OpenVINO NPU | TensorRT |
| --- | --- | --- | --- | --- | --- |
| `instance_count` | 平台部署策略 | 支持 | 支持 | 支持 | 支持 |
| `isolation_level` | 平台部署策略 | `session` 已实现 | `session` 已实现 | `session` 已实现 | `session` 已实现 |
| `performance_goal` | 平台通用意图 | 可映射 | 可映射 | 可映射 | 只能形成推荐配置 |
| `performance_hint` | OpenVINO高层属性 | 支持 | 支持 | 支持 | 不适用 |
| `inference_num_threads` | OpenVINO CPU低层属性 | 支持 | 不适用 | 不适用 | 不适用 |
| `num_streams` | OpenVINO设备并发属性 | 可写 | 可写 | 按插件能力；当前文档为只读 | 不适用 |
| `num_requests` | OpenVINO请求提示 | 支持 | 支持 | 支持 | 不适用 |
| execution context | TensorRT运行状态 | 不适用 | 不适用 | 不适用 | 支持 |
| CUDA stream | TensorRT运行状态 | 不适用 | 不适用 | 不适用 | 支持 |
| auxiliary stream | TensorRT engine构建和运行 | 不适用 | 不适用 | 不适用 | 支持 |

## OpenVINO 设备配置

### CPU

OpenVINO CPU 的常用运行参数包括：

- `performance_hint`
- `inference_num_threads`
- `num_streams`
- `scheduling_core_type`
- `enable_hyper_threading`
- `enable_cpu_pinning`
- `num_requests`

其中：

- `inference_num_threads` 限制 CPU 推理可使用的逻辑处理器数量。
- `num_streams` 限制可并行处理的 infer request 数量。
- `scheduling_core_type` 用于 P-core / E-core 混合处理器。
- `enable_hyper_threading` 和 `enable_cpu_pinning` 的默认行为与平台、核心类型和性能目标有关。

CPU 发布表单提供“自动”和显式线程数。新建发布默认填入当前机器物理核心数并落库，以便现场节拍测试具有明确 requested 值；需要跨硬件自动重算时可主动选择 `auto`。迁移到不同 CPU 后不自动改写已保存值，启动时按当前 deployment 自身实例数计算并记录 effective 值。

资源调度使用下面的边界：

```text
requested_thread_demand =
  instance_count × resolved_requested_threads_per_instance

effective_threads_per_instance = min(
  resolved_requested_threads_per_instance,
  max(1, floor(host_physical_cores / instance_count))
)
```

`auto` 的 resolved requested 值取当前物理核心数。每个 deployment 独立计算 effective 值，不读取其他 deployment 的启动顺序或配置线程总数。即使常驻 deployment 数量超过物理核心数也允许启动；真实请求同时到达时由 OpenVINO 和操作系统共享 CPU。该规则不引入隐藏等待队列，也不会重启其他正在运行的 deployment。

健康状态同时返回 requested 配置、调度后的 `allocated_runtime_configuration`、CPU manager 快照和 OpenVINO 编译后的实际属性。快照明确标记 `per_deployment_shared` 策略，并把总配置容量与物理核心共享容量分开；配置容量不是实时线程占用。

### GPU

OpenVINO GPU 的常用参数包括：

- `performance_hint`
- `num_streams`
- `num_requests`
- `inference_precision`
- `device_id`
- `queue_priority`
- `queue_throttle`
- `host_task_priority`
- `enable_loop_unrolling`
- `disable_winograd_convolution`

OpenVINO GPU 每个 stream 有对应的 host thread 和 OpenCL queue，但多个队列不保证 GPU kernel 一定真实并行，最终行为取决于硬件和驱动。

同一模型需要多个并发请求时，OpenVINO GPU multi-stream 可以共享权重，通常比重复加载多个模型实例节省显存。但平台仍可保留独立模型实例选项，用于明确的状态隔离或进程隔离场景。前端必须把“共享模型 multi-stream”和“独立实例”显示为不同概念。

`inference_num_threads` 不用于限制 GPU 计算资源。`compilation_num_threads` 只影响编译阶段，也不能替代 GPU stream 或并发设置。

### NPU

OpenVINO NPU 的常用参数包括：

- `performance_hint`
- `num_requests`
- `inference_precision`
- `turbo`
- `tiles`
- `compilation_mode_params`
- dynamic quantization 和 QDQ 优化选项
- `run_inferences_sequentially`

当前 OpenVINO NPU 文档中：

- `num_streams` 是插件返回的只读属性。
- `LATENCY` 下推荐 infer request 数通常为 1。
- `THROUGHPUT` 下推荐 infer request 数通常为 4。
- 默认性能目标是 `LATENCY`。

NPU 参数必须以目标机器的 `supported_properties`、`range_for_streams`、`range_for_async_infer_requests`、`optimal_number_of_infer_requests` 和设备信息为准。

下面这些选项只进入高级设置：

- `turbo`：可能增加功耗、热负载、内存占用和兼容性风险，不作为长期持续负载默认值。
- `tiles`：显式值可能降低跨 NPU SKU 可移植性。
- `compilation_mode_params`：属于编译器高级选项，版本兼容性必须单独记录。

前端不得为了表单统一而给 NPU 提供一个实际不可写的 `openvino_num_streams` 字段。

### AUTO 和多设备

OpenVINO `AUTO` 需要单独表达候选设备和调度意图：

- `LATENCY` 或 `THROUGHPUT` 通常选择适合的目标设备。
- `CUMULATIVE_THROUGHPUT` 可以让多个候选设备共同承担请求。
- startup fallback、runtime fallback 和 schedule policy 属于 AUTO 专属选项。

这些选项不能混入普通 CPU / GPU / NPU 基础表单。当前工业同步调用默认不自动启用 `CUMULATIVE_THROUGHPUT` 或 auto batching。

Windows 上，标准 `AUTO` 部署在插件支持时设置 `ENABLE_STARTUP_FALLBACK=False`，直接预热选中的设备，避免同时维护临时 CPU 会话。仍由 OpenVINO 选择设备，显式 CPU、GPU、NPU 及运行期回退策略保持原配置。同一进程中相同启动策略复用 Core，使模型输出释放前原生插件持续有效。健康信息中的 `EXECUTION_DEVICES` 表示查询时的实际执行设备，`LOADED_FROM_CACHE` 表示编译时是否命中本机缓存。插件未提供的诊断字段可能省略。

RF-DETR segmentation 的 AUTO 会话在所有系统上均要求关闭启动辅助，避免从临时 CPU 切换到 Intel GPU 后无法访问 `pred_masks`。

必要属性通过 Core 配置读回及显式 compile 参数核对；CompiledModel 支持读回时还会核对其值。属性不支持或值不一致时明确失败。effective 诊断包含适配原因、OpenVINO 版本、验证方式和实际执行设备。输出按端口完整名称集合识别，`pred_boxes`、`pred_logits`、`pred_masks` 缺一不可，不把 mask 缺失替换为空结果。冷启动可能延长，需分别测量编译、首帧和稳定阶段。

## TensorRT 配置边界

### 基本运行模型

TensorRT 使用下面的关系表达并发：

```text
serialized engine
  -> ICudaEngine
     -> one or more IExecutionContext
        -> one main CUDA stream per concurrent execution
        -> optional auxiliary streams inside one inference
```

一份 `ICudaEngine` 可以创建多个 execution context，并让多个 context 在各自 CUDA stream 上并行执行。一个 context 不得被多个并发执行无约束共享；并发执行需要独立 context、独立 stream 和正确的 device memory 生命周期。

平台后续需要明确区分：

- engine 副本数
- execution context 数量
- main CUDA stream 数量
- auxiliary stream 数量
- process 隔离数量

这些概念不能继续全部由 `instance_count` 表示。

### Engine 构建期参数

下面这些参数属于 conversion / engine build，不属于普通 deployment runtime 修改：

- FP32 / FP16 / INT8 / FP8 等精度
- dynamic shape 和 optimization profile 范围
- workspace / memory pool limit
- builder optimization level
- timing cache
- tactic 选择和 tactic source
- `max_aux_streams`
- sparsity、refit、版本兼容和硬件兼容设置

`max_aux_streams` 控制单次推理内部的层间并行。它可能降低单次推理延迟，也可能增加 activation memory，不能等同于 execution context 数量。

发布页面应只读展示 engine 的构建摘要。需要修改这些值时，应重新创建 `ModelBuild`，不能修改 deployment metadata 后假装 engine 已改变。

TensorRT engine 的 shape/profile 能力使用下面的标准 `ModelBuild.metadata` 结构：

```json
{
  "input_shape_mode": "dynamic",
  "optimization_profile_count": 2,
  "optimization_profiles": [
    {
      "index": 0,
      "inputs": [
        {
          "input_name": "images",
          "min_shape": [1, 3, 320, 320],
          "opt_shape": [1, 3, 640, 640],
          "max_shape": [4, 3, 640, 640]
        }
      ]
    }
  ]
}
```

静态 engine 也登记 profile 0 和固定 shape，但部署页面不显示可编辑项。动态 engine 只有一个 profile 时只读显示范围；存在多个 profile 时才允许从 build 已声明的 profile 列表中选择。后端按同一份 metadata 校验请求，engine 加载后仍按 `engine.num_optimization_profiles` 做最终校验。

当前 YOLOX、YOLOv8、YOLO11、YOLO26 和 RF-DETR 的正式转换入口仍生成固定 batch、固定分辨率的静态 engine。现有 builder 遇到动态 batch ONNX 时只创建一个 `min=opt=max=1` 的 profile，因此会如实登记为“动态、单 profile”，但不宣称具备真正的动态 batch 范围。后续开放动态 batch、动态分辨率或多输入 profile 时，必须在 conversion request/build contract 中正式定义每个 profile，再由 builder 逐项创建并回写上述元数据。

### 部署运行期参数

TensorRT deployment runtime 后续可以控制：

- CUDA device
- execution context 数量
- 每个并发 context 的 main CUDA stream
- optimization profile 选择
- CUDA Graph 是否启用
- context device memory 策略
- pinned input / output host buffer 策略
- 同步等待策略
- session 或 process 隔离级别

多个 context 并行时会竞争 SM、L2 和显存带宽。TensorRT engine 构建时选择的 tactic 可能假设整张 GPU 可用，并发运行后不一定仍是最优。因此每个 engine 的并发配置必须通过目标 GPU 上的真实 benchmark 验证，不能仅根据 context 数量线性估算性能。

同一 engine 共享多个 context 偏向显存效率；反序列化多个 engine 副本偏向状态隔离；独立进程才提供更强的进程级故障边界。三种模式都可以保留，但必须显式命名并记录实际内存开销。

## 目标配置结构

后续 schema 分成平台策略和后端专属配置。下面的结构用于固定概念，不代表已经发布的 API 字段：

```text
deployment_execution_policy:
  instance_count
  isolation_level: session | process
  overflow_policy: reject
  performance_goal: latency | throughput | balanced
  device_id

backend_options:
  openvino_cpu:
    performance_hint
    inference_num_threads
    num_streams
    scheduling_core_type
    enable_hyper_threading
    enable_cpu_pinning

  openvino_gpu:
    performance_hint
    num_streams
    num_requests
    inference_precision
    queue_priority
    queue_throttle

  openvino_npu:
    performance_hint
    num_requests
    inference_precision
    turbo
    tiles
    compilation_mode_params

  tensorrt:
    execution_context_count
    optimization_profile
    cuda_graph_enabled
    device_memory_strategy
    pinned_output_buffer_enabled
    pinned_output_buffer_max_bytes
```

`overflow_policy=reject` 固定当前同步调用的容量边界：运行单元全部占用时明确返回满载错误，不在 deployment runtime 内增加不可控等待队列。本配置不要求改变 workflow 的同步节点调用方式。

## Capability 和降级规则

后端不得根据静态字段表假定所有目标机器支持相同参数。创建或启动 deployment 时应：

1. 查询目标 backend 和 device 的 capability。
2. 解析 `auto` 值。
3. 应用目标设备支持的显式值。
4. 读取编译后或加载后的实际属性。
5. 返回 requested、effective、device summary 和 warnings。

下面这些情况可以产生 warning：

- 显式线程数超过当前可用处理器数量并被 runtime 裁剪
- 当前 NPU driver 不支持某个高级属性
- GPU/NPU 属性在迁移后回退到 `auto`
- OpenVINO CPU requested 线程总量被资源调度器裁剪
- TensorRT context 并发高于已经验证的 benchmark profile

下面这些无法执行的情况仍应失败：

- 模型或算子不受目标设备支持且不存在有效 fallback
- TensorRT engine 与目标 GPU、TensorRT 或 CUDA 运行时不兼容
- 运行时产物损坏
- 显式配置值语法无效且无法安全降级
- OpenVINO CPU 剩余线程不足以为全部实例各分配一个线程

降级不能静默发生。健康状态、事件和部署详情必须能看到原因和实际值。

## 前端规则

发布界面按目标 backend 和 device 动态显示字段：

- 基础区只显示 device、instance count、隔离级别、性能目标和 precision。
- OpenVINO CPU 高级区显示线程、stream、核心类型、超线程和绑核。
- OpenVINO GPU 高级区显示 stream、请求数、队列和精度控制。
- OpenVINO NPU 高级区显示插件实际支持的属性；turbo、tiles 和编译器参数默认折叠。
- TensorRT 分开显示 engine 构建摘要和可编辑的 deployment runtime 参数。
- TensorRT optimization profile 控件由所选 `ModelBuild.metadata` 驱动：静态隐藏，动态单 profile 只读，多 profile 使用 Vue 下拉框展示索引及每个输入的 `min/opt/max shape`。

所有 `auto` 字段同时显示当前设备的预估或实际值，例如：

```text
推理线程：自动（当前实际 8）
OpenVINO stream：自动（当前实际 1）
```

前端不得：

- 把逻辑处理器数直接标成物理核心数
- 把不支持的字段保存为看似成功的配置
- 把 OpenVINO GPU/NPU 或 TensorRT 参数塞进 CPU 表单
- 把单个 session 的健康状态描述成进程隔离

## 进程内存边界

- inference daemon 管理进程按需加载依赖。部署控制、工作流和空闲 Worker 可单独导入异常检测推理契约，避免在入口导入阶段加载 PyTorch、训练器和后处理模块，见[启动依赖测试](../../../tests/test_backend_runtime_lazy_startup.py)。
- deployment worker 在实际加载 Deployment 时只导入当前 `task_type` 的模型 runtime；classification worker 不应同时加载 detection、segmentation、pose 和 OBB 执行实现。
- 每个 deployment 子进程仍独立持有自己的模型 session、OpenVINO/TensorRT/ONNX Runtime 状态和运行库，这是进程隔离的实际内存成本，不能按实例数假定共享。
- Windows 上普通 Working Set 会把已经触碰的文件映射页计入多个进程，跨进程相加会重复计算；长期审计同时记录 Working Set-Private（或 psutil USS）、Private Bytes、进程角色和系统 available memory。LocalBuffer 的 2 GiB 固定文件映射不等于 2 GiB 私有物理占用。
- 模型 runtime 延迟导入只减少管理进程和无关 task runtime 的常驻内存，不改变实例选择、同步拒绝、warmup、LocalBuffer 或推理结果语义。
- deployment worker 启动后独立监视 inference daemon 父进程。Windows 上父进程被强制结束不会自动回收 multiprocessing 子进程，因此父进程失联时 worker 必须直接退出并释放模型和 mmap guard；不能永久阻塞在 request queue 上成为孤儿进程。正常 shutdown 会先停止 watchdog，再按既有顺序关闭 runtime。
- FastAPI 路由只登记控制面 schema 和 service descriptor。训练、validation session、conversion、evaluation 和 RF-DETR core 必须在实际提交或执行时按需导入；自定义 SAM3/YOLOE entrypoint 只登记线程安全的惰性 handler/provider 代理，节点首次执行或 model session 首次准备时才加载 PyTorch。
- RF-DETR 预训练登记所需的 task/scale 默认输入尺寸属于领域元数据规则，统一由无 PyTorch 依赖的 `model_input_spec` 解析；model core factory 复用同一规则，不允许 seeder 为读取尺寸加载完整模型工厂。

当前运行与回归边界：

- `--reload` 只用于源码开发；映射容量、RSS、Private Bytes 和 USS 含义不同，不能把多个进程的共享映射重复算作独占物理内存。
- 空闲 Workflow Runtime 仍持有常驻进程和资源。生产部署显式停止不需要的 Runtime，当前没有自动休眠、隐式回收或下次调用时隐藏冷启动。
- 控制面导入、空数据 lifespan 和 RF-DETR 预训练登记有独立子进程回归测试，防止路由、节点包或 seeder 提前加载模型依赖。

## 同步调用和 workflow 边界

模型 runtime 资源配置不改变 workflow 的业务语义：

- workflow inference node 仍同步调用已发布 `DeploymentInstance` 并立即取得结果。
- workflow 不负责决定 OpenVINO stream、CPU线程或TensorRT context。
- workflow 可以根据现场业务明确使用一个 For Each 或多条并行分支；deployment runtime 不自动合并、拆分或重写这些调用。
- deployment runtime 不因启用 throughput 配置就自动增加等待队列。
- 实例级 health 公开 `inference_count`、`error_count` 及各自 rollover 数量，用于核对真实并行分支是否落到全部实例；计数只提供审计事实，不参与调度或容量等待。
- 批量推理由独立 Workflow 节点和 gateway `infer_batch` 提供，部署性能配置不会隐式启用。六类任务的结果与异常检测附加图像端口见[批量结果契约](../workflows/json-contracts.md#模型-batch-payload-设计)。首批五类任务的验证记录见[视觉并行与模型批量节点设计](../workflows/vision-parallel-and-model-batch.md)。

### 同步 Batch 实例边界

- Batch 请求一次携带有序 `image-refs.v1` 和一组公共推理参数。
- deployment worker 以非阻塞方式申请一个 infer slot；runtime pool 只获取一次空闲实例，并在整个 Batch 内保持占用。
- 第一版固定按输入顺序在该实例上执行 `sequential-reserved-instance`，不把 Batch 项再次在线程池中并发。
- 无实例时立即返回 `deployment_inference_busy`，不等待、不排队、不重试、不自动拆批。
- 两个健康实例和两条 Batch 分支、且没有第三方调用占用时，两条分支必须各获得一个实例并成功；存在外部抢占时仍遵守立即拒绝语义。
- 原生 tensor batch 只能由 runtime capability 显式声明并由节点显式选择，不能自动改变 engine profile、精度、顺序或结果 contract。
- Batch 结束、失败或取消时必须在 `finally` 释放实例、LocalBuffer reader guard 和全部临时 lease。

## 异常检测纯前向运行时与外部滑窗边界

### PatchCore 的 CPU 推理

`config/backend-service.json` 的 `deployment_process_supervisor.operator_thread_count` 默认使用 `"auto"`。PatchCore 的 ONNX Runtime CPU 部署在物理核心数和 4 中取较小值，按部署实例数均分并向下取整，每个会话至少 1 个算子线程。其他模型、设备和后端保持原先的单线程默认值。显式整数配置继续优先。多个部署可同时执行，线程预算按部署计算，不是整机限额。配置变更后需重启推理服务并核对实际部署。

排查耗时时，分别记录模型加载、预热、已预热会话和端到端调用。PatchCore 的查询位置和记忆库都会随训练分辨率增长。固定核心集比例时，图像边长从 256 增到 640，查询位置约为原来的 6.25 倍，距离矩阵的元素数约为原来的 39 倍。单独放大推理输入会改变特征与记忆库的对应关系。需要更高分辨率时，应在目标尺寸重新建库、标定、转换，再用独立测试集验收。

核对误判时，先用构建的 `source_model_version_id` 确认权重与标定版本，再逐样本比较原始分数、判定、热图和原图掩膜。整图 AUROC 衡量排序能力，即使等于 1，固定工作点仍可能漏检。测试集不能用于调整阈值。

### 运行时契约

工业异常检测任务（`task_type="anomaly"`，完整架构决议见 [ADR-0016](../../decisions/ADR-0016-anomaly-detection-architecture.md)）遵守独立的数值一致性与阈值治理边界：

- 异常检测的[模型与精度清单](../../api/anomaly.md#转换与部署)由服务下发。FP32 是对照基线，FP16 按后端和模型规格开放，INT8 仅保留离线对照能力。TensorRT 校准使用原数据集训练划分中的正常图片。验证集、测试集和预热黑图均不参与校准。不得把校准完成或正常样本通过作为缺陷检出、定位通过的依据。
- **纯净前向静态导出**：第一批 5 模型（`patchcore`、`mh-patchcore`、`efficient-ad`、`supersimplenet`、`dinomaly`）与第二批 4 模型（`inp-former`、`fre`、`foundad` 含 DINOv3 RoPE、`glass`）均支持 ONNX、OpenVINO IR 与 TensorRT Engine 纯前向静态导出，输入 `input: float32[B, 3, H, W]`，输出原始未归一化 `(pred_score: float32[B], anomaly_map: float32[B, 1, H, W])`；归一化、阈值判定、原图坐标还原、热图/掩膜编码与连通域提取统一由四后端共享的 `AnomalyPostProcessor` 在图外执行，四后端实测数值一致性误差 `<= 1e-3`。
- **`AnomalyVFM` PyTorch 专属直接部署与方案 A 跨机迁移包**：`anomalyvfm`（RADIO + DoRA 零样本视觉基础模型）声明 `supported_build_formats = ()`，后端转换服务与前端向导均拦截静态导出并引导在部署向导直接选择 `PyTorch 原始权重（直接部署）`（`sourceKind="model-version"`）。运行设备同时兼容 PyTorch CUDA 与 CPU（推荐 CUDA GPU，选择 CPU 时在前端与运行日志显式提示推理较慢而不硬性阻断）。本地单遍标定生成的 `best.pt` 为 `< 64 KB` 轻量引用结构（记录 `zero_shot_reference=True` 与 SHA-256），避免重复复制 `1.42 GB` 权重；导出跨机部署迁移包时通过 `PortableInference.external_weights_file`（方案 A）自动将 `model.safetensors` 打入归档并纳入 SHA-256 清单，导入端校验哈希并落盘至目标项目受管存储，使目标机在未预置资产目录下也能独立运行。
- **`FRE` 纯 CPU 运行与冻结特征加速**：`fre` 采用冻结 ResNet-50 特征 + 浅层线性绑定自编码器，在无独立 GPU 的纯 CPU 工控机上即可快速完成训练与 OpenVINO / ONNX Runtime CPU 推理。
- **双层阈值治理与只读推理**：`metadata.json`（`amvar.anomaly-artifact.v1`）分离不可变训练标定锚点 `raw_calibration` 与可评估定稿的 `active_thresholds`；部署实例在创建时冻结阈值快照（继承 `ModelVersion` 或显式覆写），单图/批量推理请求与 `core.model.anomaly` / `core.model.anomaly-batch` 节点严格只读锁定阈值，不接受推理期临时阈值覆写。
- **外部滑窗切片集成（Tiled Ensemble）**：高分辨率滑窗切分（复用 `anomalib_core.data.utils.tiler.Tiler` 按行条带切块）、静态 batch 安全分块前向与二维线性羽化拼接（feather blend）完全位于静态导出图之外，由 `metadata.json.tiling` 驱动；默认非滑窗路径维持 `16,777,216`（16MP）上限，仅启用滑窗切片时按受控上限放宽至 `100,000,000` 像素（单边 `<= 16,384`、总切片 `<= 2,048`）。

## 验收规则

相关实现完成时至少满足：

- 同一份发布配置使用 `auto` 时可以在不同核心数的 CPU 上启动。
- 硬件变化不会改写 requested；effective 会按当前预算重新计算，无法满足最小实例预算时返回明确启动错误。
- OpenVINO CPU、GPU、NPU 不共享错误的低层字段。
- TensorRT 构建参数不能在 deployment 页面被伪装成运行期可修改参数。
- 运行详情能够同时显示 requested 和 effective 配置。
- 两实例同步 Deployment 执行图内两个并行模型分支时，两实例计数都必须增长，满载时仍保持立即拒绝而不是排队。
- 两个 12 项 classification Batch 在两个健康实例上并行时逐项结果和单图基线一致，成功率 100%，warm p95 低于 200 ms；该性能目标必须由真实 Runtime 和 Trigger 数据证明。
- 单次 Batch 内的全部项固定在同一实例，结果顺序与输入一致，失败后实例和 LocalBuffer lease 全部回到基线。
- 所有 deployment task type 和 model type 复用同一套配置边界。
- workflow 同步调用语义不因本次配置扩展而改变。
- 并发性能必须由真实 benchmark 和长期 soak 证明，不能用实例数做线性推算。

## 官方参考

- [OpenVINO CPU Performance Hints and Thread Scheduling](https://docs.openvino.ai/2026/openvino-workflow/running-inference/inference-devices-and-modes/cpu-device/performance-hint-and-thread-scheduling.html)
- [OpenVINO GPU Device](https://docs.openvino.ai/2026/openvino-workflow/running-inference/inference-devices-and-modes/gpu-device.html)
- [OpenVINO NPU Device](https://docs.openvino.ai/2026/openvino-workflow/running-inference/inference-devices-and-modes/npu-device.html)
- [OpenVINO Automatic Device Selection](https://docs.openvino.ai/2026/openvino-workflow/running-inference/inference-devices-and-modes/auto-device-selection.html)
- [NVIDIA TensorRT Optimizing Performance](https://docs.nvidia.com/deeplearning/tensorrt/latest/performance/optimization.html)
- [NVIDIA TensorRT IExecutionContext](https://docs.nvidia.com/deeplearning/tensorrt/latest/_static/python-api/infer/Core/ExecutionContext.html)
