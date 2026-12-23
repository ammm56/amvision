# 节点开发 SDK

Python 工程位于 [python](python/pyproject.toml)，包名 `amvar-node-sdk`，导入名 `amvar_node_sdk`。从仓库根目录执行以下命令。

```powershell
conda activate amvision
python -m pip install --no-index --no-build-isolation --no-deps -e ./sdks/node/python
python -m pip wheel --no-index --no-build-isolation --no-deps ./sdks/node/python -w ./dist
```

独立开发只需复制整个 Python 工程。工作台类型声明和离线示例随作者 wheel 提供。CPU 和 NVIDIA 发行时由装配程序复制运行模块到 `app/amvar_node_sdk`，排除示例，运行时不依赖可编辑安装。

## 分工与迁移

| 环节 | 职责和验收 |
|---|---|
| 1–3 运行、互斥、就绪 | 由宿主管理进程、项目权限、资源和执行时限。节点包不得直接访问数据库或私有模块 |
| 4 任务续接 | 沿用原任务事务、提交号和去重规则。验证任务完成后能继续提交，循环和多重登记在发布前被拒绝 |
| 5 系统能力 | 数据集、标注、训练、评估、转换、部署、推理、任务和应用调用由独立系统包声明。对比已发布版本与新建候选的输出，检查权限及缺包提示 |
| 6 操作界面 | 独立界面包声明图像、数值、表格、视频帧、状态、趋势和操作控件。第三方可用公开端口和界面扩展，复用已有离线工作台。核对参数、连线、事件、保存、导入和禁用 |

旧发布快照保留原始标识。迁移在新草稿进行，安装并核对目标包后重新发布，原实例不会自动切换。工作台仅加载已安装、启用且摘要匹配的扩展资源。不执行工作流 JSON 中的脚本。

参见[作者指南](../../docs/nodes/author-sdk-v1.md)、[工作台扩展](../../docs/nodes/node-pack-workbench.md)和[执行入口](../../docs/architecture/workflows/workflow-entries.md)。

## 开发和发行

从仓库根目录安装 `requirements_nodes.txt` 中的两个可编辑工程。旧的热重载父进程、推理守护进程和 Worker 在 Windows 上可能继续向子进程传递旧搜索路径。迁移后完整重启三个开发入口，按[开发环境](../../docs/deployment/development-environment.md)核对部署预热和 Worker 心跳。

`amvar-node-libraries` 只向宿主和历史 1.x 插件提供共用模块。PLC 包维护 Modbus TCP，YOLOE 包维护检测几何变换和文本编码，SAM3 和 YOLOE 在各自安装包内携带相同的分词器，离线安装互不依赖。宿主按 `custom_nodes/pyproject.toml` 选定源码，发行时仅复制对应 Python 模块，无需在现场运行 pip。旧导入路径仍可使用。独立作者只使用公开 SDK 时无需安装共用模块。

点云、几何与测量的共享数据契约继续随 SDK 提供。二维计量的刚性定位、扫描带采样和平面标定由视觉包维护，按同一份源码提供 `amvar_metrology` 共用模块，原 1.x 数组接口按需加载。与具体设备和模型相关的实现由各包维护。仅有目录注册结果不能证明现场 SDK、驱动、模型权重或物理设备可用。

## 离线验证

```powershell
python -m amvar_node_sdk.examples.display .tmp/reading
python -m amvar_node_sdk.examples.control .tmp/control
python -m pytest tests/test_node_pack_repository.py tests/test_author_node_sdk.py tests/test_node_pack_release.py
```

需要自定义 Vue 组件时，运行 `python -m amvar_node_sdk.examples.vue_node my-meter` 生成独立工程。参考[离线构建与上机验证](python/src/amvar_node_sdk/examples/vue_node/README.md)。工作台 API 1.2 通过 `appWidget` 挂载控件，`widget.send` 只向已连线的 SDK 入口提交值，接入新控件无需修改宿主。

安装 `example.adjust.zip` 后，把「SDK 事件」的值接到「读数修正」的读数输入，将修正值连接到「数值读数」或「数值趋势」。在节点属性中填写修正量，在应用模式选中两个面板。发布并启动测试实例。输入 10、修正量为 2 时，下游应显示 12。

[读数修正源码](python/src/amvar_node_sdk/examples/control.py) 只导入公开 SDK 和 Python 标准库。声明 `Display("value-preview", widget="number", event_input="reading").metadata()`，将控件输入绑定到本节点的 `value.v1` 端口。图的连线决定事件来源。目录声明还需包含 `ui.preview` 和 `response-body.v1` 显示输出。处理函数负责校验值与业务约束，在输出端口返回结果。工作台不执行图中提供的脚本。控件种类、参数及运行限制见[现场操作](../../docs/architecture/workflows/runtime-display.md#现场操作控件)。

安装 `example.reading.zip` 后，在图中将任意 `value.v1` 输出接到「测量读数」的「读数」端口。设置标题，在应用模式中选择「显示」输出。也可以通过 SDK 事件传入读数。节点声明 `ui.preview` 和 `display_v1`，使用 `response-body.v1` 输出结果。声明中的 renderer 是渲染提示，不是模块路径。示例使用已有数值渲染器。自定义交互界面按工作台扩展契约单独打包，不从导入的图中加载脚本。

系统节点通过 `operation.v1` 登记受控操作，宿主核对包、节点标识、端口和参数签名，预览禁止提交业务操作。项目身份取自运行上下文。普通作者回调不能读取宿主内部请求或直接取得上传句柄。新编排需要安装相应官方包。已有安装库不会在更新时自动切换包版本，旧图在确认新草稿、重连端口并重新发布前继续使用原快照。
