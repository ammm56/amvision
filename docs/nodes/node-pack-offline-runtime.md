# 宿主依赖、进程和离线交付设计

**实现前评审稿。** 实际交付格式及存储位置见[本机安装库](../api/node-pack-installation.md)。Python 库和原生运行库统一使用宿主提供的版本，冲突拒绝启用。包独立交付自身实现和已编译界面。进程用于控制资源、终止故障和回收状态。候选校验、后台服务、预览和生产 Worker 使用同一套受管依赖，不允许按包再装一套环境。

[F 阶段](node-pack-release.md)已在 Windows x64 CPU 的三种形态收尾。布局校验、单包依赖准入、厂商绑定核验和真机执行分别验证。装配仍读取三维计量包参考清单，海康外部绑定仍由宿主按包 ID 审核。具体差异与后续建议见[实施进度](node-pack-progress.md#遗留问题与实施顺序)。其他发行环境和实际硬件具备条件后另验，在线市场接入暂缓。

## 1. 宿主实际能提供什么

[兼容模型](../../backend/contracts/nodes/node_pack_manifest.py)已有 API、运行时、操作系统、架构、`pythonDistributions` 和 `platformPythonDistributions`。当前要求表达式限制直接 URL、额外选项和环境标记。建议保留显式条件，新增导入名、来源、必要能力与验证结果。声明用于筛选，启用必须核对目标环境。

- 开发态使用 `conda activate amvision` 后的当前解释器。发行态从同目录 Python 启动，不能依赖系统 Python、用户 site、外部 conda 或额外 Node 环境。[发行校验](../../backend/maintenance/release_runtime_validation.py)当前核对实际解释器、根路径、Python 3.12、64 位和 x64。项目的 Python 3.12+ 基线不能代替目标发行验证。
- 发行目标按已支持的 Windows x64 CPU、Windows x64 NVIDIA、Ubuntu x64 CPU 分列。Ubuntu NVIDIA 仍按预留处理。生成目录、预留 profile 或装配占位目录都不能证明环境可用。须由实际解释器执行布局和能力验证。发行变更从源码及装配工具生成，不手改 `release/`。
- 依赖清单由宿主发行和启动自检生成，包含目标 profile、解释器实现与 ABI、位数、发行包名、版本含本地构建后缀、导入模块与实际来源、运行库构建和必要符号、推理后端及自检结果。诊断显示受控来源标识，避免把本机绝对路径写进可移植锁。Python 兼容标签区分解释器、ABI 和平台。[PyPA 平台兼容标签](https://packaging.python.org/en/latest/specifications/platform-compatibility-tags/)
- 作者包可含自有 Python 业务代码和静态数据。不得夹带第三方 Python 依赖树、解释器、wheel、可执行安装器、动态库或运行安装脚本，禁止在线安装和修改宿主搜索路径来覆盖已有依赖。新库须由宿主维护者先完成验证和基线交付。虚拟环境通常不具备直接复制迁移的条件。[Python venv](https://docs.python.org/3.12/library/venv.html)
- UI 的编译产物与宿主 Python 环境分别管理。首版允许按[界面契约](node-pack-extension-contracts.md)在作者侧构建单文件 Vue 3 模块。工作台只开放经过版本协商的接口，不让包改写宿主依赖或在用户现场执行 npm。

### 本次开发机读数与迁移事项

下表来自开发环境分发元数据、现有清单与源码静态核对，未加载模型、驱动或硬件。读数不代表发行保底版本，也不代表所有模块可导入。

| 能力 | 本机环境或现有声明 | 需要验证 |
| --- | --- | --- |
| 基础图像与数值 | Windows AMD64，Python 3.12.13。NumPy 2.5.5、opencv-python 5.1.0.95、Pillow 13.0.0、SciPy 1.18.1、zxing-cpp 3.2.2 | 将发行名与 `cv2`、`PIL`、`zxingcpp` 等导入名分别记录。检查相同导入名来自多个分发、缺少编解码器和像素格式差异 |
| 三维计量 | [现有包](../../custom_nodes/metrology3d_nodes/manifest.json)固定 trimesh 5.1.1+amvision.2、pypcd4 1.5.1+amvision.2，Windows 使用 open3d、Linux 使用 open3d-cpu 0.20.0+amvision.1 | [计量装配](../../backend/maintenance/metrology_release.py)当前读取包要求。迁移时把受控构建、来源及几何自检纳入宿主能力。空包目录构建时不能读取节点包源码补依赖 |
| 模型与量化 | torch 2.12.1+cu130、torchvision 0.27.1+cu130、transformers 5.27.1、safetensors 0.8.0、bitsandbytes 0.51.0 | [LocateAnything 节点包](../../custom_nodes/locateanything_nodes/README.md)直接读取分片权重，安装时按清单核对依赖版本。CPU BF16 和 CUDA NF4 应分别验证预热及单图推理 |
| 网络与数据库 | 同时查到 httpx 0.29.0 和 httpx2 2.18.1，SQLAlchemy 2.1.10 | [HTTP 节点](../../custom_nodes/http_nodes/categories/request/backend/runtime/http_client.py)导入 httpx，[根清单](../../requirements.txt)直接列出 httpx2。需验证所用模块的实际提供者。数据库连接按选择的后端核对驱动，不授予平台数据库访问权 |
| 加速器 | GPU 驱动、CUDA、cuDNN 与 TensorRT 按[平台运行时要求](../architecture/models/deployment-runtime.md)管理 | TensorRT wheel、DLL 和工具版本匹配。未要求 GPU 的包不应被无关驱动缺失阻断。指定设备与精度失败时不得自动换后端 |
| 外部设备 | [MVS 绑定](../../custom_nodes/hikrobot_mvs_nodes/backend/mvs.py)目前按 Windows x64 查找 MvImport、DLL、模块来源、句柄及所需符号 | MVS 作为受管的现场预置依赖，验证器与适配逻辑在包内。清单只声明通用外部依赖要求。平台不硬编码厂商目录、相机参数或连接策略 |

## 2. 隔离与拒绝策略

1. **静态校验。** 在导入 Python 之前核对来源、版本、摘要、入口、导出表、依赖闭包和授权范围。普通归档不运行包代码。缺必需库可保存结构完整的候选，不能激活。损坏、冒用和不合法结构拒收。
2. **解析环境。** 取基础要求、操作系统要求和已选功能要求的交集，对照当前宿主清单。每项返回要求、实际值、引入路径、适用功能及处置方式。包 A 要求某库低于 5，包 B 要求至少 5，即使两包在不同项目或进程中也不能通过。先由作者或宿主解决版本约束。
3. **按层探测。** 文件和分发元数据核对、受控进程导入与无副作用自检、工位连接检查分开。静态检查不加载 DLL。候选验证不连接生产设备、不占生产端口、不加载生产模型。缺 SDK 与相机当前离线分别报错。无硬件模拟只能证明模拟契约，不能放宽真机要求。
4. **进程边界。** 使用宿主解释器、明确工作目录与模块映射，移除环境注入和非授权搜索路径。受管进程按归属登记、限时、限并发、捕获崩溃与清理证据。包目录只读，缓存、日志和设置按包与实例分开。进程间不得共享活动会话对象。独立解释器进程可控制生命周期，不能据此宣称隔离了恶意 Python。[Python 多进程启动](https://docs.python.org/3.12/library/multiprocessing.html)
5. **原生库核验。** Windows 必须考虑已加载同名模块和依赖库的解析顺序。只在指定进程内短时开放经核验的目录，核验真实来源与必要符号，来源不确定或已有冲突就拒绝。禁止从包提供的任意绝对路径加载。替换受影响进程有助于清理旧句柄，不能用来容许不同版本共存。[Python DLL 搜索接口](https://docs.python.org/3.12/library/os.html#os.add_dll_directory) [Windows DLL 搜索顺序](https://learn.microsoft.com/en-us/windows/win32/dlls/dynamic-link-library-search-order)
6. **生效与漂移。** 准备结果绑定宿主能力摘要、候选内容、选择和授权。切换时复核。服务重启、环境维护或受控清单改变后只重新检查受影响能力。启动前对比工作流所需子集，缓存命中不逐帧扫描。影响推理或执行的变化必须复核。现存运行中发现异常时按工位故障策略安全停止相关操作。

## 3. 一个节点包一个 ZIP

**本期保留单包导出和导入。** 在[现有管理入口](../../backend/service/api/rest/v1/routes/workflows/node_pack_admin.py)选中包和版本，下载一个 ZIP，目标机选文件导入。只交付这个包自己的内容。依赖的其他节点包单独导入。暂不把多个包、部署、模型或工作流一起打包，不增加外层集合或专用导出任务。

建议采用单层目录，与[制品字段示例](node-pack-extension-contracts.md)对应。完整包、只提供后端和只更新界面共用这一格式，省略未提供的部分。至少有一侧，所有内容同属一个发布者和包 ID。

```text
example.gauge.nodes.zip
  distribution.json
  backend/
    manifest.json
    nodes/
    payloads/
    实现文件
  ui/
    extension.json
    index.mjs
    index.css
```

1. `distribution.json` 记录身份和本次附带的部分。`backend/manifest.json` 列出后端文件、摘要、入口、能力、节点、超时与依赖。`ui/extension.json` 列出界面资源、摘要、宿主能力和后端要求。纯声明界面可无 JS 和 CSS。描述符不递归引用自身摘要，顶层记录两份描述符的摘要。完整原件摘要在本机登记。
2. 包只可使用清单内相对路径，不允许嵌套安装包、未声明可执行文件、任意外部脚本和安装钩子。检查路径穿越、标准化重名、大小写冲突、Windows 保留名、链接与重解析点。拒绝重复 JSON 键、同一身份不同内容、声明与实际字节不符。
3. 参考[现有管理器](../../backend/nodes/node_pack_lifecycle.py)的上限，ZIP 和单成员各 256 MiB，展开总量 1 GiB，20000 个文件，压缩比 200，成员路径长度 512。实际读取时累计字节和耗时，核对剩余磁盘，在受控暂存区展开。损坏、超限、取消或中断不替换现有版本。
4. `export_version` 现从当前或历史目录重新压缩。建议保留原始 ZIP，按发布记录直接下载，防止重新压缩改变市场原件。读文件前登记短期引用，导出期间卸载可撤销启用，回收等下载结束。无现场配置、凭据、日志、设备标识、授权或启动状态进入 ZIP。
5. 若界面单独更新，历史列表清楚显示每个原件提供的版本。例如，原完整包为后端 2.3.0 与 UI 1.4.1，后续 UI 1.4.2 单独发布。选择原完整包仍下载原文件。需要 1.4.2 时独立下载该更新。导入只更新所选部分，未选一侧保持原状，配对失败保持原生效状态。
6. 本地自研包允许管理员直接导入并启用。未来官方市场在同一 ZIP 中附官方发布证明，绑定清单和所有文件，接收方用本机可信材料验证。具体官方签发格式留市场阶段。不因网络离线改变来源或增加本地审批步骤。

## 4. 缺包、停用与目标机验收

以连接器依赖 OpenCV 为例。先导入连接器时，若提供者缺失，列表说明依赖 ID、需要的版本范围、能力和实际状态。原件可保留为未启用。单独导入并启用 OpenCV 后重新检查连接器，不能因补齐依赖自动执行之前失败的启用申请。导出连接器不会隐含带出 OpenCV。

- 已启用的反向依赖、服务、生产、预览与设备占用按整机检查。提供者升级与旧消费者冲突时要先准备兼容版本，在停止且确认释放后由管理员选择切换。多个已安装包的状态一致性与文件交付方式分别处理。
- 禁用撤销活动注册，卸载解除安装关系，历史记录保留可追溯性。缺包的图与历史结果仍可读。重新导入同一版本须重新核对目标环境和权限，不能恢复已明确停止的服务。
- 用两份干净的同目录发行环境断网验证完整包、仅后端、仅界面、缺依赖、同名冲突、CPU 请求 CUDA、厂商 SDK 缺失、导入中断、下载中卸载、回滚和不可写程序区。确认宿主程序及依赖文件未变，未调用 pip、npm 或网站。指标见[验收设计](node-pack-acceptance.md)。
