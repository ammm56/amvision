# amvar Python 节点作者 SDK v1

## 版本与交付范围

[Python 接口](../../sdks/node/python/src/amvar_node_sdk/__init__.py)与 wheel 工程版本均为 `1.2.0`。宿主在[静态校验](../../backend/nodes/node_sdk_validation.py)中使用该版本匹配包的 `sdk` 范围，并将 SDK 版本纳入依赖身份。节点包、SDK、工作台接口分别定版。当前 15 个源码包均声明 `>=1.2,<2`。新增操作与显示声明还要求宿主提供对应能力。参见[操作与界面扩展](../../sdks/node/README.md)和[逐包验收](node-pack-progress.md)。

作者 wheel 包含示例和类型声明。[发行装配](../../backend/maintenance/release_assembly.py)将运行时 SDK 放入 `app/amvar_node_sdk`，排除作者示例。[发行冒烟脚本](../../tests/node_pack_bundled_smoke.py)检查实际导入路径和示例排除情况。仓库内存在构建入口不能证明目标机已更新，交付时需核对实际装配版本。

## 在仓库外构建两个包

[SDK 工程](../../sdks/node/python/pyproject.toml)的基础接口和打包工具只依赖 Python 3.12+ 标准库。视觉和量测扩展按需使用 NumPy、OpenCV 和 Pydantic，由节点包在清单中声明依赖。作者侧离线构建环境需预置 pip、setuptools 68+ 和 wheel。进入项目根目录构建 wheel，或把整个 `sdks/node/python` 目录单独复制到开发机。开发环境先激活 amvision。

```powershell
conda activate amvision
python -m pip wheel --no-index --no-build-isolation --no-deps ./sdks/node/python -w ./dist
```

将生成的 wheel 放入仓库外独立工作目录的 `dist` 子目录。切换至该工作目录，使用 64 位 Python 3.12+ 的干净环境安装，核对导入位置指向该环境，再生成样例。

```powershell
python -m pip install --no-index ./dist/amvar_node_sdk-1.2.0-py3-none-any.whl
python -I -c "import amvar_node_sdk as sdk; print(sdk.__version__, sdk.__file__)"
python -m amvar_node_sdk.examples.build ./packages
```

[样例源码](../../sdks/node/python/src/amvar_node_sdk/examples/build.py)使用 `packaging.build_backend` 生成两个可分别导入的 ZIP，自动计算每个文件和后端描述符的长度或摘要。先安装并启用 `example.gauge.zip`，再安装并启用 `example.inspect.zip`。工作流只需消费节点 `custom.example.inspect`。它调用提供方的 `example.double`，结果端口 `result` 输出 `{"mm":42}`。提供包的节点无需加入工作流。生产环境从同目录 Python 加载随宿主分发的 SDK，现场安装包不运行 pip，也不携带 SDK 副本。

## 从已登记的源码构建安装包

```powershell
conda activate amvision
python -m amvar_node_sdk.build ./custom_nodes/camera_nodes ./dist/camera.nodes-0.1.10.zip --publisher amvar
```

[构建器](../../sdks/node/python/src/amvar_node_sdk/build.py)只读取清单登记的文件，逐项核对文件名、字节数和 SHA-256，拒绝登记文件路径中的链接、包内输出和已存在的输出。源码变化后需复核并更新清单。命令只生成单个后端 ZIP，不导入节点代码，也不检查目标机驱动或执行安装。参见[构建完整性测试](../../tests/test_sdk_pack_integrity.py)。

构建成功后仍须在目标工作台预检、安装并启用。安装前先停止受影响的实例并核对停机回执。安装后按原绑定版本逐个重新发布、切换实例并复核触发入口。源码目录、ZIP 和历史快照均不能代替已启用的安装记录。

### 开发时更新同一版本

在源码目录用 `start_backend_service.py --reload` 启动开发服务。修改节点后更新清单，重新构建 ZIP，在工作台「节点 → 节点包」选择升级并上传新包。当前版本可直接重建，无需递增版本号。带界面且按内容配对的包需同时更新后端和界面。

更新仍检查发布者、文件摘要、依赖和运行占用。旧原件按摘要保留，运行中的实例不会被静默替换。仅预存不能覆盖当前版本。普通启动和发行包继续禁止同版本替换。

## SDK 1.2 运行资源和视觉能力

- `run.resources` 提供 `request.run_resource(key, factory, closer)`。同一工作流运行内按包、版本和名称复用，运行结束统一释放。显式关闭设备后需从包内登记表移除，避免重复关闭。
- `image.matrix` 提供 [`request.vision`](../../sdks/node/python/src/amvar_node_sdk/vision.py)。`vision.inputs` 和 `vision.parameters` 为工作副本，矩阵默认只读。读写只使用本次绑定或发布的图像引用。预览、保存和测量资源分别声明 `image.preview`、`image.save`、`measurement.read`。相机从请求读取保存位置还需 `image.save.request`。
- 海康 MVS 同时声明 `image.matrix` 和 `image.frame`。帧源用 `vision.publish_frame` 提交 uint8 矩阵。[宿主](../../backend/service/application/workflows/node_sdk_vision.py)根据执行图判断是否为临时输出，节点不能指定缓冲复用或假定没有复制。
- 二维计量数据契约由 `amvar_node_sdk.metrology.contracts` 提供。刚性定位、扫描带采样与平面标定由视觉节点包维护，旧数组接口由 `amvar-node-libraries` 提供实现。使用其他包的端口类型仍需声明直接依赖。
- `ModelProvider` 在宿主管理的会话中加载、预热、验证和释放模型。消费者用 `ModelInput.apply` 在锁内调用。注册阶段不加载权重。
- `model.pool` 提供 `request.acquire_session(key, factory, closer)`。键是元组，应包含权重身份、设备和精度。宿主按包和版本隔离，在当前进程的有界资源池中复用会话。没有进程作用域时仅在本次运行内复用。退出节点时归还租约，节点不得缓存借用的会话。
- `cloud.read` 提供单个当前运行的只读点云，由 `CloudInput.read` 分块借用。此接口不负责创建或修改点云。

### 可选登记与宿主适配

[宿主适配器](../../backend/service/application/workflows/node_sdk_adapter.py)按包声明提供可选入口或在登记时检查权限。节点包通过 `Registrar` 登记，执行时通过 `Invocation` 使用获准的能力。

| 声明 | 作者入口与现有用例 |
| --- | --- |
| `model.loader` | `register_model` 登记 `ModelProvider`，见 [SAM3](../../custom_nodes/sam3_segment_nodes/backend/entry.py) 和 [LocateAnything](../../custom_nodes/locateanything_nodes/backend/entry.py)。YOLOE 使用 `model.pool` |
| `cloud.process` | 通过 `request.cloud` 使用[点云处理接口](../../sdks/node/python/src/amvar_node_sdk/cloud/__init__.py)。同时声明 `cloud.preview` 可用 `register_input_inspector`，见[三维计量](../../custom_nodes/metrology3d_nodes/backend/entry.py)的文件与点云输入检查。导出和保存分别声明 `cloud.export`、`cloud.save` |
| `device.runtime`、`device.driver`、`device.preview` | 分别对应 `request.devices` 与 `register_worker_startup`、`load_driver`、`register_interactive_preview`。见[海康 MVS](../../custom_nodes/hikrobot_mvs_nodes/backend/entry.py)。启动登记只在运行实例中生效 |

软件专项已收尾。设备模拟和合成图测试不能确定真实采集性能，待相机接入后按[工位验收](node-pack-acceptance.md)实测触发、帧序、预览开关对节拍的影响及断线恢复。

### 视觉模型资源

节点 ZIP 不含模型或 Python 环境。开发时使用 amvision，发行时使用随宿主装配的 Python。按包清单准备 PyTorch、Pillow 等依赖，并在宿主的 `data/files/models/pretrained` 下预置模型。SAM3 安装完成后还需按实际消费节点加载并预热，注册成功只说明节点可用。

YOLOE 的 `yoloe/segmentation/<系列>/<变体>/manifest.json` 记录源文件的相对路径 `checkpoint_path`。例如 `checkpoints/model.pt` 对应同目录的 `checkpoints/model.weights.pt`。迁移机器时一并复制清单及纯张量文件。加载器只用 `torch.load(weights_only=True)` 读取后者，不会自动转换或执行源文件中的模型类。

纯张量文件使用 `torch.save` 保存字典，`format_id` 固定为 `amvar.yoloe.weights.v1`。`state_dict` 是非空的参数名到张量的映射，另含 `model_config`、`class_names`（整数索引到名称）、`input_size`、`model_name` 和 `model_scale`。导出时记录 `source_sha256`，交付前回读核对键、形状、类型和张量值。

## 交付工作台界面

wheel 同时提供[工作台 TypeScript 声明](../../sdks/node/python/src/amvar_node_sdk/workbench.d.ts)、[单包构建器](../../sdks/node/python/src/amvar_node_sdk/packaging.py)和两个无硬件示例。`python -m amvar_node_sdk.examples.workbench ./packages` 生成后端、界面、整包和纯声明页面 ZIP。使用 Vue 组件时参考[离线构建示例](../../sdks/node/python/src/amvar_node_sdk/examples/vue_workbench/README.md)。现场直接导入预编译成品。配对、挂载、撤销和页面复用见[工作台 SDK](node-pack-workbench.md)。

## 后端声明

[后端清单](../../backend/contracts/nodes/node_pack_manifest.py)保留节点包 ID、版本、分类、能力、兼容性和超时字段。受管导入要求单包发行描述符，旧开发目录不能直接作为发行物。后端字段见下表。

| 字段 | 含义 |
| --- | --- |
| `module`、`sdk` | 受管 Python 模块名和作者接口版本范围，例如 `example_gauge`、`>=1,<2`。不同包模块名不能冲突 |
| `entrypoints.backend` | 形式为 `custom_nodes.example_gauge.runtime:register`，对应包内 `runtime.py`。自身其他 Python 文件通过相对路径导入 |
| `customNodeCatalogPath` | 指向本包 JSON 目录，含至少一个 `python-callable` 节点。节点版本、所属包 ID 和版本显式填写 |
| `files` | 除描述符自身以外的全部后端文件。每项记录 `file`、`size`、`sha256` |
| `imports` | 导入根名到分发名的映射，例如 `{"PIL":"Pillow"}`。必须与当前平台 `compatibility.pythonDistributions` 及平台附加分发一致。静态核对版本、模块唯一来源和入口文件摘要，未执行原生库或硬件自检 |
| `algorithms` | 纯算法公开声明，每项包括本包的 `id`、`version`、`inputSchema` 和 `outputSchema` |
| `dependencies` | 直接依赖声明。每项包含 `nodePackId`、`versionRange`，以及算法 ID 到版本范围的 `algorithms` 映射或公开类型 ID 的 `payloads` 数组 |

`payload_contracts` 中的数据类型 ID 带主版本后缀，例如 `example.length.v1`。同一类型只能由一个提供包声明。节点端口可使用本包类型、显式依赖的类型和宿主内联 JSON 类型。版本范围采用 Python packaging 的版本比较规则。缺少直接或传递依赖、类型冒用、算法版本不符、注册键重复、循环依赖均拒绝启用。

## 声明跨项目资源

在节点的 `parameter_schema` 里为资源标识字符串指定 `x-amvar-resource`。应用包按已安装节点的 `properties` 和 `items` 逐层处理嵌套对象和多维数组。请直接在叶子字段声明，不能把资源标记放在 `oneOf` 等分支中。声明不支持或值类型错误时检查报错中的节点和参数路径。普通业务 JSON 不按键名推断资源，包括第三方自定义的 `template_resource` 和 `calibration_resource`。详见[应用包](../api/workflow-app-packages.md)。

例如下列节点同时引用一个被调用实例和多个标注作业。

```json
{
  "type": "object",
  "properties": {
    "target": {"type": "string", "x-amvar-resource": "runtime_id"},
    "jobs": {"type": "array", "items": {"type": "string", "x-amvar-resource": "job_id"}}
  }
}
```

可用类型包括 `project_device`、`runtime_id`、`job_id`、`annotation_version_id`、`dataset_id`、`dataset_version_id`、`dataset_export_id`、`model_version_id`、`model_build_id`、`deployment_instance_id` 和 `execution_policy_id`。业务文本无需标记。应用包不会安装节点包或复制资源文件。目标实例须在导入时明确选择，见[应用包说明](../api/workflow-app-packages.md)。

## 登记和执行

入口函数同步接收 `Registrar`，只读 `definitions` 提供本包节点类型、版本和各端口类型。每个声明的处理器必须恰好登记一次。节点用 `register_python_callable(node_type_id, handler)`，算法用 `register_algorithm(id, handler)`。注册结束后禁止追加登记。模块导入和注册函数不得连接设备、加载模型或读写业务数据。

节点处理器接收 `Invocation`，包含包和节点版本、节点实例、Run、调用 ID、用途、只读参数和输入。字典为只读映射，数组为元组。返回按端口命名的映射，宿主将结果复制为独立 JSON 值，逐项校验必需端口、`multiple` 和数据类型。不允许多余端口。端口 `metadata.nullable` 缺省为假。每组输入、参数、输出及单次算法请求或响应分别限制深度 32、65536 个值、JSON 编码 1 MiB，拒绝非有限数及任意 Python 实例。作者 schema 采用 JSON Schema 2020-12，只允许指向当前文档 `#/$defs/名称` 的本地引用，拒绝递归、动态、外部和展开规模超限的引用。

- `request.control.checkpoint()` 在取消或超时后抛错。`remaining_seconds()` 返回剩余秒数，`cancelled()` 查询取消或到期。`progress(completed, total, message)` 最多每 100 毫秒报告一次，文本截取前 256 字符。`on_cleanup(callback)` 登记无参数清理，在退出时逆序执行。
- `request.call(provider, algorithm, value)` 只能使用已声明的直接依赖。提供方同步接收只读值和执行控制，返回 JSON 值。子调用继承取消和剩余预算，受提供包最大时限约束，不能获取消费者的资源或业务上下文。
- 节点按默认串行策略执行。可在节点 `metadata.resources` 声明资源模板数组，例如 `["device:{camera_id}"]`。宿主按节点参数解析并在调用前取得跨进程的排他占用，清理完成后释放。`request.resources` 返回已取得的键。无受管根目录时拒绝资源调用。

本版面向受信任的本地 Python 代码。接口限制和静态导入检查不构成恶意代码沙箱。扩展设计参见[设计稿](node-pack-sdk-design.md)。验证见[独立安装及双包测试](../../tests/test_author_node_sdk.py)。

## SDK 1.2 图像集合与结构化值

下文的 `ImageView` 和 `ImageBatch` 适用于未声明 `image.read` 或 `image.matrix` 的默认图像输入。两种扩展不能混用，矩阵模式也不能与点云输入混用。

- [条码包](../../custom_nodes/barcode_nodes/manifest.json)声明 `image.read`。[宿主](../../backend/service/application/workflows/node_sdk_images.py)将单值 `image-ref.v1` 绑定为 `ImageInput`，可查看 `metadata`，调用 `read()` 按需取得只读视图。另声明 `image.preview` 才提供 `preview(mode)`。多图使用单值 `image-refs.v1` 对应的 `ImageSet.items` 和可选原图 `source`，不支持 `multiple`。
- 声明 `image.matrix` 时通过 `request.vision.read()` 等方法读取矩阵，使用 `publish` 等方法登记输出，并将返回的引用放入对应端口。

使用集合端口的包声明 `sdk: ">=1.2,<2"`。复数 `image-ref.v1` 以元组传入，按顺序输出多个 `ImageOutput`。`image-refs.v1` 通过 `ImageBatch` 接收有序的 `items`、裁剪框 `boxes` 和原图索引 `indices`，返回 `ImageBatchOutput`。元数据可以省略，提供时必须与图像逐项对应。图像受下文的内存与生命周期限制。

参数和 JSON 输入为只读容器。需要修改副本或交给数据库、HTTP 客户端时使用 `amvar_node_sdk.values.plain_json`。`require_value_payload` 和 `build_value_payload` 读写 `value.v1`，`try_extract_value_by_path` 返回存在标记和值，可区分缺失字段和显式空值。参见 [SQL 节点](../../custom_nodes/database_nodes/backend/entry.py)与 [HTTP 节点](../../custom_nodes/http_nodes/backend/entry.py)。

## 单图输入输出

[单图处理器示例](../../sdks/node/python/src/amvar_node_sdk/examples/image.py)使用 `sdk: ">=1.1,<2"`，输入 `image` 和输出 `result` 均为单值 `image-ref.v1`。仅支持同一 Run 内已登记的 `memory` 类型原始矩阵。拒绝路径、文件对象、编码数据、外部缓冲和失效句柄。跨包纯算法仍只接受 JSON。

- `request.inputs["image"]` 是 `ImageView`，包含 `width`、`height`、`pixel_format` 和一维只读 `pixels`。GRAY8 每像素一个字节，BGR24 按蓝、绿、红排列，行间无填充。宿主直接借用矩阵，调用结束或异常时释放视图。作者不得保留派生视图或访问底层缓冲，Python 无法强制撤回作者自行构造的别名。
- 输出使用 `ImageOutput(width, height, pixel_format, pixels)`。最后一项为连续的字节、字节数组或单维无符号字节视图。宿主校验长度后复制一次，作者清理完成后才在本次执行中登记新图像。图像像素不计入内联 JSON 的 1 MiB 限制。

[图像测试](../../tests/test_node_sdk_images.py)以合成图检查 5、12 和 25 百万像素的输入输出逐像素一致、内存独立、成功和失败调用均撤回借用，并拒绝伪造输出与越界引用。

本机 amvision 开发环境单次对照中，2500 × 2000 的 GRAY8 图像耗时 8.41 毫秒，4000 × 3000 和 5000 × 5000 的 BGR24 图像分别耗时 45.24 和 91.96 毫秒。计时包含输入校验、输出复制及登记时的内容摘要计算，不含图像生成、采集或模型推理。每个规格仅采样一次，不能推断工位吞吐或尾延迟。

## 同目录 Python 验证与 1.1.0 历史对照

[冒烟脚本](../../tests/node_sdk_smoke.py)在仓库 `.tmp` 下建立独立临时安装库，验证 ZIP 解析、不可变目录、活动指针、注册、处理器调用和执行后摘要。仅选择消费节点，注册器自动带入提供包。开发态可执行 `python -B -m tests.node_sdk_smoke`。发行解释器从仓库根目录执行以下命令，读取当前仓库源码，保持已生成的发行目录不变。

```powershell
release/full-windows-x64-cpu/python/python.exe -I -B -c "import sys,os,runpy; sys.path.insert(0,os.getcwd()); runpy.run_module('tests.node_sdk_smoke',run_name='__main__')"
release/full-windows-x64-nvidia/python/python.exe -I -B -c "import sys,os,runpy; sys.path.insert(0,os.getcwd()); runpy.run_module('tests.node_sdk_smoke',run_name='__main__')"
```

本机一次对照使用 Python 3.12.13 和作者 SDK 1.1.0，两种节点各预热 50 次，随后各运行 1000 次。每次都检查结果为 `{"result":{"mm":42}}`。表中单位为微秒，计时范围为同步处理器调用，包含 SDK 边界校验，排除初次装载和工作流排队。

| 环境 | 直接调用中位数 | 直接调用 P95 | 跨包调用中位数 | 跨包调用 P95 |
| --- | ---: | ---: | ---: | ---: |
| Windows x64 CPU 发行解释器 | 174.00 | 225.40 | 313.25 | 486.00 |
| Windows x64 NVIDIA 发行解释器 | 144.45 | 276.10 | 246.80 | 384.60 |
| Windows x64 amvision 开发环境 | 125.55 | 208.00 | 215.80 | 382.10 |

这组数据只验证小型 JSON 和纯 Python 算法，未验证重新装配的完整发行物、GPU 推理、设备、Linux、并发压力或工位节拍。耗时随机器负载变化，未设通过阈值。
