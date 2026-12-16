# 独立 inference daemon

## 进程边界

正式发布配置使用 `inference_daemon.runtime_owner=daemon`。此时 backend-service 只保留 REST、WebSocket 和持久化控制客户端，不创建模型 deployment 子进程。`backend.inference_daemon.main` 是独立入口，持有以下资源：

- detection、classification、segmentation、pose、OBB 的 sync / async deployment supervisor
- async inference gateway dispatcher
- deployment 期望状态恢复协调器
- 本地持久化控制队列 dispatcher
- 跨平台 mmap inference mailbox

`runtime_owner=embedded` 只供不启动独立进程的隔离单元测试。完整开发环境和正式发布均使用 `runtime_owner=daemon`。

## 启动与探测

发行目录根启动器在数据库迁移成功后先启动 backend-service，并用 `--probe-local-buffer` 确认唯一主 LocalBufferBroker owner/layout 可用；随后启动 inference daemon，等待持久化 Deployment 恢复和全部实例预热完成，再等待 backend-service 完整 health 并启动 worker。不能在 daemon 前等待 backend health，因为 Workflow Runtime startup 可能包含依赖 daemon 的模型节点。开发环境的唯一命令入口见 [development-environment.md](development-environment.md)，本文不重复维护启动命令。

`--probe` 通过实际 mmap ping 检查 mailbox、LocalBuffer owner/layout、首轮恢复以及恢复失败数。只有这些条件全部通过才返回成功。`GET /api/v1/system/diagnostics` 的 `services.inference_daemon` 使用 1 秒短探测返回 `ok` 或 `unavailable`，不会仅根据客户端对象存在就误报健康。

### 现场迁移与时钟检查

正常退出时，daemon 在协调线程和模型进程停止后释放本控制器持有的部署租约，保留部署的启动配置。异常退出时仍按原租约到期时间接管。日志中的 `inference-daemon ready` 表示服务已开始接收请求，部署恢复情况以 `--probe` 为准。

迁移运行过的发行目录前，应先停止源端整套服务，并核对两台电脑的日期、时间和时区。旧数据库可能带有源端尚未到期的控制器租约。如果目标机时钟落后，启动器可能一直等待部署恢复。遇到租约时间异常提示时，退出启动器、校准系统时钟后重启。无需删除数据库、锁文件或共享内存文件。排查时使用现场本次启动生成的日志，核对日志时间和项目根目录，避免误读随包复制的旧日志。

内部 inference mmap v1 的 ping 响应显式区分 `ready` 与 `control_ready`：前者保持完整依赖和 Deployment 恢复就绪语义；后者只表示控制 dispatcher 在线且没有停止。start/stop/warmup/reset 的短探测检查 `control_ready`，不能因为待修复 Deployment 尚未就绪而拒绝其控制操作。启动门、全实例预热、归属清空和 generation 检查仍由各自 supervisor 执行；没有自动重试或旧响应字段降级。探测失败的错误详情保留原 readiness 状态。

## 恢复语义

每个 DeploymentInstance 的 `sync`、`async` 通道分别持久化：

- `desired_state`：API 请求的目标状态
- `observed_state`：controller 最近确认的状态
- `generation`：启停命令 fencing token
- controller lease、PID、heartbeat、重启与连续失败计数
- 下一次重试时间和最近错误

daemon 启动后先验证主 LocalBuffer 依赖，再扫描 `desired_state=running` 的记录并恢复进程。依赖尚未出现时不创建子进程、不增加 restart/failure 计数。`start` 和崩溃恢复使用同一条全实例预热路径；父进程只在 `healthy_instance_count == warmed_instance_count == instance_count` 后开放推理。加载或预热期间的同步调用立即返回未就绪错误，不进入等待队列。进程崩溃和启动失败使用指数退避；generation 防止较早的 start 结果覆盖较新的 stop 请求；数据库 lease 防止同一 deployment 被两个 daemon 同时恢复。新 daemon 接管旧 owner 时，最坏需要等待 `controller_lease_seconds` 到期，正式默认值为 15 秒。

`last_started_at` 和 `last_stopped_at` 只记录真实状态转换；同一 PID 的 heartbeat 不得刷新启动时间，重复的 stopped 观测也不得刷新停止时间。`restart_count` 是跨 daemon 生命周期的累计恢复次数，只在缺失进程恢复或 supervisor 报告新的自动重启增量时增加，不把每轮状态协调、daemon 内计数归零或普通状态查询计为重启。

backend-service 不可达不会改变 daemon 中已运行模型进程的期望状态。daemon 不可达时，deployment status/health 返回结构化降级状态，仍允许把持久化期望状态改成 `stopped`，避免恢复后意外拉起。

## 控制面和推理热路径

`start`、`stop`、`warmup`、`reset` 和恢复意图使用本地持久化控制队列。`ping`、`status`、`health` 是无副作用读操作，与 `infer` 一样使用 mmap v1，不创建临时响应队列。

`infer` 不使用持久化文件队列。backend-service 和 inference daemon 通过独立的 LocalMessage Mailbox Channel 交换 JSON 控制信息和结构化推理结果；图片主体不进入 Channel：

- `BufferRef` / `FrameRef` 只传 path、offset、size、shape、dtype、layout、pixel format、broker epoch 和 generation。
- deployment worker 只读映射 LocalBufferBroker 已配置 pool 的对应区间。raw BGR24 直接返回 `memoryview`，由统一 raw-aware loader 构造 NumPy view。
- 普通 HTTP 上传或 storage image-ref 在 API 边界仍可使用 ObjectStore。同步调用由 backend-service 写入主 LocalBuffer，进入模型子进程时只传 BufferRef/FrameRef；持久异步任务始终保留可恢复的 ObjectStore key，由 deployment worker 直接读取，不创建第二个或私有 LocalBuffer arena。
- 要求结果图片时，backend-service 先分配 writing lease，daemon 把图片直接写入该 LocalBuffer 槽位，mmap 响应只返回实际长度和媒体类型，backend-service 再提交和读取结果。
- mmap 已完成时，本次临时输入和结果 lease 立即释放；timeout、daemon 重启等传输状态不确定时不立即复用槽位，而是保留到有界 TTL 后由 Broker 回收。daemon 拒绝写入剩余有效期不足的结果 lease。
- 热路径禁止 inline image bytes、base64、PNG 临时编码和 `runtime/inputs/inference-control/` 临时图片。

Inference Mailbox 复用项目级 LocalMessage common/Mailbox engine，不使用 TCP/HTTP、Windows named pipe 或 Unix domain socket 作为核心推理通道。二进制 layout 不绑定平台，但 owner/descriptor byte-range lock 必然依赖操作系统实现；当前正式强杀恢复和互操作认证以 Windows x64 为准。Ubuntu/Linux 与 macOS 必须完成各自的线程、跨进程、路径替换和强杀门禁后再标记为正式支持。请求和响应带 daemon owner epoch、64 位 `generation`、64 位 `owner_token`、monotonic deadline 和 CRC32；超时或调用进程崩溃后的 descriptor 由 daemon 回收。

描述符使用两阶段发布：先写完 body 和 header，最后单独发布 `REQUEST` 或 `RESPONSE`。超过 inline 容量的结构化结果进入固定 overflow page chain；连续页不足时允许非连续链。请求发布、`REQUEST -> PROCESSING`、取消、`PROCESSING -> RESPONSE` 和 ACK 使用同一 descriptor guard；daemon 根据 allocator 记录在 ACK、取消、超时或重启时统一回收。完整布局、压缩、CRC、所有权和异常恢复见 [Inference mailbox v1](../architecture/platform/inference-mailbox-v1.md)。

### Inference Mailbox 配置

`config/backend-service.json` 中的配置如下：

```json
{
  "inference_daemon": {
    "mmap_mailbox": {
      "enabled": true
    },
    "max_concurrent_inference_requests": 16
  }
}
```

- `mmap_mailbox.enabled` 只控制 Inference Mailbox Channel 是否启用。
- `max_concurrent_inference_requests` 是业务 handler admission，默认 16。控制队列另用 `control_max_concurrent_requests`，两者互不混用。
- descriptor、inline、page、压缩阈值和 poll 几何由 `inference-mailbox.v1` profile 固定，不向普通配置暴露。当前 profile 为 128 descriptors、64 KiB request inline、256 KiB response inline、512 × 256 KiB pages、单响应最多 128 pages、32 MiB response 上限和 1 ms poll。
- 配置中出现已删除的 transport 几何字段会被拒绝，不保留旧配置双读。

detection、classification、segmentation、pose、OBB 的结构化结果全部走同一 mailbox。常见小结果使用 descriptor 内联响应区；较大的 segmentation polygon/RLE 等结果使用固定页池。预览图、绘制结果或调试图片必须使用 LocalBuffer 或显式持久化保存位置，不得放入页池。

### 与 LocalBufferBroker 图片 arena 的关系

mailbox 只保存控制信息和结构化结果，LocalBufferBroker 固定总容量 arena 保存输入和输出图片。以 raw BGR24 为例：

- 2048×1080：约 6.33 MiB。
- 2560×1440：约 10.55 MiB。
- 3840×2160：约 23.73 MiB。
- 5000×4000：约 57.22 MiB。

backend 主 arena 默认总容量 2 GiB、最小 block 1 MiB、单次连续分配上限 1 GiB。Broker 根据精确 `content_length` 动态选择最小可容纳的 1/2/4/.../1024 MiB buddy order，因此不同尺寸图片不会预占固定分辨率槽位。是否能写入由当前总空闲容量、最大连续块和单次分配上限共同决定，与 mailbox 的 512 KiB 无关；满载或碎片不足立即返回分类错误，不排队或切换传输协议。

同步 Workflow、Trigger、OpenCV 和 deployment worker 共同引用 backend 主 arena 中的同一个 BufferRef，不建立“推理专用图片池”，也不在推理前复制图片。持久异步任务使用不同的生命周期边界：短期 BufferRef 不写入可跨重启队列，队列只保存 ObjectStore key；deployment worker 领取任务后直接通过自身已装配的 `LocalDatasetStorage` 读取输入文件，不再复制到第二个 LocalBuffer arena。

异步结果图由 deployment worker 直接原子写入本次请求专属的临时 ObjectStore key，gateway 响应队列只返回该 key。调用端读取后删除请求目录，超时残留由 retention cleanup 回收。响应队列和 deployment 进程 Queue 都不携带图片 bytes 或 Base64。以后只有实测证明异步 ObjectStore 成为瓶颈时，才评估让 daemon 连接唯一主 Broker；不能创建第二个固定容量 arena。

每个变更控制请求使用独立响应队列。daemon 定期按 `queue.response_queue_retention_seconds` 清理客户端超时后遗留的 `inference-control-response-*` 目录。控制请求必须携带明确 `expires_at`；缺少 deadline 的消息直接丢弃。请求队列使用 lease 恢复，瞬时文件系统错误只记录日志并继续消费，不会终止 dispatcher。只读状态不会创建这些目录。

## 运维边界

同一 `local_memory.root_dir` 中的 inference Channel 只允许一个 daemon owner。标准 CLI 再次启动时，先核对冲突锁实际持有者的模块入口、工作目录、解释器、PID 和创建时间；仅更新的同类进程可以接替旧实例。旧进程及其子进程全部退出、锁释放后，新实例才启动部署 supervisor、恢复协调器和控制线程。普通 Mailbox 库调用仍保持锁冲突即失败，不自动结束其他进程。

启动提示 `MmapOwnerLockBusyError` 或“推理 Channel 已被占用”时，通常已有 daemon 正在运行。Windows `msvcrt.locking` 在锁争用时可能返回 `PermissionError: [Errno 13]`，不能据此认定需要管理员权限。错误信息包含锁路径和 header 记录的 owner PID；PID 仅用于排查，OS 锁才是唯一所有权依据。

```powershell
conda activate amvision
python -m backend.inference_daemon.main --probe
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'backend\.inference_daemon\.main' } | Select-Object ProcessId, ParentProcessId, CommandLine
```

源码开发中重新执行 daemon 命令即接替旧服务。支持停止请求的新版本先正常退出；旧版本或未响应进程在重新核对身份后有界结束，进程退出由 OS 释放锁，不删除 mmap 来绕过所有权。无法核实身份、不同目录/解释器或旧进程反向抢占新实例时明确拒绝。

源码 Worker Supervisor 使用同样的接替规则，先结束旧 Supervisor 及其 Worker，再激活新 Topology。受 Supervisor 管理的单个 Worker 仍遵循 Profile/epoch 锁，不能独立抢占。正式发行重新运行 full 启动脚本时，向旧 root 发送绑定进程身份的完整停止请求，等待整套服务退出后再启动新一代；不能从外部单独接替 full 管理的 daemon，避免破坏整套服务生命周期。等待旧 full 退出超过 90 秒则报错，不让两套服务并行。

磁盘上保留的锁文件本身不会阻止重启。实际 I/O、无效句柄等非争用错误保留原异常，不伪装成重复启动。

2026-09-08 接替验证：真实双 daemon CLI 使用隔离数据库和 buffers，后启动者取得 owner，前一进程正常退出；不支持停止请求的旧 owner 分支也通过真实子进程测试。CPU profile 从源码重新组装后，连续启动两次 full，旧 root、backend、daemon 和 Worker 全部退出，新一代 health 返回 200。接替及相关运行时/发行回归共 103 项通过。源码 Worker Supervisor 的 Topology 行为通过专项回归，受管 Profile 的唯一锁保持不变。

- SQLite 正式同机多进程模式启用 foreign keys、busy timeout 和 WAL；迁移到 MySQL/PostgreSQL 时继续通过 Repository 和 Unit of Work，不在应用层增加方言 SQL。
- 根启动器仍是整套发行进程的前台生命周期管理器。需要进程自动拉起时，应由 Windows Service、systemd 或现场进程管理器监督根启动器；daemon 自身负责恢复其内部 deployment，而不是替代操作系统服务管理器。
- 独立升级前先保持数据库 schema 向前兼容，再替换 daemon 代码并重启。daemon 会按持久化期望状态恢复 deployment。
