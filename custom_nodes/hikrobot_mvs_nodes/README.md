# 海康机器人 MVS 工业相机节点

受管版本 0.1.10 使用 `amvar_node_sdk >=1.2,<2` 和独立构建的 Vue 3 工作台扩展。运行环境需要同版的设备资源、启动预连接与交互预览能力。

`hikrobot.mvs.nodes` 提供 15 个节点。包默认禁用，启用前先核对安装、设备独占和现场复位流程。当前已用模拟设备运行工作流，并用官方绑定及合成帧校验了像素转换和内存归属。具体相机、首帧参数生效、色彩和节拍待实机验收。

## 运行条件

- Windows x64，GigE Vision 或 USB3 Vision 面阵相机。驱动、MVS 运行库和同版开发示例由工位安装，不随仓库分发。开发环境用 `conda activate amvision`，发行时使用 amvar 同目录 Python。两者都需要能读取 MVS 安装环境。
- Python 绑定取自 `%MVCAM_COMMON_RUNENV%\Samples\Python\MvImport`，DLL 取自 `%CommonProgramFiles(x86)%\MVS\Runtime\Win64_x64\MvCameraControl.dll`。安装或升级后重启相关进程。工作流不能传入 SDK 路径。加载目录不需要 MVS。宿主按包 ID、系统安装位置和五个官方绑定文件的 SHA-256 核对授权，当前验证的 x64 运行库为 4.9.0.3。升级后若摘要改变，须先核验新版官方文件并更新[宿主授权清单](../../backend/nodes/trusted_bindings.py)。
- 工作进程需要对 `%ProgramData%\amvar\hikrobot-mvs` 有读写权限。可用本机环境变量 `AMVAR_MVS_STATE_DIR` 配置专用绝对路径，所有使用同一台相机的进程须共用同一目录。
- 先执行环境诊断和枚举，再使用保留前导零的序列号。预览会执行目标节点所依赖的上游改参、灯控和拍摄操作，可能不执行下游关闭节点。停止关联工作流和实例后再禁用或升级。

## 独立安装、启停和移除

按[当前交付格式](../../docs/nodes/node-pack-workbench.md)构建含后端和界面的单包 ZIP，工作台按后端摘要配对。以下命令从仓库根目录执行，构建机需要前端依赖和 Node。工位离线运行使用包内编译产物，无需 Node 或在线资源。

```powershell
conda activate amvision
Push-Location frontend/web-ui
Get-Content -Raw ../../sdks/node/python/src/amvar_node_sdk/examples/vue_workbench/build.mjs | node --input-type=module - ../../.tmp/hik-port/ui ../../custom_nodes/hikrobot_mvs_nodes/frontend
Pop-Location
python -m custom_nodes.hikrobot_mvs_nodes.frontend.package_ui .tmp/hik-port/ui output/hikrobot.mvs.nodes-0.1.10.zip --publisher amvar
```

在工作台节点包管理中预检并安装，确认后端和界面版本匹配后启用。后端单包的发布编号为版本号，联合包使用版本号加 `-bundle`，已安装相同后端时可从联合包单独补装界面。启停、切换和卸载见[管理接口](../../docs/api/node-pack-installation.md)。工作台只从安装库加载匹配界面。包内不分发工位状态、MVS 运行库或 PLC 节点包。

停用前应停止相关触发、运行实例和调试预览，确认设备和频闪线路已安全释放。缺少匹配复核视图时禁止需要确认的调试操作。保留版本库、审计及工位保护记录。

## 工作台参数与调试

[导入与灯控说明](../../docs/examples/workflows/hikrobot-mvs.md)提供五份完整应用文件，分别为[双相机预连接](../../docs/examples/workflows/hikrobot_mvs_dual.workflow.json)、[单拍](../../docs/examples/workflows/hikrobot_mvs_single.workflow.json)、[同机三次曝光](../../docs/examples/workflows/hikrobot_mvs_three_exposures.workflow.json)、[三光源采集](../../docs/examples/workflows/hikrobot_mvs_three_lights.workflow.json)和[外部触发与同步频闪](../../docs/examples/workflows/hikrobot_mvs_external_strobe.workflow.json)。外部触发示例会启用输出，执行前核对接线及灯控联锁。导入后替换 `SET_CAMERA_SN`。三光源应用另需 `plc.nodes`，逐一配置写入和反馈节点。

在工作台的节点参数页按节点用途设置参数。「应用参数」只更新草稿，保存应用后持久化。

- 分别运行环境诊断和枚举节点。核对接口、型号后，填写完整序列号。读取参数和查询能力节点可用于检查当前值、读写权限、范围和步进。
- 「复核并预览」执行当前节点及所需上游。采集、改参和灯控可能实际生效，下游关闭或关灯节点可能跳过。预览前须核对现场状态。
- 在实时预览节点启用「交互预览」，可在线调整取图间隔、曝光、增益、白平衡、Gamma 和窗口，或调整已启用的频闪时序。设备允许时可切换全幅并框选。详见[连续预览和全幅框选](../../docs/examples/workflows/hikrobot-mvs.md#连续预览和全幅框选)。

[Vue 3 入口](frontend/index.ts)仅使用公开工作台契约。符合宿主契约的界面升级无需重建工作台。

## 拍摄和配置

节点 ID 前缀为 `custom.hikrobot.mvs-`。以下 JSON 仅为节点参数。所有端口和约束见 [Catalog](workflow/catalog.json)，节点职责见[工作流设计](../../docs/development/hikrobot-mvs-camera.md#32-节点目录与端口)。

**独立单拍**。放置一个 `capture-frame`，填写实际序列号。默认在节点内完成打开、配置、触发、接收、恢复和释放。

```json
{"device_mode":"standalone","serial_number":"00123","exposure_us":1200,"frame_timeout_ms":2000}
```

**同机换光**。从 `open-device` 的 `session` 依次串联 `set-roi`、`set-exposure-gain`、三个 `capture-frame` 和 `close-device`。三个采集节点均选 `device_mode=session`，不再填设备身份。会话只在本次工作流有效，每次使用返回的最新引用，禁止分叉。各拍 `image` 可分别连接推理、预览或保存。

| 节点 | 参数或连线 |
| --- | --- |
| 打开 | `serial_number` 精确匹配。可选 `transport=all/gige/usb3` 和 `expected_model`。`request` 接 `value.v1`，内层只允许字符串 `request_id`、`workpiece_id` |
| 查询 | `inspect-features` 或 `read-settings` 可按 `groups` 选择 `exposure`、`roi`、`format`、`trigger`、`white_balance`、`quality`、`io`，用 `fields` 列出 MVS 名称，例如 `["Width","ExposureTime"]` |
| ROI | `roi_mode=rect` 指定 `width`、`height`，省略的 `offset_x`、`offset_y` 取设备最小值。`full` 恢复最大窗口，`keep` 不改。越界或步进不符时拒绝 |
| 曝光和增益 | `exposure_us` 和 `gain_db` 可分别设置。`exposure_mode`、`gain_mode` 支持 `keep/manual/once/continuous`，自动模式可配置上下限，不允许并用手动值或相应动态输入。提供数值会关闭相应自动控制。`exposure_input` 可用 `value.v1` 覆盖曝光时间，无输入或固定值时保留原值 |
| 采集与触发 | `set-image-format` 设置 `pixel_format`、`reverse_x/y`。`set-trigger` 配置 `trigger_source=software/hardware`、`trigger_delay_us`、`frame_rate_enabled` 和 `frame_rate_fps`。硬件触发指定 `trigger_line`、`trigger_activation`，可选 `line_debouncer_us` |
| 频闪 | `set-strobe` 指定 `strobe_line` 和 `strobe_enabled`。只有显式开启才配置曝光同步输出，时长、延迟和预延迟单位为 μs。未指定频闪参数时保留原有设备状态 |
| 白平衡 | `set-white-balance` 的 `white_balance_mode` 支持保持、手动、单次或连续自动。手动至少填一个 `balance_red/green/blue`，按当前设备的通道比值写入 |
| 图像调节 | `set-image-quality` 的 `gamma_enabled`、`gamma_selector`、`gamma` 和 `black_level_enabled`、`black_level` 按设备能力设置。指定数值会按需启用对应功能，Gamma 数值使用 User 曲线 |
| A、B、C | 分别指定 `shot_key`。例如公共曝光 1200 μs，仅 B 设置 `overrides` 为 `{"exposure_us":2500}`，C 重新使用 1200 μs。单拍曝光、增益和 ROI 也可直接填写，同一字段不重复指定 |

上一步 `summary` 连接外部灯控流程，将确认结果送至本拍 `ready`。`ready_mode=matched` 要求 `{"value":{"matched":true}}`。`confirmed` 要求 `ready=true` 且 `request_id`、`shot_key` 一致。无灯控时使用 `none` 并断开 `ready`。`settle_ms` 用于确认后的额外等待。灯控与异常关灯由外部控制器负责。

## 外部触发与自动控制

`open-device → set-trigger → set-strobe → capture-frame → close-device` 通过 `session` 串联。采集节点默认 `trigger_source=inherit`，未设置会话触发源时采用软件触发。已选择硬件触发的会话若需改回软件触发，应先串联新的 `set-trigger`。配置节点只写参数，硬触发采集不发软件命令。独立拍摄也可在采集节点直接配置。传入本拍的参数在拍摄后恢复。

- 输入和输出从 `Line0` 到 `Line7` 中按实际设备能力选择，不得共线。输入须已是输入模式，支持上升沿和下降沿。频闪仅允许 `ExposureStartActive` 或 `ExposureActive`，延迟与预延迟不得同时非零。切换输出线前先关闭原输出。
- 先满足工作流放行条件，再由外部控制器在相机布防后每拍只送一个有效边沿。硬触发单拍优先使用可写的 SingleFrame。只能使用 Continuous 时尤其需要外部门控。包内未提供就绪输出、脉冲发生器或异常断电保护。现场必须独立保证触发门控、输出限时和联锁，停流改参期间暂停送入脉冲。
- `once` 表示设备自动调整一次，可能需要多帧。不会为收敛额外拍摄。`summary.settings` 为采集前回读，`post_frame_settings` 提供可读的帧后自动参数。模式、范围与通道依赖见[参数说明](../../docs/development/hikrobot-mvs-parameters.md)。

## 边界与恢复

**连接方式由设备所有者节点设置。** 原有工作流缺省按 `run` 执行，独立拍摄结束或会话归还即释放设备。要在生产中保留连接，在 `open-device` 或独立 `capture-frame` 的「连接方式」选择常连接，保存并发布应用，再用正式 Runtime 调用。会话下游不重复设置此参数。单拍的节点参数示例如下。

```json
{"device_mode":"standalone","serial_number":"00123","connection_scope":"runtime","exposure_us":1200}
```

- 常连接默认在首次使用时独占打开，健康连接可跨 Run 复用，最多登记 16 个序列号。每台相机同一时间只允许一个逻辑会话。相同序列号的节点须使用一致的连接方式和兼容的接口、型号。工作台调试和编辑器预览按短连接处理。需要调试生产设备时，先在实例诊断页释放该设备或停止实例，确认释放成功后再打开。
- `close-device` 仍应保留。它恢复参数并结束当前会话。未执行关闭节点时由 Run 收尾。常连接下，打开、采集和关闭摘要的 `connection` 对象使用 `amvar.hikrobot.connection.v1`，包含 `scope`、`connection_id` 和 `reused`。结束会话时附加 `session_closed` 和 `device_connected`，后者只表示此次归还时是否保留设备。原 `closed` 仍表示会话已关闭。连接标识不能代替 `session`。
- 不同工作流可分别绑定不同序列号，各自发布并启动 Runtime。掉线退避期间仍独占原设备。一个工作流也可用不同的打开节点连接多台相机，分别传递各自的会话。
- 每拍独立启停取流。空闲时默认每秒巡检，支持时还会接收 SDK 设备断开通知。明确断线后按 0.5、1、2、4、8 秒逐步退避并加入抖动，短期重试上限 15 秒，第 8 次连续失败起每 55～65 秒重试。稳定在线 30 秒后由成功巡检重置计数。退避或重连中的调用快速失败。恢复只重建经核验的连接，不补拍、不重放工件。见[常连接与异常恢复设计](../../docs/development/hikrobot-mvs-connection-lifecycle.md)。
- 工作台「运行实例详情 → 诊断 → 设备状态」按实例查看序列号、连接、借用、最近成功帧、故障和下次重连时间。对应[健康摘要](../../docs/api/workflow-app-runtimes.md#运行实例的设备状态)中的 `health_summary.worker_resources.devices`。短连接和尚未使用的按需常连接没有常驻设备记录。未看到设备状态时，不能推断设备空闲。

### 节点选择与设备交接

在「打开设备」或独立采集节点设置序列号、接口和连接方式。下游会话采集沿用上游设置，不能重选相机。连接时机只对常连接生效。

| 节点配置 | 正式运行 | 工作台预览和试拍 |
| --- | --- | --- |
| 短连接，缺省或 `connection_scope=run` | 节点实际执行时打开，在会话或本拍结束时关闭 | 使用独立短连接 |
| 常连接，`connection_scope=runtime` | 首次使用时打开，归还逻辑会话后保留设备 | 使用独立短连接 |
| 常连接并选择「启动时预连接」，`preconnect_on_start=true` | 实例启动时由节点包在后台打开并只读核验，不设置参数、不启流、不发令 | 不执行生产启动动作 |

启动时只准备明确选择预连接且已启用的节点。条件分支内的节点一旦选择预连接，也会在执行分支判断前准备。需要按分支使用时选择「首次使用时连接」。同一工作流可为每台相机分别选择连接方式，见[双相机模板](../../docs/examples/workflows/hikrobot_mvs_dual.workflow.json)。实例已启动时相机可能仍在连接，现场应先确认所需设备状态。连接中、退避中、待复位或已释放的相机不会排队等到恢复后再拍。

维护前暂停工件送入并等待当前运行结束。在「运行实例详情 → 诊断 → 设备状态」核对设备和状态，选择操作，填写原因并确认。每次操作仅针对当前实例和该序列号。操作超时或回执不明时先刷新核对，禁止据此重跑工件。

| 操作 | 可用状态 | 结果 |
| --- | --- | --- |
| 手动重连 | 空闲、退避、已释放 | 结束调试后再操作。重新枚举并核对身份和基线，不恢复上一拍 |
| 释放给调试 | 空闲 | 核对基线，关闭并销毁句柄后释放独占。当前常连接暂停，其他设备仍可运行 |
| 异常复位 | 待人工复位 | 现场排障并处理未决记录后重新核验。不会重启相机、删除未决文件、覆盖参数或触发拍摄 |

释放给调试会在主机锁内把 `.baseline` 更名为 `.handoff`，保留生产基线。正式实例重启后仍须明确交还设备，启动预连接、按需常连接和其他正式实例的短连接均不能抢回。调试结束需改回生产短连接时，先在原常连接实例手动重连并正常停止，再切换节点配置。调试或 MVS 客户端占用时，生产不能抢占句柄。调试结束后关闭全部试拍、预览及厂商客户端，再手动重连。重新接管时恢复 `.baseline` 并比对当前配置，变化会阻止取图。记录损坏、冲突或回退旧包前，应停机并由现场负责人核对工件、设备及全部记录。

### 采集与保护

- 使用 `FrameStart` 并关闭可用的触发缓存。软件触发启流清缓存后最多发一次命令。外部触发在启流前登记未决并清空历史缓存。两种方式均分段等待并归还缓冲。交互预览在 Continuous 模式保持取流，SingleFrame 逐拍启停。修改 ROI、相机格式或流中受限的参数时会短暂停流，保持设备打开。等帧默认 2000 ms，外部预览也受此限制，未收到边沿会超时并保留未决记录，普通节点最多 30 秒。交互预览总时长受工作流期限和 1800 秒上限约束，两次控制轮询之间有 30 秒无响应保护。正式运行拒绝启动预览节点。
- `pixel_format` 从相机可用的采集格式中选择。支持紧密排列的 Mono8、非紧凑打包的 Mono10/12/16、四种排列的 Bayer8/10/12 和 RGB/BGR/RGBA/BGRA 每通道 8 位，最多 33,554,432 像素。拒绝丢包、长度或格式不符。`output_format` 可设 `auto`、`gray8`、`bgr24` 或 `bgra32`，在当前工作流返回独立的 `image-ref.v1`。配置回读不能证明首帧的物理曝光。详见 [SDK 能力与格式表](../../docs/development/hikrobot-mvs-sdk.md)。
- 正常关闭或工作流回收时逆序恢复已写字段，不写 User Set。异常关闭后核实相机当前参数和独占状态。每个序列号对应一个以 UTF-8 序列号的 SHA-256 十六进制摘要命名的 `.lock` 和同名 `.pending` 文件。锁由操作系统自动释放，空锁文件可以保留。
- 首次常连接前应确认工位初始参数安全。包内只读保存当前可见的参数、权限和设备身份至同名 `.baseline`，重连必须比对一致。不会回写上个工件的设置，也不会将自动控制的动态中间值作为手动目标。正常在线停机后清除基线，离线停止或异常退出后保留。下一代常连接实例须核验通过，短连接遇遗留基线会拒绝打开。需要更换设备或调整初始参数时，先停机并检查全部保护记录，确认安全后由现场负责人归档原基线。
- 常连接在本会话首次可能改参前写入同名 `.settings`，记录连接、会话代次和首个相关特性。确认恢复后移除。残留或损坏记录均阻止短连接和常连接再次打开。须先停机并核对设备身份、输出、触发与参数基线，恢复后由现场负责人归档移走记录。回退到旧包前也须完成检查。
- 如果常连接软件单拍同时需要首次改参，支持硬链接的状态目录会在写参数前为同一条记录创建 `.settings` 和 `.pending` 两个文件名，写入本拍 `capture_id` 并完成一次文件刷盘。准备阶段中断也可能留下两种保护，不能仅凭文件存在断定已经曝光。禁止原地编辑任一文件。完整收帧和参数恢复各自解除相应保护。明确不支持硬链接的文件系统分别刷盘。目标冲突、写入或同步失败会阻止触发。该措施针对进程异常退出，不保证存储设备突然掉电时目录项仍然持久。
- 在确认硬链接长尾明显且两次同步写入更稳定的工位，可在启动 Worker 前设置 `AMVAR_MVS_SEPARATE_GUARDS=1`。仅本包读取该变量。上述场景先独占写入并同步参数记录，再独占写入并同步拍摄记录，两者均完成后才允许改参。文件身份或内容变化会中止操作并保留记录；同一会话再次拍摄使用新的拍摄编号。两次刷盘可能增加长尾，默认关闭。停止工作流并按现场流程核对未决记录后，取消变量并重启 Worker 即可恢复默认策略。
- 首次修改频闪输出前写入同名 `.strobe`，记录本次会话代次和首条配置线路。只有会话内参数恢复全部成功才移除。该记录覆盖设置节点与采集节点之间的间隔。进程异常或恢复失败后即使没有 `.pending` 也禁止再次打开。应隔离负载、检查所有涉及线路及其模式、电平、时序和使能状态，完成复位后由现场负责人归档移走记录。文件保护不能代替硬件断电保护。
- 未决记录会阻止后续打开。先停止相关实例，核对序列号、`capture_id`、工件和光源状态。确认本次曝光结束，按机型完成复位、清空残留帧、核对安全配置和设备空闲状态。由现场负责人归档移走对应的 `.pending` 后再重新打开。不得按超时自动清除或直接重跑整组。跨主机交接须另行确认。

## 开发验证

```powershell
conda activate amvision
python -m custom_nodes.hikrobot_mvs_nodes.workflow.catalog_builder
python -m pytest -q tests/test_hikrobot_mvs_nodes.py tests/test_hikrobot_mvs_controls.py tests/test_hikrobot_mvs_runtime.py tests/test_hikrobot_mvs_runtime_snapshot.py tests/test_hikrobot_mvs_maintenance.py tests/test_hikrobot_mvs_recovery.py tests/test_hikrobot_mvs_callbacks.py tests/test_hikrobot_mvs_baseline.py tests/test_hikrobot_mvs_runtime_process.py tests/test_node_pack_taxonomy.py
Set-Location frontend/web-ui
$env:AMVAR_REFERENCE_TESTS='1'
npm run test -- test_hikrobot_mvs
npm run typecheck
```

模拟绑定只存在于测试中。缺少 SDK、没有设备、设备占用或调用失败时不会生成替代图像。
