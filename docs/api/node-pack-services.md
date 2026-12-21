# 项目后台服务 API v2

仅配置节点包安装根目录时挂载。路径前缀为 `/api/v2/workflows/node-pack-services`。实例按项目隔离。查询要求 `workflows:read`，管理要求同时拥有 `node-packs:manage` 和 `workflows:write`。两者均校验项目存在和可见性。安装、启用、工作流运行和打开工作台都不会启动实例。

| 请求 | 参数和结果 |
| --- | --- |
| GET 根路径 | `project_id` 查询参数，返回项目实例列表。包含配置修订、控制版本、运行代次、状态、失败数、退避截止时间和退出时间，省略配置和授权 |
| POST 根路径 | 创建实例，返回 201 和初始状态 `stopped`。同一服务可创建多个实例 |
| POST `/{instance_id}/operations` | `start`、`stop` 或 `configure`。使用当前 `version` 和 `config_revision`，冲突时重新读取实例。启动返回受理状态，实际就绪以列表为准 |

工作台创建、配置和启动时使用 `GET /api/v2/workflows/node-packs/status` 的 `packages[pack_id].activation` 作为 `expected_generation`，在确认时冻结该值。服务端在使用锁内复核。目标包已切换时返回 409 与 `details.reason = stale_generation`，须刷新并重新确认。其他包的变更不影响本次操作。已有 v2 调用可省略此字段，省略时仅检查原有约束。停止操作只校验实例版本和配置修订。

工作台收到控制回执后先展示已受理的状态，再从服务列表核对实际进度。前台有活动实例时约每 3 秒查询一次，后台或无活动实例时约每 30 秒查询一次。临时读取失败时保留最后已知状态及停机入口，按 2 至 30 秒退避重查。操作仍须核对实例和配置修订。权限或项目失效时清除列表和旧确认，不在新项目重放命令。

创建示例

```json
{
  "operation_id": "acb9b263-9f92-46f8-937f-79599a13e07a",
  "project_id": "line-a",
  "pack_id": "example.listener",
  "service_id": "listener",
  "expected_generation": 3,
  "name": "一号监听",
  "config": {"port": 9001}
}
```

启动示例

```json
{
  "operation_id": "6d9289af-224a-47dc-b469-ff9059c8b5ee",
  "project_id": "line-a",
  "expected_version": 1,
  "expected_generation": 3,
  "config_revision": 1,
  "action": "start",
  "capabilities": ["training.anomaly.submit"]
}
```

每次操作使用新 UUID。重发相同请求返回原回执，改动内容后复用编号返回冲突。停止时使用新的版本、操作编号和 `"action": "stop"`，移除 `capabilities`。仅停止并确认释放后可用 `configure` 替换整个 `config`，递增配置修订。配置以明文保存在受控本地目录，仅存非敏感参数和受管引用，禁止写入账号令牌和明文密钥。

## 声明和资源

后端 manifest 的 `services` 数组中每项可声明以下内容。

```json
{
  "serviceId": "listener",
  "entrypoint": "custom_nodes.listener.runtime:create",
  "schemaVersion": 1,
  "configSchema": {
    "type": "object",
    "properties": {"port": {"type": "integer", "minimum": 1, "maximum": 65535}},
    "required": ["port"],
    "additionalProperties": false
  },
  "resources": ["tcp:0.0.0.0:{port}"],
  "capabilities": ["training.anomaly.submit"],
  "timeoutSeconds": 10
}
```

作者实现 `create(context, config)`，返回符合 [Service](../../amvar_node_sdk/services.py) 的对象。`start()` 负责实际绑定和打开设备，失败抛异常。`get_health()` 只在资源取得且已就绪时返回 True。`stop()` 负责停止接收、回收回调和关闭连接。长任务检查 `context.cancelled()`。宿主用同一 64-bit Python 启动受管进程，登记进程组后放行。没有新增硬件驱动或额外服务依赖。进程隔离用于生命周期管理，受信任的 Python 扩展仍具备所在系统账号的权限。

同一个安装根目录下，SDK 节点的 `metadata.resources` 和后台服务共用跨进程锁。监听键按 TCP 或 UDP 和端口保守互斥，包括通配地址、双栈及不同网卡地址。设备键使用 `device:物理标识`，提供方先完成别名归一。模板只支持平面字段。未声明的外部硬件或进程占用由包在实际打开时处理。

## 业务调用

仅服务上下文提供 `context.call(capability, request_id, payload)`。运行前核对声明和显式批准范围，并在运行中、恢复时及调用前复查账号与项目。启动支持本地会话和能唯一定位主体的静态账号。宿主保存主体编号和批准能力，子进程不接收浏览器令牌。普通工作流节点不能通过本接口变更生产状态。

| 能力 | 原业务权限 | 输入和结果 |
| --- | --- | --- |
| `training.anomaly.submit` | `models:read`、`tasks:write` | 异常训练创建参数，项目由宿主限定。使用数据版本或导出编号。返回任务和队列编号 |
| `training.anomaly.get` | `tasks:read` | `task_id`，返回可见任务的状态和进度 |
| `deployment.detection.status` | `models:read` | `deployment_instance_id`，返回检测同步部署状态和代次 |
| `deployment.detection.start`、`deployment.detection.stop` | `models:read`、`models:write` | 同上，沿用原生产控制路径 |
| `inference.detection.run` | `models:read` | 已运行检测同步部署编号、`input_file_id` 或 `image_base64`，可选 `score_threshold`、`model_type`。返回结构化结果及执行身份 |

每实例同时最多一个请求，单条 JSON 上限 4 MiB。业务编号长度 1 至 128，同一实例跨代次去重。每次新查询也使用新编号。同编号、相同参数和执行身份返回原结果。提交前先登记意图，未确认的请求拒绝自动重发，需按业务系统记录核对。停止服务不会取消已经提交的平台任务。当前未开放通用任意任务、直接工作流触发和任意文件路径读取。

## 恢复与升级

每个进程代次单独分配启动放行、停止意图和健康计数。主管和子进程各自只写自己的信号，不等待另一端持有的事件锁。子进程被强制终止时，主管仍可继续对账和回收。新代次启动会清空上个代次的 `released_at`，不能用旧时间证明当前资源已释放。

`starting` 等待就绪，`running` 表示最近收到健康回执。进程退出或健康超时后先确认整组回收，按 1 至 60 秒指数退避并加入抖动，`backoff` 的 `retry_at` 使用 Unix 秒。持续健康 30 秒后清零失败数。旧组或在途业务未确认时进入 `unconfirmed` 并保留阻断，核实后重新提交停止。权限收回、显式停止、停用和卸载均撤销运行意图。正常关机保留意图，重启检查配置版本、当前生效包及所有静态依赖摘要，身份变化需重新显式启动。

本地记录位于安装根的 `.amvision-node-packs/services/`，控制记录格式为 `amvar.node-pack-services.v1`。首次升级默认没有实例，不改数据库。控制记录及业务回执需一起备份。降级前显式停止并核对全部实例的退出回执，保留本地记录以便恢复和去重。
