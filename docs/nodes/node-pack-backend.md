# 受管节点包后端与验收

本页记录 amvar 第一里程碑 A1 至 B4 已接入的后端路径。默认服务从本机持久库加载启用的版本。安装一个新包无需修改宿主源码或重建工作台。Vue 工作台已接入 v2 管理、按需装载和跨标签页撤销。具体接口和现场操作见[工作台扩展 SDK](node-pack-workbench.md)。

| 范围 | 实现入口 | 使用边界 |
| --- | --- | --- |
| A1 作者契约 | [SDK、双包样例及对照](author-sdk-v1.md) | 使用宿主 Python、SDK 和声明的库。按 ID 与版本调用公开算法、复用数据类型。纯算法不获得生产操作权限 |
| A2 本机安装库 | [管理 API 与 ZIP](../api/node-pack-installation.md) | 独立后端和界面版本、原件、预存、切换、回滚、卸载、操作回执、有效扩展及静态资源 |
| B1 发布与启动 | [发布服务](../../backend/service/application/workflows/app_version_service.py)、[执行身份](../../backend/service/application/workflows/node_pack_execution.py) | 草稿、公开契约和依赖从同一目录快照计算。冻结传递依赖，不自动替换历史工作流 |
| B2 运行占用 | [影响检查](../../backend/service/application/workflows/node_pack_impact.py)、[正式 Worker](../../backend/service/application/workflows/worker/process.py)、[预览准入](../../backend/service/application/workflows/preview/package_access.py) | 覆盖启动、执行、异步排队、无持久记录的事件、调试及实际回收 |
| B3 项目实例 | [后台服务 API](../api/node-pack-services.md) | 项目内可创建多个实例，整机排他占用已声明资源。恢复显式运行意图，撤权或停用后停止 |
| B4 后端验收 | [短程基线](../../tests/node_pack_runtime_smoke.py)、[工位验收设计](node-pack-acceptance.md) | 同机样例核对结果和恢复行为，现场节拍及误漏检按工位独立判定 |

## 配置、信任与迁移

- 开发态先执行 `conda activate amvision`。默认根为 `dataset_storage.root_dir` 同级的 `node-packs`，可通过 `custom_nodes.installation_root` 指定独立持久路径。整机各进程必须共享同一个根、项目库和数据区。多套互不共享的安装目录无法协调同一物理设备。
- 默认服务只注册 v2 节点包管理接口。单独显式传入 `custom_nodes.root_dir` 的源码工具和回归环境继续扫描对应开发目录，不叠加安装库。生产配置不要指定旧源码路径。旧包、旧工作流和旧版 ZIP 不会自动转成受管包。
- 程序、同目录 Python 和 SDK 随发行物更新。包本身使用单个 ZIP，界面使用预编译离线资源。目标机无需另装 Node 或为每个包安装 Python。驱动及厂商运行库仍需按工位准备。相机型号、连接寿命、触发、采集和恢复策略均由设备包控制。
- 本地自研包可直接启用。注册检查、受管进程和超时处理适用于可信代码，不能隔离恶意 Python 或同页面脚本。API 仅解析静态描述和目录，注册检查在候选进程内执行。生产和预览只载入所需处理器及其依赖。
- 新状态写入安装库及新发布的依赖清单，未增加数据库表。维护前备份应用数据库、工作流对象存储和整个安装根。升级使用新的程序目录，保留数据区。卸载取消选择并保留归属和历史，当前没有自动清理旧原件的策略。禁止手工删除锁文件或修改活动指针。

## 安装恢复和跨进程同步

- [安装器的 _recover](../../backend/nodes/node_pack_installation.py)在写锁内比较事务日志与生效指针。指针仍指向原快照时补失败回执，已指向新快照时补成功回执。最终回执已写入时保留完成时间。日志、回执或指针互相矛盾时停止恢复，保留现场核查。参见[进程中断与磁盘写入失败](../../tests/test_node_pack_process_crash.py)和[损坏回执及回滚原件](../../tests/test_node_pack_release_recovery.py)。故障注入未覆盖实体断电。
- [服务目录](../../backend/nodes/node_catalog_registry.py)在受管模式读目录时调用 [sync](../../backend/nodes/local_node_pack_loader.py)，对照同一安装根的生效指针。后端组合变化才重建目录，单独切换 UI 只更新指针。[预览 Worker](../../backend/service/application/workflows/preview/package_access.py)在任务边界独立取得使用权并复算范围。生产 Worker 按已发布身份启动，运行中不热换处理器。跨进程可见性取决于下一次读目录或任务准入。
- [执行锁](../../backend/service/application/workflows/node_pack_execution.py)记录节点定义摘要、包版本、后端内容摘要、直接依赖版本及[宿主依赖身份](../../backend/nodes/node_sdk_validation.py)，逐包覆盖传递依赖。恢复原 ZIP 后仍须核对目标环境。仅引用内建节点时不生成包执行锁。参见[菱形依赖升级](../../tests/test_node_pack_dependency_graph.py)、[残缺执行锁](../../tests/test_node_pack_workflow_execution.py)和[发行环境依赖](../../tests/test_node_pack_release_dependencies.py)。

## 切换后端

1. 管理员用 `node-packs:manage` 预检并按原件预存候选。登记待补依赖的包可以保存原件，启用前必须通过完整检查。读取 `impact.published`、`drafts`、`runtimes`、`services` 和 `blockers`。不可见项目仍参与阻断。
2. 先关闭相关入口，排空同步和异步请求，停止受影响实例及后台服务。生产 Worker 的父进程在创建进程前按冻结清单取得共享使用权，子进程独立持有。启动前核对清单、文件指纹与执行身份，通过后才注册处理器，就绪前再次检查。停止要核对同一进程的回执、退出和资源回收。空的停止响应不能覆盖已有的失败回执。
3. 管理员重新预检并提交。安装器在控制锁和相关包排他锁下复核基准、影响与占用。相关生产进程、内存中的执行令牌、排队请求、已启用或未退出的触发入口、受管服务、预览或未确认释放会阻止切换。后台服务退避期间保留运行意图，升级前也需停止。若直接停用或卸载包，先撤销其服务的运行意图。失败后按操作编号读取实际回执，不自动重放业务动作。
4. 切换只改变本机选择。原发布的 `published` 或 `archived` 和实例原绑定保持不变。后端变更不会要求所有旧发布先完成适配。界面单侧更新不改变执行身份，受保护调试持有对应界面使用权。无关生产实例继续运行。
5. 用 `workflows:read` 查询 `GET /api/v2/workflows/app-versions/{workflow_app_version_id}/execution-status?project_id=...`。`review_required` 只表示执行身份是否需要复核，不表示有权启动或硬件已就绪。`details` 给出缺失节点或变更包及版本、字段差异。依赖失配时禁止新建绑定、选版和手动启动，明确失配的恢复任务暂停自动重试，触发入口等待就绪。
6. 复核草稿，重新发布，在已停止的实例中以当前 generation 明确选版，再启动并核对输入输出映射。也可恢复全套原依赖并重新校验。不得直接改写历史发布、删除故障记录或自动重放上一条拍照、写设备、提交任务请求。

## 预览复核

普通预览沿用 [v1 会话](../api/workflow-preview-sessions.md)。受管节点通过后端 `metadata.requires_preview_review` 声明运行前必须复核，`requires_execution_review` 继续用于发布身份。工作台扩展必须精确匹配后端并为受保护的节点提供 `previewReview`。缺失或失配时拒绝该操作。

1. 使用 `workflows:write`，按已授权主体创建预览会话并订阅。在 `POST /api/v2/workflows/preview-reviews` 提交 `session_id` 和 `run`。其中 `run` 与 v1 提交体完全相同，包括请求编号、文档修订、图、参数、输入和目标范围。
2. 服务端解析实际执行范围和上游，返回 `required`、`nodes`、`execution`、`ui` 与 `review_digest`。需要复核时，展示原参数和摘要，经确认后将摘要放入 `confirm_digest`，携带相同内容再次提交到该地址。
3. 将返回的 `token` 放入 `X-Preview-Review`，在 `expires_in` 指定时间内向原会话提交完全相同的运行。默认 90 秒，凭证只能消费一次，重启失效。修改参数、目标、所有者或执行身份后需要重新复核。相同已受理请求按原请求编号去重，不再次执行。
4. 凭证只用于本次试运行，不授予生产写入、业务管理或独立服务启动权限。实时控制继续受原会话、当前运行、交互目标和参数修订限制。

## 已验证范围

| 复现文件 | 观测 |
| --- | --- |
| [安装器](../../tests/test_node_pack_installation.py)、[发行配置](../../tests/test_node_pack_release.py) | 原件下载、错误注册、操作重试、指针切换前后中断、预存、UI 资源及发行目录覆盖保护 |
| [正式执行](../../tests/test_node_pack_workflow_execution.py)、[恢复与并发](../../tests/test_node_pack_workflow_recovery.py) | 业务图仅引用消费包。提供包变更后旧版被阻止，复核选版后结果由 42 变为 63，回滚路径保持 42。预检后新增占用会被拒绝，核心实例保持同一 Worker |
| [异步与事件](../../tests/test_node_pack_trigger_switch.py) | 使用真实 Worker，控制派发窗口并注入目录事件。持久 Run 和无 Run 事件在排队时都能阻止升级，重复事件去重，恢复不重放 |
| [预览](../../tests/test_node_pack_managed_preview.py)、[项目服务](../../tests/test_node_pack_services.py) | 验证确认凭证、真实预览进程、跨项目资源冲突、重启、退避、停止、撤权和业务去重。训练提交替换实际入队动作 |

开发环境的短程复现命令如下。各组并行时需使用独立测试目录。

```powershell
conda activate amvision
python -B -m tests.node_sdk_smoke
python -B -m tests.node_pack_runtime_smoke --count 100
python -m pytest tests/test_author_node_sdk.py tests/test_node_sdk_images.py tests/test_node_pack_installation.py tests/test_node_pack_services.py tests/test_node_pack_release.py
python -m pytest tests/test_node_pack_workflow_execution.py tests/test_node_pack_workflow_recovery.py tests/test_node_pack_managed_preview.py tests/test_node_pack_trigger_switch.py
```

本机 Windows 开发环境用 TestClient 同步请求、真实生产 Worker 和跨包 JSON 算法进行了两轮短测。每轮预热 8 次后串行测量 100 次，全部返回 42。吞吐按各次调用耗时之和折算。停止后均确认回执、进程退出并重新取得排他锁。

| 本机观测 | 第一轮 | 第二轮 |
| --- | ---: | ---: |
| Worker 启动（ms） | 6895.59 | 4909.93 |
| 中位数 / P95 / P99（ms） | 46.60 / 61.08 / 66.51 | 35.38 / 45.13 / 52.63 |
| 最慢一次（ms） | 73.34 | 82.87 |
| 串行调用（次/秒） | 20.62 | 27.60 |
| Worker 工作集首末（字节） | 241913856 → 241999872 | 241823744 → 241909760 |
| Worker 句柄首、末、峰值 | 444 / 444 / 444 | 444 / 444 / 444 |

该结果包含本机 API 和运行记录开销，不包含真实网络、相机或模型推理。两轮采样时系统负载不同，不能据此推断版本间的性能变化或长时间运行的资源趋势。

同目录 Python 对照见[作者 SDK](author-sdk-v1.md)。上述观测没有工位阈值。[D 阶段](node-pack-stage-d.md)保留软件专项实测限制。E 阶段已验证 13 个包并完成本机工作流适配和新版发布。F 阶段已完成三种 Windows CPU 发行形态的无硬件验证，范围见[发行记录](node-pack-release.md)与[实施进度](node-pack-progress.md)。

其他发行环境具备条件后，用同目录 Python 复核依赖身份和回滚。核对后端切换后的目录、旧发布阻断及恢复结果。启用独立工作台进程时，再对照两个进程读取的目录，并确认单独更新 UI 不重启无关 Worker。实体断电、真机节拍与工位模型指标待现场验证，长测按单独安排执行。联合导出模型、工作流和多个包暂缓。
