# 本机共享内存 Trigger

## 当前实现

`local-shared-memory` 是同机 64-bit SDK 调用稳定 Workflow Runtime 的同步入口。图片 bytes 使用唯一 LocalBuffer 主 arena；请求、JSON/文本结果和图片引用使用独立的 Workflow Trigger LocalMessage Mailbox。两者不共享 allocator、owner、epoch 或容量。

Trigger 主体、结果 attachments、SDK、输入所有权交接、deadline/ACK、故障回收和通用 Mailbox 迁移均已实现。源码故障与本机压力门禁不替代真实目标发行环境 30 分钟混合运行；当前验收状态见[本机结构化消息通道验收](../../development/local-message-channel-implementation.md)。

## 配置与通道

无图片输入的事件与 PREPARE 共用既有执行容量。轮询线程校验路由和来源许可，执行槽位内完成参数映射、Runtime 准入和调用。无空位立即报错。前一拍已 ACK 且任务已结束时，按原请求身份回收后再允许新请求。未 ACK 的在途请求仍占用来源。

原图仍走 LocalBuffer 主 arena。对受信任 Worker 新生成的单张内存图，持有 writer guard 按 128 KiB 分块计算源 CRC，算完一块立即写入该块，避免源图校验完成后再从头遍历整图。写完后仍在同一保护期内独立回读整帧校验，经既有发布屏障一并提交和转交。仅在新旧凭据指向同一租约且 owner token 已轮换时移除旧清理项，接收方仍须持有 reader guard、核对内容后发送 ACK。外部输入和多图批次沿用原路径。

若安装的 imagecodecs 提供通过标准增量校验向量的 deflate_crc32，大块数据可使用该实现，否则使用 Python zlib。公开 IEEE CRC32、数据格式、时限和失败语义不变。只共享已有完整不可变原图供独立末端显示，不改变原图、缩略图编码参数。详见[原图对照](../../nodes/node-pack-mmap-cadence.md)与[双进程验收](../../nodes/node-pack-split-cadence.md)。

- TriggerSource 绑定稳定 `workflow_runtime_id`；切换 App Version 后重新核验 revision/generation 和输入输出契约。
- 只支持 `submit_mode=sync`、`ack-after-run-finished` 与 `sync-reply`，必须有非空回复 timeout。
- 全局 Mailbox 路径从 `local_memory.root_dir` 派生为 `local-message/workflow-trigger/mailbox.mmap`；默认根目录为 `data/buffers`。
- 每个 TriggerSource 单在途；全局 descriptor、executor permit、Runtime execution token 和 LocalBuffer capacity 分别限流。满载立即失败，不增加隐藏队列或自动重试。
- SDK 配置只固定受信 buffers root，不允许请求指定 mmap 路径、arena 几何或 reader guard 数量。容量和 layout fingerprint 从 header 发现并校验。
- 未调用的 TriggerSource 不静态预留图片 extent，也不创建 external frame channel。

通用 profile 固定为 128 descriptors、64 KiB request inline、64 KiB response inline、512 个 256 KiB overflow page，单响应业务正文上限 32 MiB。page-chain 由唯一 server owner 分配，图片使用的连续 extent 不进入该 page pool。准确常量以 `backend/contracts/ipc/local_message_profiles.py` 为准。

## 输入与调用顺序

高性能输入只支持 `image-ref.v1`、`value.v1` 和 `text.v1`。Base64、普通文件和多文件输入使用 HTTP Runtime；Trigger 不隐式改走 HTTP。

```text
图片请求：PREPARE → LocalBuffer allocation → SDK write → REQUEST
无图片事件：event-only REQUEST
          ↓
Trigger mapping / 已发布 App Contract 校验
          ↓
Runtime execution token + 当前 revision/generation/worker identity
          ↓
图片 commit/owner handoff → Workflow worker
          ↓
结果规范化 / 输出图片 owner handoff → RESPONSE → SDK read → ACK
```

PREPARE 固定 source/event、精确图片长度、deadline 和 allocation identity。SDK 取得 writer guard 后重验 descriptor，写完必须销毁 writable view、释放 writer guard，再发布 REQUEST；不能持 guard 等待 Broker commit。服务端取得真实 Runtime 执行权后，原子 commit 并转交图片 owner，成功前不把 provisional 引用发给 worker。

event-only 使用 `amvision.workflow-trigger-event-request.v1`，跳过 PREPARE 和输入图片分配，仍使用同一 App Contract、mapping、admission 和结果契约。它是请求类型，不改变结果模式。

正式主管每轮使用 `poll_next` 沿已有描述符游标领取一条消息，直接解码并处理对应阶段。无需先取完同拍的其他事件再派发第一路。定向轮询接口仍可单独使用。身份、超时、取消、准入失败、结果确认与回收规则保持不变。`mailbox_request_detect_ms` 包含该次领取耗时，跨版本比较应以计划至 ACK 和发起至触发的实际时间为准。

## 结果与所有权

`result_bindings` 显式选择公开输出。JSON binding 中嵌套短期 image-ref 会被拒绝；图片必须通过公开 image/image-list binding 输出，adapter 不扫描任意 JSON 猜测 attachments。

- raw 图片保留 shape、dtype、layout、pixel format；需要 JPEG/PNG 等编码时由图中 Image Encode 节点完成。
- 输出图片在 worker cleanup 前完成规范化和批量 handoff；全部 owner 与 ACK deadline 成功转移后才发布可读取 RESPONSE。
- 所有 RESPONSE，包括 JSON-only 和错误响应，都有独立 ACK deadline。
- 低层 .NET response lease 持有 reader guard 到 Dispose/DisposeAsync，先使 view 失效并释放 guard，再 ACK。
- 高层 Runner 物化 `TriggerResult.ImageAttachments` 后在返回前释放并 ACK；JSON-only 可以直接 ACK。
- 失败清理依据实际已经取得的 writer/runtime/response receipt，不能只凭 buffer id、路径或 offset 回收。

ZeroMQ 共用结果语义，但返回 manifest + binary attachments；其 transport-lifetime registry 等待 libzmq tracker，Broker 不等待 tracker。两种 adapter 不相互 fallback。

## Deadline、取消与恢复

PREPARE 建立单一服务端 absolute deadline；后续 admission 与执行只消费剩余预算。SDK 本地单调时钟不作为服务端时间基准。处理中的 timeout、显式取消和 client shutdown 保留不同原因，并作用于本次 Run 的取消信号。

descriptor 的 epoch、generation、owner、deadline 和 CRC 必须共同匹配。旧请求不能读、ACK 或回收新请求；owner 退出后操作系统释放文件锁，新 owner 使用新 epoch，已发布请求不自动重放。

LocalBuffer 回收先发布 REVOKING，持续取得全部 writer/reader guards 后才 FREE；仍有活动 view 的 extent 隔离为 QUARANTINED。Mailbox 回收独立恢复 descriptor 和 response pages。

## 代码与契约

- `backend/service/application/workflows/trigger_sources/local_shared_mailbox_supervisor.py`：路由、准入、执行和所有权交接。
- `backend/service/infrastructure/ipc/workflow_trigger_mailbox.py`：PREPARE/WRITING 业务扩展与通用 engine 适配。
- `backend/service/infrastructure/ipc/local_message/`：Mailbox、CRC、guards、page pool、owner 和恢复。
- `backend/contracts/ipc/` 与 `sdks/`：Python/跨语言 schema、生成物和 SDK。
- `tests/test_workflow_trigger_mailbox.py`、`tests/test_workflow_trigger_mailbox_supervisor.py`、`tests/test_local_buffer_external_leases.py`：协议、准入、故障和图片生命周期。

详细图片规则见 [LocalBufferBroker](../platform/local-buffer-broker.md)，公开调用见 [TriggerSource API](../../api/workflow-trigger-sources.md) 和 [Workflow SDK](../../api/workflow-sdks.md)。底层已有 Windows byte-range lock 和 Linux 64-bit OFD lock；Windows/WSL Ubuntu 既有进程与 IPC 验证范围见 [运行时修复结果](../../development/runtime-repair-results-20261015.md)。Windows Python/.NET 互操作不代表 Ubuntu .NET SDK 已验收，未实现的数据类型也不能仅凭复用二进制布局宣称支持。
