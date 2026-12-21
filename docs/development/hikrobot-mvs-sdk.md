# 海康 MVS SDK 能力与图像格式

核对基线为本机 Windows x64 的 MVS 开发目录和运行库 SDK 4.9.0.3。下表区分 SDK 接口、相机固件提供的 GenICam 节点和 [amvar 独立节点包](../../custom_nodes/hikrobot_mvs_nodes/README.md)已经开放的能力。未连接相机，具体型号的选项、时序和效果待验收。

## 采集格式与输出格式

- **采集格式** `pixel_format` 对应相机 `PixelFormat`。留空沿用设备值。`set-image-format` 用于同一会话的公共设置，`capture-frame` 可只覆盖本拍，`preview-stream` 可在调试期间切换。先读相机枚举、访问权限，再与包内白名单取交集。单色相机复制三个通道仍然只有灰度信息。
- **输出格式** `output_format` 决定节点交付的矩阵。默认 `auto` 仍按源格式处理，已有工作流不用迁移。`gray8` 为单通道，`bgr24` 为 B、G、R 各 8 位，`bgra32` 为 B、G、R、A 各 8 位。现场所称 BGR32 在此按 BGRA32 处理，不表示每通道 32 位浮点数。源图有 Alpha 时保留，缺少时补 255。`summary.pixel_format` 是源格式，`summary.output_format` 是实际矩阵格式 Mono8、BGR8 或 BGRA8，四通道的 `alpha_source` 为 `camera` 或 `opaque`。
- **显示与存盘**。预览始终编码缩放 JPEG，忽略 Alpha。采集节点交付原尺寸的执行期图片引用，不自动写文件。四通道使用 typed image 注册。原始 LocalBuffer 或仅接受灰度、BGR 的下游应先选兼容布局。2500 万像素单张灰度、BGR、BGRA 矩阵分别占约 25、75、100 MB，尚需另计相机缓冲、转换临时区和预览。

| 节点支持的相机符号 | `auto` 的输出 | 处理方式 |
| --- | --- | --- |
| Mono8 | Mono8 | 独立复制 |
| Mono10、Mono12、Mono16 | Mono8 | 每像素两个字节，小端低位对齐，取有效位中最高 8 位。输出不保留高位深原始数据 |
| BayerRG、GR、GB、BG 各 8、10、12 位 | BGR8 | `MV_CC_ConvertPixelTypeEx` 转换至 BGR8。10/12 位输入每像素两个字节 |
| RGB8、BGR8，含 Packed 后缀 | BGR8 | RGB 交换红蓝通道 |
| RGBA8、BGRA8，含 Packed 后缀 | BGRA8 | RGBA 交换红蓝通道，保留第四字节 |

仅接受紧密排列、无附加数据的单图。Mono/Bayer 的 10/12 位紧凑打包变体、YUV、JPEG、HB 压缩、多分量、行填充和 Chunk 未开放。原生 Bayer 的色相、反转和窗口奇偶偏移需要用色卡核对。

## SDK 与节点包覆盖情况

| 能力 | 已实现 | 待扩展或由其他模块承担 |
| --- | --- | --- |
| 设备与连接 | SDK 诊断、GigE / USB3 枚举、序列号及型号核对、独占句柄、[正式 Worker 常连接](hikrobot-mvs-connection-lifecycle.md)、借用检查、空闲巡检、SDK 设备异常回调、退避重连、基线与未决保护、设备状态 | 独立流异常回调、GenTL 采集卡、IP 配置、包长优化、重传和 USB 传输调优 |
| 特性访问 | 枚举值、访问模式、范围、步进、写后回读和恢复 | 未开放任意名称写入、设备文件、User Set 和配置导入导出 |
| 曝光与增益 | 保持、手动、单次自动、连续自动、可选自动上下限、逐拍覆盖与在线回读 | 抗闪烁、HDR 和自动调节目标区 |
| 视野与色彩 | 单矩形 ROI、全幅、反向框选、翻转、源格式、输出布局、RGB 通道比值、自动白平衡、Gamma、黑电平 | Binning、Decimation、多窗口、LUT、去噪、色彩校正 |
| 触发与时序 | FrameStart 软件触发、外部上升沿和下降沿、输入去抖、触发延时、关闭缓存、帧率限制、曝光同步频闪、逐帧等待和连续预览 | 自由运行、Burst、就绪输出、任意脉冲、Sequencer、多机同步 |
| 图像与记录 | 主动取帧并归还、丢包与长度校验、帧号及时间戳、灰度和彩色转换 | 事件回调、Chunk、HB 解码、SDK 录像和回放。常规图片存盘由工作流保存节点负责 |

以上项目仅表示节点包已实现对应调用和校验。不同机型的线路、自动控制和图像参数需以当前枚举、权限与回读为准。选定型号后，应先断开灯负载，用测量设备确认输入边沿、去抖时间、曝光与输出极性及时序，再接入受保护的灯控。自动算法另测首帧、收敛帧数和恢复。

## 本机核对依据

文件路径相对于 MVS 的 `Development` 目录。

- `Includes/MvCameraControl.h` 的 `MV_CC_GetEnumValueEx`、`MV_CC_GetEnumEntrySymbolic`、`MV_CC_SetEnumValueByString` 和 `MV_XML_GetNodeAccessMode` 对应能力探测和枚举读写。`MV_CC_ConvertPixelTypeEx` 的转换表列出 Mono8、RGB24、BGR24、RGB24 Planar 及两种 YUV422 目标，未将 BGRA32 列作通用转换目标。
- `Samples/Python/MvImport/PixelType_header.py` 定义 `PixelType_Gvsp_BGR8_Packed`、`PixelType_Gvsp_RGBA8_Packed` 和 `PixelType_Gvsp_BGRA8_Packed` 等类型。类型常量不保证具体相机能输出该类型。`Samples/Python/MvImport/MvCameraControl_class.py` 提供转换、特性读写、事件、网络、USB、ISP 和录像等接口。
- `Samples/Python/AreaScanCamera/ParametrizeCamera_AreaScanIOSettings/ParametrizeCamera_AreaScanIOSettings.py` 给出 Line0 输入、Line1 频闪与曝光同步时序示例。`MV_XML_GetNodeInterfaceType` 用于区分浮点和整数特性。节点包按设备实际类型调用数值接口。参见[面阵相机手册](https://www.hikrobotics.com/en2/source/vision/document/2026/11/8/UD44719B_GigE_Area_Scan_Camera_User_Manual_V5.0.0_20251107_6014.pdf#page=61)和[控制实现](../../custom_nodes/hikrobot_mvs_nodes/backend/controls.py)。
- `Samples/Python/General/ConvertPixelType/ConvertPixelType.py` 以实际帧类型和指定目标类型调用转换接口。包内 [MVS 适配器](../../custom_nodes/hikrobot_mvs_nodes/backend/mvs.py)负责验帧及 Bayer 转换，[采集模块](../../custom_nodes/hikrobot_mvs_nodes/backend/capture.py)在独立矩阵上用 OpenCV 转换输出布局，无须新增运行库。
- [无硬件测试](../../tests/test_hikrobot_mvs_nodes.py)覆盖虚拟时间跨越 20 秒、单次打开、在线改参、参数拒写回退、停止恢复、帧复制、通道和 Alpha。另用本机真实绑定及合成数据检查 5000 × 5000 BGRA8 等帧。实机需记录型号与固件，验证实际枚举、长时预览帧间隔、首帧参数延迟、断线恢复、ROI 对位和下游格式兼容性。
- [控制与时序模拟测试](../../tests/test_hikrobot_mvs_controls.py)覆盖外部触发模板、选择器和通道恢复、自动控制、连续调节、丢包、写入失败、超时及停流失败。模拟脉冲和数值变化用于验证控制流程，无法推断实际电子时序或图像效果。
