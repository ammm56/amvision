# 海康 MVS 参数节点与拍摄 ROI 设计

> [独立节点包](../../custom_nodes/hikrobot_mvs_nodes/README.md)已经实现首批配置和采集节点，采用模拟绑定验证。准确配置见[静态目录](../../custom_nodes/hikrobot_mvs_nodes/workflow/catalog.json)。本文同时记录后续扩展和实机验收要求。示例是节点参数片段，现场范围由相机、固件及当前设置决定。

## 1. 从工作台配置相机

**每个节点负责一项操作。** 设置节点执行时写相机并返回核验结果。采集节点可以继承当前会话的设置，也可以只为本拍覆盖曝光、增益或拍摄窗口。读取、配置、拍摄、保存图像各自独立，改曝光不会隐式拍照。

| 工程操作 | 用法 | 预期结果 |
| --- | --- | --- |
| 单节点快速试拍 | 在 `capture-frame` 选独立模式，填序列号、软件触发、曝光和可选 ROI | 一张新图和一份摘要，退出时恢复初始配置 |
| 只调参数 | 打开 → 查询能力 → 设置曝光和增益 → 设置 ROI → 读取参数 → 关闭 | 能查看改动结果，零次软件触发，关闭时恢复原值 |
| 同一曝光拍两张 | 打开 → 设置曝光 → 采集 A → 采集 B → 关闭 | 两个采集节点继承同一设置，两张独立图片 |
| 同机多种光照 | 打开 → 设置共用 ROI → 每步确认光源并使用各自的采集参数 → 关闭 | 每一拍都能关联光源、配置、帧号和工件 |
| 动态局部拍摄 | 先拍全幅定位 → 将定位结果转换为允许的传感器窗口 → 设置 ROI → 再拍局部 | 第二拍由相机输出新窗口。动态绑定须通过类型、坐标和边界校验后开放 |

工作台从节点详情的「海康相机 · 参数与调试」或参数入口打开[包内 Vue 3 面板](../../custom_nodes/hikrobot_mvs_nodes/frontend/CameraPanel.vue)。面板按节点显示设备、曝光增益、ROI、格式、触发或查询选项。断开设备时仍可编辑。单拍旧参数 `overrides` 在无重复字段时可打开并保存为等效的平铺字段。切换模式时同步移除不适用的参数。连接 `exposure_input` 时面板提示来自连线。

「设备调试」通过[独立临时预览](../../custom_nodes/hikrobot_mvs_nodes/frontend/debug.ts)执行环境诊断、枚举、读参、静态参数试写、独立试拍、连续预览或全幅框选。枚举支持选机，回读显示访问权限、数值、范围、步进和枚举选项。试写与试拍需确认。会话拍摄、外部放行和连线曝光应在原图预览中验证。操作步骤见[模板与调试说明](../examples/workflows/hikrobot-mvs.md)。回读不会自动写入设备或保存到工作流。

[连续预览调节](../../custom_nodes/hikrobot_mvs_nodes/frontend/LiveControls.vue)单独维护临时参数，150 ms 内合并输入。快照相对于启动设置，不能改变设备、触发源或放行条件。软件触发时曝光、增益已处于手动且流中可写时直接写入并回读。窗口、原生格式、自动转手动及流中受限的调整先停流，恢复基线、按新配置重新布防并清队列。范围、权限或步进不符时若能恢复上一组则继续显示，并返回拒写原因。SDK 错误或恢复失败停止预览。输出布局转换不要求停流。帧上的版本确认对应参数回读，物理生效时机需实拍验证。

在线调节允许改变曝光和增益模式及范围、白平衡、Gamma、黑电平，以及启动前已确认开启的频闪时长、延迟和预延迟。单个控制快照最多 16 个字段。改变输出线、开关、触发边沿或输出极性必须停止后重新确认。外部触发在帧间处理调节，改变设备参数须停流并清除排队帧，期间的边沿可能丢失。下一帧到达后才有回读反馈。

### 1.1 回读联动和框选

[控件约束](../../custom_nodes/hikrobot_mvs_nodes/frontend/limits.ts)按设备特性设置最小值、最大值、步进和可用的枚举选项。选择器相关范围只对当前线路或颜色通道有效。自动控制可关闭时允许申请切回手动。只读、只写、暂不可用或未支持的特性都会提示原因。未读参时仍可离线编辑。相机身份、项目或应用变化会清除回读。模式变化可能改变权限，重新读参后再核对。工作台保留回读时的状态，SDK 在写入前仍按当时设备状态检查。

[全幅框选](../../custom_nodes/hikrobot_mvs_nodes/frontend/RoiPicker.vue)使用本次全幅预览图像的实际尺寸。选择坐标先换算到原图，按 `ReverseX` 和 `ReverseY` 转换方向，再对齐最小值和整数步进。当前宽高会限制偏移上限，当前偏移也会限制宽高。控件根据拟写入的尺寸估算可移动范围，写入时先归位偏移，再写宽高并重新读取偏移上限。设备存在不同镜像、采样或窗口坐标语义时须用实物标记验证。

**配置保存有三层。** 节点参数保存在工作流草稿和发布版本中。执行时写入相机的设置默认只在本次会话内有效。相机掉电保留的 User Set 或启动默认值属于单独的维护操作。普通保存模板、发布和运行不写相机非易失配置。

## 2. 参数接口与能力探测

本机 SDK 4.9.0.3 的 `Samples/Python/MvImport/MvCameraControl_class.py` 和实际 x64 DLL 已核对以下 11 个入口。检查仅确认导出和类型结构，未对设备读写。

| 用途 | 本机核对入口 | 设计规则 |
| --- | --- | --- |
| 功能查询 | `MV_XML_GetNodeAccessMode`、`MV_XML_GetNodeInterfaceType` | 区分不存在、当前不可用、只读、只写和可读写。只有可回读并可恢复的受支持字段进入常规配置 |
| 整数 | `MV_CC_GetIntValueEx`、`MV_CC_SetIntValueEx` | `MVCC_INTVALUE_EX` 有 `nCurValue/nMin/nMax/nInc`。ROI 等使用当前上下限与步进 |
| 浮点 | `MV_CC_GetFloatValue`、`MV_CC_SetFloatValue` | `MVCC_FLOATVALUE` 提供当前值和上下限，没有整数式 `nInc`。禁止套用整数取模，按机型精度校验回读 |
| 布尔 | `MV_CC_GetBoolValue`、`MV_CC_SetBoolValue` | 只允许布尔值，区分关闭和未设置 |
| 枚举 | `MV_CC_GetEnumValueEx`、`MV_CC_GetEnumEntrySymbolic` | 查询当前值和可选项，配合采集链已核对的 `MV_CC_SetEnumValueByString` 按符号写入，禁止跨机型复用枚举数字 |
| 字符串 | `MV_CC_GetStringValue` | 读取受支持的设备信息，不接受外部字符串指定任意 SDK 命令 |

在包内维护版本化的可用字段清单。每项说明逻辑字段、MVS 名称、数据类型、单位、可用模式、前置条件、依赖项、停流要求、读回容差、恢复方式与验证过的型号。按设备现状逐项探测，改变像素格式、选择器、触发模式或采样方式后重新查询受影响的范围和权限。一个型号的可选项不能硬编码为整个系列的能力。

本机示例 `AreaScanCamera/BasicDemo` 展示曝光、增益与帧率操作，`AreaScanCamera/ParametrizeCamera_AreaScanIOSettings` 展示触发和数字 IO，`General/ParametrizeCamera_LoadAndSave` 展示特性文件。应用字段按功能类型调用相应 API，使用设备能力约束可选项。[海康机器人 SDK 参数设置与获取](https://www.hikrobotics.com/cn2/source/vision/video/2021/6/25/20210625082558512.pdf)

## 3. 常用节点与参数清单

节点 ID 均省略 `custom.hikrobot.mvs-` 前缀。“首批”表示已实现的功能范围，实机效果待确认，“扩展”表示需按机型继续验证的节点，所有写入能力都由独立包提供。

| 节点 | 工作流配置 | 对应 MVS 功能举例 | 开放条件 |
| --- | --- | --- | --- |
| `inspect-features` / `read-settings` | `groups`、`fields` | 当前设备身份、访问状态、范围、当前值、`PayloadSize` | 首批。查询失败与不支持分开显示 |
| `set-exposure-gain` | `exposure_mode`、`exposure_us`、`gain_mode`、`gain_db` 和自动上下限 | `ExposureAuto`、`ExposureTime`、`GainAuto`、`Gain`、`AutoExposureTimeLowerLimit/UpperLimit`、`AutoGainLowerLimit/UpperLimit` | 手动或自动独立配置，曝光动态输入与自动曝光互斥 |
| `set-roi` | `roi_mode`、`offset_x`、`offset_y`、`width`、`height` | `RegionSelector`、`OffsetX/Y`、`Width/Height`、`WidthMax/HeightMax` | 首批单矩形与全幅。多窗口另行设计 |
| `set-image-format` | `pixel_format`、`reverse_x`、`reverse_y` | `PixelFormat`、`ReverseX/Y` | 首批按设备枚举和节点包支持范围开放。翻转需验证坐标 |
| `capture-frame` / `preview-stream` | `pixel_format`、`output_format` | `PixelFormat`、帧转换 | 可单拍覆盖采集格式，输出为 `auto`、`gray8`、`bgr24` 或 `bgra32`。见 [SDK 能力核对](hikrobot-mvs-sdk.md) |
| `set-trigger` | `trigger_source`、`trigger_line`、`trigger_activation`、`line_debouncer_us`、`trigger_delay_us` | `TriggerMode`、`TriggerSource`、`TriggerActivation`、`LineDebouncerTime`、`TriggerDelay` | FrameStart 软件触发或外部边沿，关闭可用的触发缓存 |
| `set-trigger` 的采集参数 | `frame_rate_enabled`、`frame_rate_fps` | `AcquisitionMode`、`AcquisitionFrameRateEnable`、`AcquisitionFrameRate` | 首批按设备开放。帧率上限不能代替软件触发，也不能保证达到工位节拍 |
| `set-white-balance` | `white_balance_mode`、`balance_red`、`balance_green`、`balance_blue` | `BalanceWhiteAuto`、`BalanceRatioSelector`、`BalanceRatio` | 逐通道保存、设置和回读，手动比值与自动模式互斥 |
| `set-image-quality` | `gamma_enabled`、`gamma_selector`、`gamma`、`black_level_enabled`、`black_level` | `GammaEnable`、`GammaSelector`、`Gamma`、`BlackLevelEnable`、`BlackLevel` | 数值按设备类型和步进写入，sRGB 不接受自定义 Gamma。亮度和锐度未开放 |
| `set-sampling` | 合并、抽样、方向与倍率 | `BinningHorizontal/Vertical`、`DecimationHorizontal/Vertical` | 扩展。变更后重算 ROI、分辨率、坐标和标定有效性 |
| `set-strobe` | `strobe_line`、`strobe_enabled`、`strobe_invert`、`strobe_duration_us`、`strobe_delay_us`、`strobe_pre_delay_us` | `LineSelector`、`LineMode`、`LineSource`、`LineInverter`、`StrobeEnable`、`StrobeLineDuration/Delay/PreDelay` | 输出只允许曝光同步，频闪延迟和预延迟不能同时非零 |
| `apply-settings` | 版本化配方、明确允许的字段 | 复用上述分组操作 | 扩展。聚合常用设置，可用于复用和批量校验，不能直接执行任意厂商特性文件 |

表中用斜线省略同组功能的公共前缀，SDK 调用使用设备实际完整名称。连续自由取流、序列器、HDR 和相机 User Set 存取需要各自的行为定义及实机验证。千兆网包长、重传、心跳、主机缓存数量等归入传输诊断与工位部署，默认不由每拍节点改写机器级设置。

### 自动控制与选择器

- 三个模式参数分别取 `keep`、`manual`、`once` 或 `continuous`。保持模式省略对应手动值。为兼容既有工作流，显式填写手动数值会关闭对应自动控制。自动上下限字段为 `auto_exposure_min_us`、`auto_exposure_max_us`、`auto_gain_min_db`、`auto_gain_max_db`。只提供一端时，须与另一端当前值相容。
- 开启自动控制前保存可能被设备改变的手动值。RGB 比值和输出线参数按选择器分别记录，恢复时核对通道。访问权限、参数类型或范围不允许可靠回读和恢复时拒绝改写。自动收敛期间，帧后的读值只反映查询时刻。
- 读参和能力查询可指定 `groups` 中的 `exposure`、`roi`、`format`、`trigger`、`white_balance`、`quality` 和 `io`。`LineSelector` 或 `BalanceRatioSelector` 对应当前线路或颜色通道。其他线路和通道的权限在切换选择器后重新检查。

[USB3 面阵相机手册第 11 章](https://www.hikrobotics.com/en2/source/vision/document/2023/8/18/UD31198B_USB3.0%20Area%20Scan%20Camera%20User%20Manual_V2.4.0_20230307.pdf#page=58)介绍 ROI、采样、曝光、增益及颜色处理。[第 9 章](https://www.hikrobotics.com/en2/source/vision/document/2023/8/18/UD31198B_USB3.0%20Area%20Scan%20Camera%20User%20Manual_V2.4.0_20230307.pdf#page=43)介绍相机输出信号和频闪。功能和触发组合需按型号复核。

## 4. 参数怎样生效

### 4.1 保留、会话设置和单拍覆盖

| 来源 | 作用范围 | 优先级与恢复 |
| --- | --- | --- |
| 打开设备后读到的原值 | 本次会话的起点 | 未指定的字段沿用当前设备值，首次改动前保存受影响字段及依赖项的原值 |
| 上游独立配置节点 | 从写入并核验成功直到再次设置或关闭 | 只修改明确选择的字段。下一节点继承实际回读值。未填写和显式传入 `0`、`false` 有不同含义 |
| 采集节点内联设置 | 仅当前这次拍摄 | 临时覆盖同名字段，成功或失败后恢复拍摄前的会话设置。要持续生效就放置独立配置节点 |
| 关闭或作用域结束 | 会话结束 | 按参数依赖恢复打开后的原值，回读后再关设备。异常退出时必须按实际设备状态重建基线 |

单拍覆盖与会话设置复用同一配置模型、白名单和写入逻辑。控件未设置时不能把 UI 占位值写入相机。未绑定的静态参数由包内配置模型填充默认值、校验整组字段，区分未指定、零值和关闭。显式设置与自动模式冲突时在任何写入前报错。

项目的 [`parameter_input_bindings`](../../backend/contracts/workflows/workflow_graph.py) 将已声明参数绑定到可选、单值的 `value.v1` 输入。本次将 `exposure_us` 绑定到 `exposure_input` 后，实际调用[参数解析器](../../backend/service/application/workflows/execution/parameters.py)验证了连线值 2500 优先于固定值 1200，未连接且无固定值时使用示例默认值 600，负数被拒绝。未绑定的增益未自动填入 schema 默认值。这些数字是测试数据，未联机写入。 正式目录已经绑定该端口，未给 `exposure_us` 设置默认值。没有连线或固定值时保持原曝光，显式选择 `manual` 时须提供对应数值。

曝光可由允许的工艺输入提供，仍须检查有限数、单位、工艺范围和相机当前范围。对必须动态赋值的工位另设明确的来源模式并核对端口是否提供，防止上游禁用后静默回退。动态 ROI 建议用一个已声明的矩形对象参数，整组接收同一拍次的坐标并校验。设备身份、SDK 路径、会话、触发权限和超时不开放动态绑定。

示例中打开后曝光为 600 μs，公共配置节点改为 1200 μs。A 继承 1200 μs，B 临时覆盖 2500 μs，C 再次继承 1200 μs。关闭后恢复 600 μs。若 B 由独立配置节点改为 2500 μs，C 也继承 2500 μs，直到后续节点明确改回。

以下是 **B 节点的参数示意**。`session` 与 `ready` 由连线传入，`request` 中的工件号不能覆盖相机序列号。独立拍摄时选择 `standalone` 并填写 `serial_number`。

```json
{
  "device_mode": "session",
  "shot_key": "side",
  "trigger_source": "software",
  "capture_mode": "trigger_and_wait",
  "ready_mode": "confirmed",
  "frame_timeout_ms": 2000,
  "overrides": {
    "exposure_mode": "manual",
    "exposure_us": 2500,
    "gain_mode": "manual",
    "gain_db": 0
  }
}
```

### 4.2 写入和恢复顺序

1. **检查状态**。验证会话归属、代次、顺序号、剩余时间和未决触发。禁止在曝光中、已借用缓冲未归还或状态未知时改参。查询功能、选择器和当前权限，先排除无需接触设备即可判断的配置冲突。
2. **保存现场**。读取将改动的参数、关联开关和选择器的原值。多通道参数按选择器分别保存。记录本次操作前状态和会话初始状态，两者用于不同的恢复目标。无法确定恢复值时拒绝常规写操作。
3. **按依赖写入**。首版在停流状态下修改。先选择必要的采样和像素格式，再确定 ROI 和载荷。触发模式、帧率和曝光可能互相限制，切换后重新查询权限与范围。设置手动值前关闭对应自动控制。每步检查返回码并回读，全部完成后再整组核对。SDK 多次写入没有跨字段原子性。
4. **确认本拍有效**。参数节点成功后返回已核验的设置快照。触发前复查关键字段、光源放行条件与超时预算。取图后用有效帧信息核对宽高、格式、偏移及可用的曝光和增益。设备若存在设置延迟，先按机型验证停流重启或就绪条件。禁止在后台额外拍一张“预热图”。无法证明第一张应用了新设置时不得声称支持逐拍切换。
5. **处理失败**。部分写入失败时停止发令，按依赖关系恢复本次操作前状态并回读。恢复失败则标记会话不可继续、保留设备和失败字段记录，尝试停流和关闭。已经发令的场合保留曝光事实或未知状态。进程异常退出可能跳过恢复，接手前须核对已知安全配置，不能把未知状态直接视为正常初始值。

首版 `summary` 包含 `requested`、`settings` 和 `config_revision`，采集节点还输出实际帧号、尺寸、格式和时间戳。曝光与增益来自配置回读，不能证明真实首帧已生效。参数恢复失败通过节点或作用域错误报告。帧级曝光和增益、完整恢复审计待机型验证。

### 4.3 曝光、增益和触发

- 手动曝光先确认当前曝光模式允许按时间控制，再将 `ExposureAuto` 设为 `Off`，核对 `ExposureTime` 范围并按 μs 写入。固定手动机型可无自动开关。明确要求手动值时，拒绝与 `Once` 或 `Continuous` 同时配置。
- 增益单独处理自动开关及量程。仅对单位确认为 dB 的功能使用 `gain_db`。若设备提供离散的 `PreampGain`，应以设备枚举表达，不把它直接换算为任意浮点增益。数字增益单独配置。
- 自动曝光、自动增益或自动白平衡可能依赖多帧收敛，部分机型切换触发模式还会改变自动控制。`Once` 表示一次自动调整过程，不能保证第一帧即收敛。需要收敛时由调试流程显式安排试拍，读取结果后固化手动配方。生产多光源流程优先使用每拍明确的手动参数。[海康 USB3 面阵相机曝光说明](https://www.hikrobotics.com/en2/source/vision/document/2023/8/18/UD31198B_USB3.0%20Area%20Scan%20Camera%20User%20Manual_V2.4.0_20230307.pdf#page=68)
- `set-trigger` 只配置，不布防。`capture-frame` 默认继承会话设置，无设置时采用软件触发。外部触发须指定已经配置为输入的物理线，边沿默认 `RisingEdge`，也可设为 `FallingEdge`。输入去抖、触发延迟与光源稳定等待三者独立。参见[硬触发与同步频闪](../examples/workflows/hikrobot-mvs.md#外部触发与同步频闪)。

## 5. 拍摄 ROI 的约束与坐标

`set-roi` 设定相机采集窗口，会影响传输图像的尺寸和载荷。若只需要在同一帧中检查多个区域，保留一次全幅拍摄，再用下游图像节点裁剪。自动曝光或自动白平衡统计区域属于独立能力，不能替代拍摄 ROI。

### 5.1 节点配置

- `roi_mode=keep` 保留当前窗口，禁止同时传入矩形。`full` 请求当前采样和像素格式下允许的最大完整视野。`rect` 要求整数 `width` 和 `height`，可选整数 `offset_x` 和 `offset_y`，省略时使用当前最小偏移，以设备当前采样坐标系的左上角为基准。首期单区域，设备有选择器时须确认使用的区域。
- 例中假定当前完整视野为 4096 × 3072，设置左上角 (1024, 768)，尺寸 2048 × 1536。仅在该相机返回的步进、范围和格式允许时采纳。

```json
{
  "roi_mode": "rect",
  "offset_x": 1024,
  "offset_y": 768,
  "width": 2048,
  "height": 1536
}
```

### 5.2 从一个窗口切换到另一个窗口

1. 停流并确认没有未决触发或借用中的帧。读取并保存窗口、已选区域、居中开关、翻转、采样和像素格式。设备若自动居中且不允许手动偏移，应拒绝任意矩形，或选用已验证的居中模式。
2. 读取完整视野和各整数功能的动态约束。要求宽高为正，`offset_x + width ≤ WidthMax`、`offset_y + height ≤ HeightMax`。对每项验证 `min ≤ value ≤ max`，已知正步进时验证 `(value - min) % inc == 0`。各轴独立检查。禁止假定所有相机按 2、4 或 8 对齐。
3. 旧偏移可能限制扩大窗口，旧宽高也可能限制新偏移。常见可写路径是先把偏移移到设备允许的最小值，再读宽高范围、写目标宽高，再读偏移范围并写最终偏移。若当前模式要求先缩小窗口，以设备约束确定合法中间值。每次写入后刷新关联约束，不能仅凭旧窗口下的动态上限拒绝合法目标。没有已验证的安全顺序时停止并恢复。
4. 回读四个字段、实际像素格式和 `PayloadSize`，重新核算缓冲、转换区和图像预算，确认后重新布防。任何不一致默认失败，返回相邻合法值供配置人员选择，禁止静默截断。恢复全幅和恢复原 ROI 同样执行完整检查。
5. 首张图核对实际宽高和格式。若设备提供有效的帧偏移或 Chunk 信息，再与配置比对。相同宽高但不同位置的两次拍照不能仅靠图像尺寸判定生效。实机用位置可识别的靶标验证 A → B → A、边界窗口与恢复全幅。见[海康 ROI 与分辨率说明](https://www.hikrobotics.com/en2/source/vision/document/2023/8/18/UD31198B_USB3.0%20Area%20Scan%20Camera%20User%20Manual_V2.4.0_20230307.pdf#page=58)。

### 5.3 结果坐标

当前每张图提供采集尺寸、配置版本和设备可读的窗口偏移与翻转状态。完整视野、采样倍率和标定映射待扩展。无翻转、无合并抽样且下游未缩放时，完整视野中的位置为 `(x + offset_x, y + offset_y)`。上述示例中 ROI 内的 (100, 50) 对应全幅的 (1124, 818)。

若模型输入做过缩放或补边，应先逆变换回本拍图像，再换算采集窗口。存在翻转、抽样、像素合并或标定畸变时使用匹配的变换与标定版本。无法确定映射时仅输出当前图像坐标。多光源图若窗口不同，合并前需转换到共同坐标系。

## 6. 错误与验收

| 场景 | 预期行为 |
| --- | --- |
| 参数不可用或受模式限制 | 区分 `MV_E_GC_NODE_NOT_FOUND`、`MV_E_GC_ACCESS`、`MV_E_SUPPORT`。仅查询时逐项显示状态，明确要求写入却不可用时阻止发令 |
| 越界、步进或调用状态不符 | 报告 `MV_E_GC_RANGE`、`MV_E_CALLORDER` 等原始错误、当前范围和失败步骤，不自动改为最近值 |
| 改参中断、回读差异或恢复失败 | 停止该拍，标出已写入和恢复失败的字段，保留原始错误与恢复错误，拒绝继续使用状态未知的设备 |
| 连续两次设置相同值 | 在核对有效状态后可省略重复写入，两个采集节点仍然各自发令，禁止以配置相同为理由复用图片 |
| 三拍的中间一拍临时覆盖 | 核对 A/B/C 三张图与配置标识，B 的设置不泄漏给 C。显式配置节点则应保持到下一次修改 |
| 同尺寸换位置、全幅与小窗口切换 | 构造偏移、步进、只读、载荷变化和格式重新协商。验证图像边界、首帧来源、坐标映射、参数恢复和无多余曝光 |
| 退出、强停、重新接管 | 核对设备可重开，初始配置已恢复或进入明确的待复核状态，未决拍摄隔离，外部光源按工位设计关闭 |

模拟测试记录每次 SDK 读写、触发、取帧、归还和关闭的顺序。真机测试按型号、固件和接口记录能力快照，对照 MVS 客户端检查参数、原始帧、首帧生效及恢复。验收记录必须注明哪些能力已验证，哪些仅查询过接口，哪些仍缺少目标设备。
