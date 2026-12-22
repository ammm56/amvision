# LocalBufferBroker

## 定位与状态

LocalBufferBroker 是同一主机内 backend-service、deployment runtime、Workflow Runtime 和其他 Worker 之间传递大图片与视频帧的共享内存数据面。控制消息只携带引用和元数据，像素字节由消费者直接读取 mmap，避免 Base64、JSON 和重复整图复制。

当前实现使用固定总容量 arena、动态 extent、lease 和控制协议，并由 buddy allocator 依据精确 `content_length` 分配最小可容纳的连续 extent。持续验证条件见[LocalBuffer 与 Trigger 数据面验收](../../development/shared-memory-data-plane-reliability-implementation.md)，架构决策见 [ADR-0008](../../decisions/ADR-0008-local-buffer-fixed-arena-allocation.md)。

LocalBuffer 不是持久化存储、任务队列、图片 codec、跨主机协议或 Workflow Trigger mailbox。

LocalBuffer 是本机跨进程短期图片的共享数据面。当前 Workflow 执行内仍通过 `ExecutionImageRegistry` 保存 bytes/matrix 并传递 `memory image-ref`，在同步模型调用或 Trigger 输出交付边界转换；并非每个节点输出都会立即分配 arena。执行级 memory handle、BufferRef/FrameRef 与持久 ObjectStore key 的生命周期见[图片数据面](image-data-plane.md#全项目统一图片边界)。

## 进程与 owner

- `LocalBufferBrokerSupervisor` 管理 broker companion process；
- broker process 是 allocator、descriptor、lease 和 deadline 的唯一写入 owner；
- `LocalBufferClient` 负责 allocate、commit、acquire、transfer、release 和状态查询；
- Python direct reader/writer 和 .NET SDK 只通过受限 locator、guard 和精确 mmap view 访问图片 bytes；
- backend-service takeover 只在验证旧 owner 后接管，不允许同一 root 出现两个 allocator owner。

唯一主 arena 由 backend-service、Workflow Runtime、各种节点、同步 Deployment 和本机 Trigger 共享，按实际在途图片动态占用；不按 Runtime、Deployment、TriggerSource 或节点数量静态预留。持久异步 deployment 使用 ObjectStore，不创建独立图片 arena。LocalBuffer 消费者借用只读 mmap view；需要跨进程发布新像素时申请新 extent 并发布不可变引用。进程内节点也可以先把新矩阵登记到执行级 registry。零整图复制指消除协议和模块桥接中的可避免副本，不包括解码、颜色转换、裁剪、绘制和模型预处理必需的算法写入。

实现位于 `backend/service/application/local_buffers/` 和 `backend/service/infrastructure/local_buffers/`。

过期与撤销回收由 Broker owner 的事件循环按单调时钟推进，持续有请求和空闲时均检查到期时间。普通 TTL 使用 `expire_interval_seconds`；已撤销 lease 每 0.5 秒检查 reader guard，不因超时强行复用仍被借用的图片。HTTP Supervisor 不再通过周期性 RPC 发起清理，因此 HTTP 繁忙或控制往返超过预算不再中断后台回收。没有增加业务队列、自动重发或推理等待。

`status.housekeeping` 提供 owner、清理耗时、最近成功时间、当前错误与最近错误；两个清理动作分别保留错误，只有同一动作恢复才清除当前错误。`expire_loop_running` 表示已确认的 Broker TTL 清理已启用，不再表示 HTTP 中的线程；状态查询失败时为 false。清理仍可能受操作系统调度影响，健康状态如实暴露失败，不把进程存活等同于清理成功。

同步 client 超时后只记录有界的请求 identity。后续调用在原有超时预算内丢弃已知迟到响应；未知 identity 仍报错，原请求不会重发。此机制避免一次迟到响应污染后续调用，不改变 allocate/release 的业务语义、mmap 布局或 .NET SDK 协议。

## 文件目录

当前共享根由中立的 `local_memory.root_dir` 配置，默认保持 `./data/buffers`，不能收窄为某个 LocalBuffer 子目录，因为 Inference/Workflow Trigger/Training Telemetry Channel 也从该根派生。LocalBuffer 只消费其中的 `local-buffer/` 子目录，且不会与 LocalMessage 共享 enable、owner 或生命周期。

```text
data/buffers/
├─ .local-buffer-broker.lock    Broker companion process 单实例与接管锁
├─ local-buffer/
│  ├─ images.mmap           主图片 bytes，arena_id=local-buffer-main
│  ├─ state.mmap            固定 header、allocation 与 lease 状态
│  ├─ access.guard          publication/writer/reader byte-range guards
│  └─ owner.lock            Broker 单 owner lock
├─ local-message/
│  ├─ inference/
│  │  ├─ mailbox.mmap
│  │  ├─ access.guard
│  │  └─ owner.lock
│  ├─ workflow-trigger/
│  │  ├─ mailbox.mmap
│  │  ├─ access.guard
│  │  └─ owner.lock
│  └─ training-telemetry/   每个训练 Worker 的独立 EventRing
```

根目录 `.local-buffer-broker.lock` 只保护 Broker companion process 的单实例启动、进程身份记录和 backend-service takeover；`local-buffer/owner.lock` 只保护图片 arena allocator owner。两者职责不同，不能合并为同一个锁，也都不以文件存在表示存活。Inference/Workflow Trigger Mailbox 与 Training EventRing 的 `owner.lock` 只保护各自物理 Channel，不参与图片 allocator 所有权。

该目录树描述当前实现。三类结构化 Channel 已按 [ADR-0009](../../decisions/ADR-0009-local-message-channel.md) 原子迁移到 `local-message/`。它们共享底层 engine，但不会合并 owner、epoch、descriptor、page pool 或容量；旧 `inference-control/` 与 `workflow-trigger/` layout 不再读取。

约束如下：

- 正式图片数据面 mmap、guard 和 owner lock 只能位于 `data/buffers/` 的明确子目录；
- 不在仓库根、`data/files/`、`data/queue/`、`.tmp/`、系统临时目录或 SDK 配置目录创建正式 mmap；
- 训练遥测不承载图片，使用 `data/buffers/local-message/training-telemetry/` 的独立 EventRing，但始终不属于 LocalBuffer 图片 arena；
- 发行包使用发行应用根下的 `data/buffers/`，不能引用源码工作区绝对路径；
- 测试可重定向到 `.tmp/<test>/buffers/`，但使用同一 binary layout、guard 和路径 containment；
- 文件由 Broker/daemon owner 创建，SDK 不创建或选择 arena/metadata 路径；
- locator 打开前解析绝对路径；SDK 只从配置包取得受信 `data/buffers` 根目录，arena 文件名、容量、descriptor/guard 几何和 layout fingerprint 从 allocator header 自动发现并与本次 allocation fingerprint 交叉校验。

## 固定 arena 与动态 size class

backend-service 主 arena 默认总容量 2 GiB，最小 block 1 MiB，单次连续分配上限 1 GiB。Broker 根据精确 `content_length` 选择最小可容纳 buddy order；1、2、4、8、16、32、64、128、256、512、1024 MiB 是动态 size classes，不是固定 pool 或调用参数。

正式 Broker 使用64-bit进程。2 GiB 是固定逻辑 arena/file容量，不代表全部页面始终锁定在物理RAM；文件支持 mmap 仍可能被操作系统分页或异步写回。启动必须校验文件长度、可写空间和 layout fingerprint，默认不为获得表面基准数据而预触碰整个 arena。

每个 lease 保存：

- `content_length`：可读取、校验和传递的精确有效字节；
- `allocation_capacity_bytes`：buddy block 容量；
- offset/order：allocator 回收与合并所需信息。

图片必须保持一个连续 extent。LocalBuffer 不用 page chain，不做活动 block compaction，不在运行时扩展 mmap，不创建 dedicated 临时 mmap。连续容量不足时立即失败；不排队、不重试、不 fallback。

默认 `huge_reserve_bytes=0`。这表示 arena 能在连续空间存在时支持 1 GiB 图片，但不保证任意碎片状态下都成功。现场需要 1 GiB 硬保证时显式保留 1 GiB 高地址区域；普通 lease 和 frame channel 不借用该区域，其容量成本必须在 health 中可见。

general 区由一个或多个 `max_allocation_bytes` 大小的顶级 buddy root 组成，root之间不合并。free list按 order 分桶并按offset升序；分配优先最低offset，split继续使用低地址child并归还高地址child，从而聚集常用小图并尽量保留高地址大连续extent。相同请求序列必须得到确定性的offset结果。

## allocator metadata

allocator metadata 使用固定 header 和 descriptor 表。descriptor 数量为 `arena_size_bytes / min_block_size_bytes`，默认 2048。当前开发期只保留一个现行 `v1` layout，不维护旧布局或 `v2` 兼容层；header 固定 layout version/fingerprint、arena 几何、guard 几何、broker epoch 和 publication generation。

descriptor 是活动 allocation、identity 与恢复的持久化事实，保存固定长度 state、descriptor index/generation、offset/order/capacity、content length、lease identity、128-bit opaque owner token、deadline 和必要 checksum/flags。media type、shape、dtype、layout、pixel format、可变 owner 文本和业务 JSON 不进入 descriptor。

buddy free lists 只保存在 Broker 进程内，启动时从 descriptor 和 guard 状态重建。descriptor 已按最小 block 数配置，正常满载不应先耗尽 descriptor；提前耗尽属于 allocator 完整性错误。

## 引用与所有权

公开 `BufferRef.v1`/`FrameRef.v1` 是定位和图片表示契约。目标 locator 至少包含：

- arena id；
- descriptor index/generation；
- broker epoch；
- offset；
- content length；
- allocation capacity；
- shape、dtype、layout、pixel format、media type 和 readonly。

公开引用不承担权威 owner、deadline、guard 或清理授权。服务端所有权操作使用私有 `LeaseOwnershipReceipt`，额外保存 expected owner kind/id、deadline、guard identity、layout fingerprint 和完整 extent identity。

locator 不携带可由请求选择的 mmap/metadata/guard路径。SDK从受信 `buffers_root` 派生固定主 arena 文件，再从 allocator header发现真实容量、descriptor/guard几何、epoch和layout fingerprint；worker按服务端 arena registry解析。旧 `size`、`generation`、`slot_capacity_bytes` 和 `pool_name` 不进入新layout，分别使用 `content_length`、`descriptor_generation`、`allocation_capacity_bytes` 和 `arena_id`。展示用 `buffer_id` 不能作为回收凭据。

`arena_id` 固定为 `local-buffer-main`，配置为其他值时启动校验直接失败。同步 Workflow、Trigger 和 Inference 只解析该主 arena；持久异步 deployment 使用 ObjectStore key，不创建第二个图片 arena。

该规则只约束短期 LocalBuffer locator，不删除 `image-ref.v1` 已有的 ObjectStore 相对路径或受控本机绝对文件路径能力；文件输入与 mmap arena 是两种不同 transport kind。

generation、epoch、owner fence 和 guard 共同防止旧引用读取/释放新 lease。只按 buffer id、lease id、offset 或路径回收都不成立。

## guard 和 publication

每个 descriptor 固定分配：

- 1 个 publication guard；
- 1 个 writer guard；
- 64 个 reader guard。

producer 必须先取得 writer guard，再在 publication guard 内重验 descriptor/receipt，成功后才能创建 writable view。consumer 必须先取得一个 reader guard，再在 publication guard 内重验完整 locator，成功后才能创建 readonly view。

Python owner 与 external access 对短 publication guard 采用有界阻塞等待：无竞争立即进入，发生锁竞争时按 0.25 ms 间隔等待，最多 250 ms 后明确报错。取得锁后仍核对 arena、broker epoch、descriptor generation、extent、状态与 deadline。此等待仅处理短 descriptor 临界区，writer/reader 槽位与回收探测仍保持原有非阻塞语义；真实文件 I/O 故障立即传播，不当作锁竞争重试。合法 owner 转交保持公开 locator 有效，extent 回收复用后的旧 generation 必须被拒绝。

Python owner 和 external access 分别复用短 publication guard 的独立句柄，每个映射最多保留 8 个空闲句柄。借用时校验文件身份和长度，活动锁不共享句柄。超时、锁操作故障或映射关闭时释放相应句柄。长时间持有的 writer 和 reader 仍使用独立句柄。

Broker 回收先在 publication guard 内发布 `REVOKING`，释放内部 guard 后以一次非阻塞范围锁覆盖当前 descriptor 的 writer 和全部 reader 字节。该范围从 writer 起，长度为 `1 + reader_guard_slots`，不含 publication 字节和相邻 descriptor。任一槽位被占用则整个范围获取失败，保持 `REVOKING`，超过 grace 后进入 `QUARANTINED`。成功后持续持有范围锁，按 `allocator lock -> publication guard` 重验身份和状态、提高 generation、发布 FREE 并合并空闲块。释放内部锁后按原起点和长度解锁。frame 覆盖也使用这一范围锁。公开布局、单槽读写和 SDK 协议不变。Broker 不能等待 libzmq tracker，ZeroMQ tracker 只由 adapter 进程的 transport-lifetime registry 管理。

Broker 同时需要内部锁时固定使用 `allocator lock -> publication guard`；SDK 不取得 allocator lock。任何路径都不能持有 publication/allocator lock等待外部 writer/reader guard，也不能使用 `publication guard -> allocator lock` 的反向顺序。

`owner.lock` 和 `access.guard` 都只是操作系统锁使用的稳定文件身份，文件存在本身不表示仍被锁定。权威状态是存活进程持有的文件 handle 和 byte-range lock：

- Broker 启动时取得并持续持有 `owner.lock` 的 byte 0，只有该 handle 释放或进程退出后，新 owner 才能接管；强制结束进程时由操作系统释放 lock，遗留的空文件不会阻塞下一次启动；
- 只有创建新 arena 的 owner 可以首次创建并固定 `access.guard` 长度；已有已发布 header 的 arena 缺少 guard、长度不符或 layout 不匹配时直接拒绝启动，client/SDK 不得补建、扩容或截断；首次初始化若在 header publication 前中断，下一 owner 可在确认 metadata 仍为全零未发布状态后完成 guard 创建和 header publication；
- Broker、Python external access 和 .NET mapping cache 在整个映射生命周期持有同一个 guard 文件身份。Windows handle 不允许 delete/rename/replace sharing，防止路径被替换后不同进程锁住两个不同文件；
- 每次短 guard 只打开已经验证的文件并取得指定 byte range，guard 后仍必须重新校验 descriptor identity；文件名、路径或文件存在不能代替该校验；
- 正常关闭顺序固定为：停止新借用、等待活动 view、关闭 view/mapping、关闭数据文件、关闭 guard identity handle，最后释放 owner lock。活动 view 或资源关闭失败时进入可重试 `close_blocked`，不得提前释放 owner lock；释放 view 后重试同一个 `close()` 完成收敛。

当前 [mmap 原语](../../../backend/service/infrastructure/ipc/mmap_primitives.py) 已实现 Windows byte-range lock 与 Linux 64-bit `F_OFD_SETLK`，Linux 使用独立 open handle 的锁语义，不回退到进程级 `lockf`。Windows 与 WSL Ubuntu 的既有进程/IPC 验证范围见 [运行时修复结果](../../development/runtime-repair-results-20261015.md)；Windows Python/.NET 互操作结果不能推导为 Ubuntu .NET SDK 验收，也不能作为新增点云数据面的验证结果。macOS 当前不在该原语支持范围，不能仅凭相同二进制 layout 宣称支持。平台适配不改变公开 mmap layout。

状态统一为：

```text
FREE -> WRITING -> ACTIVE

WRITING -> REVOKING -> FREE
                    -> QUARANTINED -> FREE

ACTIVE  -> REVOKING -> FREE
                    -> QUARANTINED -> FREE
```

## 生命周期

普通 lease：

```text
allocate -> write/commit -> reader guard -> read -> release
```

External SDK writer 的 publication 顺序更严格：取得 writer guard与publication guard重验后写入，销毁写 view并释放 writer guard，再发布 REQUEST；Broker 重新取得 writer guard并校验 receipt 后才执行 commit/ACTIVE publication。SDK 不能在仍持有 writer guard 时等待 Broker commit。

External Trigger 输入：

```text
workflow-trigger-write
  -> workflow-runtime
  -> workflow-trigger-response（仅当同一图片被选择为结果）
```

WorkflowRun 建立并取得真实 Runtime/executor permit 后、提交 worker 前执行第一次条件 owner transfer。Run 创建或 admission 失败按 writer receipt 回收；transfer 成功但 worker 提交失败按 Runtime receipt 回收。不能跳过第一次 transfer 后假设输入已属于 Run。

图片输出在 worker cleanup 前完成规范化与批量 handoff。所有可读取 RESPONSE在 publication前生成独立`response_ack_deadline_ns`；成功图片结果必须先以batch CAS把全部输出lease的owner和deadline同时切到response owner与同一ACK deadline，再发布descriptor RESPONSE。失败、deadline、busy和capacity RESPONSE同样有ACK deadline但不携带未完成handoff的图片。local-shared-memory 低层 SDK lease 持有reader guard到`Dispose`/`DisposeAsync`，先使view失效并释放guard，再发布ACK；高层 Runner 物化为统一 `TriggerResult.ImageAttachments` 后在返回前释放并 ACK。JSON-only 不复制图片并可直接 ACK。

## 图片格式边界

LocalBuffer 只保存 bytes 和生命周期：

- raw BGR24/Mono8 根据显式 shape/dtype/layout/pixel format 建立矩阵 view，不执行 codec decode；
- BMP/JPEG/PNG 等 encoded bytes 原样存储，首次矩阵消费时解码一次；
- Broker 不探测格式、不转换颜色、不编码图片；
- 直接图片输出继续使用 LocalBuffer；显式 Base64 节点产生受 mailbox/HTTP 容量约束的 JSON；
- 需要长期保留或跨重启的结果转存 ObjectStore/明确保存位置。

## frame channel

frame channel 是对一组 extent 的长期预留，不是另一个 pool。创建时必须提供 `frame_count` 和 `max_frame_content_length`，Broker在一个allocator临界区内为全部帧预留同一最小可容纳order；全部descriptor初始化后才发布channel，任一extent失败则回滚本次全部预留。帧写入保存实际content length，超过max立即拒绝；channel销毁时等待所有reader guard释放后再归还和合并extent。

## 64-bit 运行边界

.NET SDK 缓存 arena 文件 handle，普通 lease 按 descriptor generation、offset 和 capacity 建立精确 view并随结果生命周期释放；不能沿用固定 slot view cache。

backend、Broker、Workflow/deployment worker、独立运行时和仓库内 .NET SDK全部只支持64-bit；.NET SDK固定x64并在创建client时校验进程架构。项目不提供32-bit view配置、容量协商、错误分支或降级路径。SDK配置包只固定受信 `buffers_root`；不复制arena容量、内部路径、reader guard数量或图片上限，也不接受请求载荷指定任意文件。

## 满载语义

错误至少区分总容量不足、连续块不足、hard reserve不可用、单请求超限和allocator完整性错误。所有满载立即返回，不引入业务请求队列、重试、压缩、移动、临时文件或跨通道fallback。

Workflow Runtime gate、TriggerSource 单在途 permit、executor permit 和 LocalBuffer capacity 是独立资源，必须分别报告，不能按已部署 Runtime/TriggerSource 总数量静态预占图片内存。

## 健康与指标

health 至少报告：

- arena/general/huge reserve总容量，以及general/hard reserve各自的free容量；
- allocated capacity、published content、rounding waste；
- general/hard reserve分域的reserved-writing、active、frame reserved、REVOKING、QUARANTINED容量；hard reserve的frame reserved固定为0；
- 各 order free block 和最大连续块；
- 只按general free和largest general free计算的external fragmentation；
- active owner/lease、generation、deadline；
- total/contiguous/max/reserve/integrity分类失败；
- stale fence、guard wait、orphan/recovery 和 broker heartbeat。
- `lifecycle_state`、`active_borrow_count` 和 `close_blocked_count`，用于区分正常运行、正在关闭和被未释放 view 阻塞；
- event router 的 active client channel、active forward thread、pending response route、closed channel、forward/drop error；短生命周期 client close 后 active/pending 必须回到调用前基线。

`rounding_waste_bytes` 只表示 block rounding，不混入 frame reserve、hard reserve 或 quarantine。

health 必须直接校验容量守恒：`general_total = general_free + general_reserved_writing + general_active + general_frame_reserved + general_revoking + general_quarantined`；hard reserve使用相同公式但没有frame bucket；`arena_total = general_total + huge_reserved_total`。`allocated_capacity`只是reserved-writing、active和frame-reserved的派生汇总，不能重复计数。守恒失败时服务降级并停止新allocation。

每个 `LocalBufferBrokerClient` 独占 supervisor 为其建立的 event channel。`close()` 必须发送无响应注销事件：同进程 route 同步移除，跨进程 route 由 forward thread 在处理关闭事件后移除并关闭队列。请求是同步的，关闭前不得存在未消费 response；router 停止时仍统一清理全部剩余 route。健康检查、Preview 和一次性控制调用不得因重复创建 client 让 active channel 单调增长。

## 启动、重启与迁移

- 每个 Broker root 只有一个有效 owner；
- Broker 重启提高 epoch，并从 descriptor/guard 重建状态；仍被旧进程持有的 extent 进入 REVOKING/QUARANTINED，不直接复用；
- layout fingerprint或文件大小不匹配时拒绝启动，不能自动 truncate；
- 固定 pool/slot 到 arena 是开发期一次性迁移：停止服务和 SDK、确认 guards 全部空闲，离线移走或删除 `data/buffers/local-buffer/` 中的短期 arena 文件，再启动新代码完成重建；当前 maintenance CLI 不提供 LocalBuffer 重建命令；
- 新实现不保留固定 pool 双读、旧 BufferRef layout 或旧 SDK 映射兼容路径；
- 日志按日期轮转，异常包含 arena/descriptor/generation/owner/deadline，不记录图片内容。

## 明确边界

- publication guard 的 250 ms 等待超时与失效 identity 分开处理。维护扫描保留当前租约，后续轮次继续检查；显式操作通过既有 `operation_timeout` 错误返回，不报告 `stale` 或已释放，也不隐式重放有副作用的请求。客户端超时后保留释放凭据。
- mailbox 请求扫描和终态巡检只尝试一次 descriptor guard，锁忙即跳过，不等待其他请求的发布或 ACK。状态低字节只用于筛选请求候选，锁内仍校验完整状态、epoch、generation、deadline 和 CRC；不改变 mailbox v1 布局或回收条件。
- 单个 mailbox mapping 在生命周期内复用独立的 guard handle，最多保留八个空闲 handle；并行或嵌套操作不能共用活动 handle。每次租借仍核对文件身份和精确长度；POSIX 还核对当前路径，防止缓存 inode 掩盖路径删除或替换。Windows 活动句柄禁止删除共享。锁 I/O 失败时关闭而不缓存。活动锁未归还时拒绝关闭 owner，不增加业务排队或模型实例容量。
- arena 的状态查询和周期回收先扫描完整 uint32 state 的四个字节列，再按原顺序解析非空 descriptor；空槽不构造 Python 快照。筛选不缓存状态、不修改布局，未知高位状态仍由原解析器拒绝，租约、deadline、reader/writer guard 和回收规则保持不变。
- Workflow Trigger 的普通取消检查复用通用 request 的 epoch/generation/token、deadline 和 cancel flag 探针；发现取消后才加锁读取具体原因。response publication 与资源回收仍执行完整 guard 校验。
- mailbox 与 EventRing 的 mmap 文件使用非追加模式打开；首次创建使用独占创建，已有文件使用定位读写。Windows 和 Ubuntu/WSL 采用相同固定偏移语义，文件长度不符仍拒绝启动，不自动修复或兼容错误布局。

- 不支持跨主机共享内存；跨主机使用协议 adapter 或 ObjectStore。
- 不把短期 BufferRef 写入数据库、异步结果或长期业务资源。
- 不以 Base64、ZeroMQ、文件或 ObjectStore 作为 LocalBuffer 满载 fallback。
- 不把图片放入 inference/workflow mailbox 的结构化 JSON page chain。
- 不把 GPU IPC、RDMA 或恶意本地进程隔离写入当前 capability。

相关文档：[高性能图片数据面](image-data-plane.md)、[本机结构化消息通道 ADR](../../decisions/ADR-0009-local-message-channel.md)、[本机共享内存 Workflow Trigger ADR](../../decisions/ADR-0007-local-shared-memory-workflow-trigger.md)、[LocalBuffer 固定 arena ADR](../../decisions/ADR-0008-local-buffer-fixed-arena-allocation.md)、[LocalBuffer 与 Trigger 数据面验收](../../development/shared-memory-data-plane-reliability-implementation.md)。
