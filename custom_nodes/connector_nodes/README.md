# Connector Nodes

二维连接器的行业扩展包，版本 0.1.10。按[清单](manifest.json)要求，启用前须先安装并启用 `opencv.nodes >=0.1.10 <0.2`，由它提供 `image-pose.v1` 和 `geometric-features.v1` 两种公开端口类型。即使工作流未放置 OpenCV 节点，连接器仍需要这项依赖。现场计量精度按工位另验。

节点包依赖与 Python 库依赖分开检查。`opencv-python` 提供 `cv2`，不能替代 `opencv.nodes`。重新生成目录时，[生成脚本](workflow/catalog_builder.py)使用仓库中的 OpenCV 类型定义做校验。已有 [catalog.json](workflow/catalog.json) 随包交付，现场安装和运行无需执行生成脚本。

| 节点 | 输入 | 输出 | 职责 |
| --- | --- | --- | --- |
| Pin Array Locate | image、pose；显式 Layout | pins、features、checks、summary；可选 debug_preview | 固定身份、有限边缘和具名端点观测；配置候选带内的额外 PIN 检查；Preview 可选逐 PIN 剖面，Runtime 不生成 |
| Connector Measure | 同次观察的 pins、features | measurements、summary、annotations、result_geometry | Width、Pitch、Total Pitch、Gap、Offset、Length、Angle；不重新读图或检测 |

公差交给通用 Check Limits，图像显示及文件记录使用已有节点。普通二维采样、几何、标定和定位属于 OpenCV 包，共享函数从 `amvar_node_sdk.metrology` 导入。Core 不依赖本包。

`Image Encoding` 必须与输入来源一致：默认 `native` 保留原始强度；确定采用 sRGB 编码的图片选择 `srgb`，在采样前逐通道还原线性强度。该选项不改变图像坐标或显示图片，也不自动猜测相机 Gamma。相机存在另外的 Gamma、色调映射或饱和裁剪时，需要独立验证成像设置，不能简单套用 sRGB。

采样类型的 `Min Gradient` 是绝对梯度底线，`Relative Gradient` 是各扫描线最大绝对梯度的比例，实际门限取两者较大值；后者默认 0，范围为 0–1。阈值按采样类型显式保存，可为 PIN 所在行和背景候选带使用不同类型。已有原始强度配方不隐式启用新选项。合成示例显式选择 sRGB，并保留原始公差。

二维连接器界面随独立 ZIP 交付。安装并启用所需的 OpenCV 提供包和连接器后端后，工作台 API 1.1 按后端版本与内容摘要装载匹配的受信任界面。包禁用不影响原有 Core/OpenCV 工作流。

PIN 编辑器使用版本化参考图配置固定身份、扫描带和具名端点；尺寸编辑器从显式 Pins/Features 连线读取布局，支持批量预览、添加和恢复。公差由通用 Check Limits 表定义。需要图表联动时，将 `result_geometry` 接入 Value Preview 的 Geometry，并将其 Table 输出接入 Image Preview 的 Results；不按节点名称或位置自动绑定。详细契约和验证边界见 [编辑与结果解释实现记录](../../docs/development/connector-usability-implementation.md)。

使用步骤、边界与剩余验收见 [实施基线](../../docs/development/connector-inspection-2d.md)；可生成的工作流见 [工程示例](../../docs/examples/workflows/connector-inspection.md)。

## 作者构建与验证

在仓库根目录执行。作者机复用已安装依赖的 frontend/web-ui 工具链。现场使用预编译的 Vue 3 模块和样式，无需 Node、CDN 或重建工作台，后端仍使用发行包同目录 Python。

```powershell
conda activate amvision
node custom_nodes/connector_nodes/frontend/build.mjs .tmp/e-connector-ui
node custom_nodes/connector_nodes/frontend/smoke.mjs .tmp/e-connector-ui
node custom_nodes/connector_nodes/frontend/browser-smoke.mjs .tmp/e-connector-ui
python -m custom_nodes.connector_nodes.frontend.package_ui .tmp/e-connector-ui .tmp/e-connector.zip
python -m custom_nodes.connector_nodes.frontend.package_ui .tmp/e-connector-ui .tmp/e-connector-ui.zip --ui-only
```

第一份 ZIP 包含后端与界面，第二份仅包含界面。打包时核对 manifest 登记的每个后端文件。独立测试在 jsdom 中加载构建产物，以模拟宿主核对两个弹窗、模板读取、配方提示、提交冲突、只读状态与卸载。浏览器测试通过项目 Playwright 启动本机无头 Chrome，在离线 Shadow DOM 中加载同一套模块和样式，检查缩放后的原图点选、方向和截面写回、二次打开、只读切换与销毁。可用 PLAYWRIGHT_BROWSER_CHANNEL 选择本机其他浏览器通道。

- `custom.connector.pin-array-locate.layout` 由 `PinLayoutEditor` 编辑。通过 `resources.read` 选择当前项目已有的定位模板，读取指定版本原图，单击标记中心。模板创建和导入仍在工作台完成。
- `custom.connector.measure.items` 由 `MeasurementEditor` 编辑。显式连接同一观测的 Pins 与 Features 后可从参考图选择两点确定方向与截面。
- 编辑器按当前参数与直连上游提示模板版本、来源节点、PIN 和端点引用问题，并列出配置声明的检查项和单位。提示允许分步修正，提交仅更新当前字段。校验范围限于已装载的编辑器，不注册全局保存钩子。最终几何有效性由运行时检查。
