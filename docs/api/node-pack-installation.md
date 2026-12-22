# 本机节点包安装与扩展目录

以下路径均相对 `/api/v2/workflows`。工作台使用 Bearer 身份，安装、变更、下载和查询安装库需要 `node-packs:manage`。工作流读取权限 `workflows:read` 可读当前有效界面及清单中登记的资产。操作回执只向原操作者开放。

## 本地单包 ZIP

一个原件对应一个发布者、一个包和一个发布编号。根文件 `distribution.json` 采用[交付物与身份](../nodes/node-pack-extension-contracts.md#1-交付物与身份)的格式。至少提供 `backend/manifest.json` 或 `ui/extension.json` 之一，缺省的部分连同目录一起省略。发布编号与 ZIP 原始字节的 SHA-256 绑定。同一发布者、包、部分、版本不接受不同内容。首次安装后保留包和节点归属，卸载后仍检查。

后端清单的 `files` 逐项声明 `file`、`size`、`sha256`，路径相对 `backend/`，不含描述符自身。示例可在激活 amvision 环境后用 `python -m amvar_node_sdk.examples.build <目标目录>` 生成。依赖节点包单独导入。Python 与本机依赖由宿主预置，安装、升级、回滚、卸载均不运行 pip、npm 或安装钩子。

界面清单使用 `amvision.node-pack-ui.v1`，`workbenchApi` 须包含当前工作台 API 1.1。使用计量资源读取接口的包应声明 `>=1.1,<2`。可只声明宿主能力，也可列出 `entry` 单个 JS/MJS 和 `style` 单个 CSS，媒体类型分别为 `text/javascript` 和 `text/css`，各至多 8 MiB。资源文件放在 `ui/` 直属目录。资产表使用示例中的 `key`、`file`、`mediaType`、`size`、`sha256`。首批界面贡献类型为 `parameterEditor`、`inspector`、`previewReview`、`previewDisplay`、`resultView`，仅可引用本包节点和参数。宿主能力名支持 `models.deployments.open`、`tasks.detail.open`、`workflows.editor.open`、`deployments.select`、`resources.select`、`resources.read`、`images.view`、`roi.edit`、`tasks.progress`、`preview.start`、`preview.control`、`preview.cancel`。工作台支持脚本视图与纯声明页面，详见[工作台扩展 SDK](../nodes/node-pack-workbench.md)。

- 内容摘要按部分内相对路径排序，对包含描述符的完整 `[{file,size,sha256}, ...]` 做键名排序、无多余空白、保留 Unicode 的 UTF-8 JSON 序列化，计算 SHA-256。路径用正斜线。摘要统一为小写十六进制。
- 界面配对同时校验 `backend.versionRange` 和 `match`。精确模式 `content` 需要 `contentSha256` 列表。普通模式 `contract` 需要 `contractSha256` 列表，按 [contract_digest](../../backend/nodes/node_pack_ui.py) 的 v1 字段集计算。涉及强制复核、预览控制、设备维护或后台服务时要求精确模式。
- 界面单独启用但没有有效后端时等待配对。已有后端且显式提交不匹配的界面时阻断。明确只更换后端后，旧界面不匹配时停止提供资源。主动停用的界面保持停用。后端切换不因未更换的界面已损坏而阻塞。只预存新候选不会尝试重新激活失配界面。

原件与单文件各限 256 MiB，展开总量 1 GiB，最多 20000 项，压缩比上限 200，路径至多 512 字符。检查重复键、路径、链接和文件摘要。管理员可直接启用本地自研包。受控注册使用当前 64 位宿主解释器和独立子进程，限时 60 秒。开发环境使用 conda，发行环境使用同目录解释器。子进程和脚本的静态检查无法保证任意第三方代码安全。当前接口仅面向本地受信代码。

## 预检和提交

`POST /node-packs/changes/preview` 使用 multipart 表单。字段 `change` 为 JSON 字符串。安装和升级另提供文件字段 `package`。以下请求直接启用后端。

```json
{"action":"install","node_pack_id":"example.gauge","parts":["backend"],"enabled":true}
```

| action | 参数与结果 |
| --- | --- |
| install | 首次默认停用，可显式指定 enabled。已有选中版本时，省略 enabled 或指定 false 只归档，不改当前选择。指定 true 同时切换并启用 |
| upgrade | 上传高于当前版本的原件，或用 `versions` 指定已归档的更高版本。默认继承启用状态 |
| rollback | 用 `versions` 对象逐侧指定已安装版本。默认继承启用状态 |
| enable、disable | 修改所选部分的启用状态 |
| uninstall | 解除所选部分的安装与回滚选择，保留归属、历史及审计 |

`parts` 支持 `["backend"]`、`["ui"]`、`["backend","ui"]`。未选一侧保持原选择。预检返回基准代次 `generation`、影响范围 `affected_pack_ids`、`impact`、阻断项 `blockers`、目标 `versions`、配对状态 `ui_bound`、`archive_sha256`、有效期 `expires_at` 和确认值 `expected_revision`。预检不导入包代码。确认有效期 15 分钟。

`POST /node-packs/changes` 提交相同表单及原件，追加 UUID 字段 `operation_id` 和预检值 `expected_revision`。变更在控制锁内复核基准代次、影响与占用。后端切换覆盖反向依赖，界面变更单独检查调试占用。过期、影响变化、身份冲突和使用中均拒绝切换。指针提交成功只说明本机选择已更新，生产仍须按现场流程启动。

| 查询 | 结果 |
| --- | --- |
| GET /node-packs/operations/{operation_id} | 已登记操作的持久回执，含操作、主体、原件摘要、前后快照和时间。状态为 preparing、succeeded 或 failed，完成后返回实际代次 |
| GET /node-packs/status | 全部安装、选择、启用代次 `packages[id].activation`、历史及配对状态。`unavailable` 和 `backend_errors` 给出不可用后端，`ui_errors` 提供界面诊断说明，`ui_error_codes` 区分后端不可用 `backend_unavailable`、配对不符 `backend_mismatch`、资源损坏 `integrity_error` 和维护提供方冲突 `maintenance_conflict`，`services` 给出可用项目服务声明，省略入口代码 |
| GET /node-packs/{node_pack_id}/releases | 按发布编号列出原件、两侧版本和仍安装的部分 |
| GET /node-packs/{node_pack_id}/releases/{release_id}/download | 返回原始 ZIP 和 Content-Length。发送响应头前校验整包摘要，发送时按 1 MiB 分块复核。文件中途损坏或替换导致响应中断，客户端应丢弃不完整下载。该发布物关联的部分全部卸载后停止下载 |
| GET /extension-revision | 只读当前指针与身份，返回 `generation` 和 `revision`。适合轮询与动作前核对 |
| GET /extension-catalog | 同代次的有效自定义节点和授权界面。按主体、权限与内容生成 ETag，复用已授权的 304 时保留上次目录 |
| GET /extension-assets/{node_pack_id}/{ui_digest}/{key} | 当前有效且匹配的清单资源。按键定位，返回 no-store、nosniff |
| POST /app-runtimes/{workflow_runtime_id}/devices/actions | 提交当前设备维护声明允许的已确认动作，要求 `workflows:read` 与 `workflows:write` |

预检短时探测相关使用锁。停用和卸载时，服务可能仍持有锁，使用情况先记入 `warnings`。提交时先停止服务，再取得排他锁。其余操作发现使用锁冲突直接报告阻断。只归档时不申请生产使用锁。回执 `registration` 记录已验证 `verified`、无需登记 `not_required` 或预存候选等待满足依赖 `deferred`。真正启用时始终核验候选。

### 依赖诊断

状态接口的 `packages[id].backend.upgrade_versions` 和 `packages[id].ui.upgrade_versions` 分别列出本机已安装且高于当前选择的版本，按后端版本规则降序排列。该列表仅用于选择升级候选，不表示依赖已满足。没有更高版本时工作台仍可选择 ZIP 升级。回滚沿用已安装版本列表。以上字段由状态接口计算，不写入安装快照。

v2 预检和 `GET /node-packs/status` 均返回 `dependency_issues` 数组。没有发现问题时返回空数组。预检按目标版本及其受影响的消费包检查，沿失败的依赖关系追溯到提供包。状态查询仅列出当前已启用后端的实际加载故障。两者都不执行候选包代码。

诊断结果参与 `expected_revision` 计算。提交时重新构造计划，即使安装库代次未变，宿主环境变化导致诊断不同也会使原确认值失效。收到 `revision_changed` 后须重新预检。确认值有效但变更受阻时，错误详情同时提供 `blockers` 和 `dependency_issues`。

每项的 `node_pack_id` 和 `version` 标识出现问题的包，`code` 标识原因。按问题类型附带 `dependency`（所需包、分发、模块、接口或宿主字段）、`provider`（提供接口的包）、`required` 和 `actual`。缺失时实际值可为空。示例如下。

```json
{"node_pack_id":"example.inspect","version":"1.0.0","code":"pack_version","dependency":"example.gauge","required":">=1,<2","actual":"2.0.0","blocking":true}
```

| 原因码 | 检查对象 |
| --- | --- |
| `pack_missing`、`pack_disabled`、`pack_version` | 提供包后端是否已安装、启用且符合声明范围 |
| `pack_unavailable`、`pack_cycle` | 上游自身加载失败或依赖成环 |
| `python_missing`、`python_version`、`python_module`、`python_provider`、`python_imports` | 当前系统所需的 Python 分发、版本、模块、来源及清单映射 |
| `host_version` | API、Python、SDK、操作系统和处理器架构 |
| `payload_missing`、`algorithm_missing`、`algorithm_version` | 提供包公开的数据类型和算法 |
| `backend_integrity`、`backend_catalog` | 安装文件及清单校验失败，或未能进一步分类的目录和 SDK 契约问题 |

只有预检项包含 `blocking`。实际启用或切换导致加载失败时为 `true`，对应的 `blockers` 保留 `backend_unavailable` 和包 ID。仅预存或停用状态下选版时，在快照副本模拟启用，发现的问题标为 `false`，不占用生产实例。即使候选版本不能启用，原来的生效版本仍可继续使用。提交仍以 `blockers`、实际占用和确认值为准。预存时 `versions` 表示操作后选择的版本，可能与上传版本不同。

清单缺少受管依赖的版本范围或公开接口时，原件解析直接拒绝，错误详情返回 `reason=incomplete_dependency` 和 `provider`。本地选版文件校验失败返回 `reason=selection_integrity` 及包、部分、版本。注册子进程的超时和失败仍为独立错误，不能据此断定具体缺少哪个依赖。

## 运行时界面目录

`GET /extension-catalog` 返回 `generation`、`revision`、`authorization`、`nodes` 和 `extensions`。`extensions[包 ID]` 包含 `activation`、`backend_digest`、`ui_digest` 以及按账号可见范围裁剪的 `extension`。`authorization` 是当前主体与权限范围的摘要，不可作为认证凭证。目录与实际文件不一致时排除有问题的项。读取过程中切版可能返回 409，重新读取后再使用。

- 当前包的启停或内容切换会改变 `activation`。回滚到相同摘要仍须重新取得挂载身份。归档候选和无关包的变化不应重挂可继续使用的视图。`revision` 同时反映整机快照与主体，适合低成本发现变更，不能替代业务授权。
- 资源路径的 `key` 只能为当前授权清单内的 `entry` 或 `style`。浏览器要对实际执行的同一份字节核对长度和内容摘要。纯声明页面不需要脚本。不能将节点包目录直接挂成匿名静态文件。
- 独立页面使用 `custom-nodes` 页面范围及 `pages[].scopes`。使用内建页面、面板和工作流能力还需对应的原有权限。脚本与工作台同页面执行，只能安装可信包。
- 设备维护请求为 `{ node_pack_id, activation, ui_digest, action }`。其中 `action` 为原设备操作对象，保留 Runtime 版本、Worker、操作编号和状态令牌。宿主检查 `maintenance.nodeType` 对应定义的 `metadata.device_provider` 与 `metadata.device_actions`，服务端从验证声明到处理动作持有界面使用锁。旧声明或已撤销版本返回 409 和 `extension_revoked`。未收到结果时查询设备状态，不重放操作。

## 持久化与恢复

预检和上传提交在 `staging/` 临时目录中操作。正常退出时立即清理，进程被强制终止时由后续启动在取得排他锁后回收本版本创建的候选目录。其他进程仍在上传、文件被占用时延至下次启动。旧目录、无关文件、归档原件和已发布版本不在这项清理范围内。提交中断仍以生效指针对账，禁止因客户端未收到响应就重复提交。

标准配置由 `dataset_storage.root_dir` 的父目录推导同级的 `node-packs`。默认安装根为 `data/node-packs`。现场可通过 `custom_nodes.installation_root` 指定整机共享的独立持久路径，避免放入程序更新范围。发行目录 `app/amvar_node_sdk` 提供宿主 SDK，`custom_nodes/` 仅保留参考源码，不是现场安装库。发行组装不会复制开发机的本地覆盖配置和安装记录。目标目录含安装库时，整包强制重建被拒绝，应先组装到新目录，保留同一批现场数据和安装库。

安装根下的 `.amvision-node-packs/` 保留 `originals/`、`versions/`、`generations/`、`operations/` 和唯一提交点 `active.json`。原件及版本按摘要定位，卸载不直接删除历史文件。当前未提供自动回收策略。升级前备份整个持久根。空库初始化为第 0 代，旧源码目录或旧版 ZIP 须重新发布，禁止自动导入。无需数据库迁移。 旧快照中缺省的包级 `activation` 按 0 读取，零值在快照序列化时省略以保留原指纹，状态接口始终显式返回该字段。

控制锁内记录 `operations/pending.json` 后写入快照，再原子替换指针。重启依据指针匹配旧、新快照，分别补记失败、成功。原操作编号重试已登记请求时读取回执，不重新执行。损坏或无法核对时拒绝继续切换，按同一批备份恢复。进程退出模拟不等同于真实设备断电测试。
