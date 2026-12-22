# F 阶段节点包发行验证

**F 阶段按本轮无硬件范围收尾。** 发行 profile 决定操作系统、架构和加速器。部署形态决定界面、运行方式和数据位置。本次采用 `full-windows-x64-cpu`，三份程序和解释器独立装配。其他发行环境、物理设备及工位长测待条件具备后单独安排。下列命令用于复现本轮验证。平台的其余工作见[遗留问题与实施顺序](node-pack-progress.md#遗留问题与实施顺序)。

| 形态 | 程序和运行方式 | 验证重点 |
| --- | --- | --- |
| standalone | 发行根目录下的工作台与本地数据 | 默认安装库位于 `data/node-packs`，重启后从原代次恢复 |
| workstation | 工作台、外置数据区 | 从对象存储路径推导持久安装库，读取界面目录和脚本、样式，停用后撤销 |
| edge | `--no-frontend` 装配，外置数据区 | 无工作台静态目录，联合包只选择 backend，保留远程管理和执行所需的后端 |

## 本轮无硬件结果

使用 Windows x64 CPU、随包 Python 3.12.13、后端 0.1.10 和作者 SDK 1.2.0。两套带界面的发行物沿用已构建的工作台静态资源。E1 的 14 份 ZIP 经原件清单核对，`SHA256SUMS.txt` 摘要为 `e938e6371e238d2a78863723180e19637ab7d31d30cd4d43c9a63740728e497b`。

| 形态 | 完整生命周期 | 代表节点执行 | 成功回执 | 受检文件数 | 变更前后程序文件清单 SHA-256 |
| --- | ---: | ---: | ---: | ---: | --- |
| standalone | 13/13 | 39 | 80 | 7,229 | `3730644a7d474c25cc5d8543144ce6951f9d2b339c072aec6f33cac451ddb981` |
| workstation | 13/13 | 39 | 80 | 7,229 | `384a15de9361299c49097c293aca27f4bc13a7db6ab254bd19425aafbfae077d` |
| edge | 13/13 | 39 | 80 | 6,825 | `dafad52993b670d550c9c928bad3e78ce3b572247c289d652a10a27316cbb849` |

每种形态各有 14 次安装、14 次卸载，启用、升级、回滚和禁用各 13 次。多出的一对安装和卸载用于连接器依赖的 OpenCV。每套记录代次 1 至 80 连续，40 次候选注册通过。中断恢复只确认一次已提交安装，最终冷启动无可选版本。清单按各自目录内的相对路径和文件摘要计算，包含预编译文件，仅用于核对同一份装配前后是否变化。

三套均通过正式布局检查及独立 Worker 验证。两套带工作台的发行物核对了连接器、海康、三维计量的界面目录和静态资源。edge 未交付工作台，三个联合包均仅安装后端。未做浏览器渲染、桌面启动器、干净客户机、Ubuntu 或 NVIDIA 实机验证。代表节点测试不覆盖每个节点、实际模型精度或物理设备性能。

## 交付准备

1. 按[同目录 Python 部署](../deployment/bundled-python-deployment.md)准备独立的 64 位 Python。客户机不要求系统 Python、Conda、Node 或 CDN。硬件驱动、GPU 运行时和模型资产按工位另行确认。
2. 使用新目录装配。操作前核对输出根，禁止对有现场数据的目录强制重建。程序升级可并排装配两个版本，保留外置数据目录。同机的管理进程与执行进程必须指向同一个绝对安装根。未显式指定 `custom_nodes.installation_root` 时取对象存储根的父目录下的 `node-packs`。发行根的 `custom_nodes` 为参考源码，不能代替安装库。
3. Windows CPU 构建机可用以下命令。预先将三份 Python 分别放到各自 `full-windows-x64-cpu/python`。前两个形态共用同一套工作台静态资源，正式 CLI 在装配时构建。节点包安装、更新或卸载均不重新构建工作台。

```powershell
conda activate amvision
python -m backend.maintenance.main assemble-release --profile-id full-windows-x64-cpu --release-root .tmp/f-matrix/standalone
python -m backend.maintenance.main assemble-release --profile-id full-windows-x64-cpu --release-root .tmp/f-matrix/workstation
python -m backend.maintenance.main assemble-release --profile-id full-windows-x64-cpu --release-root .tmp/f-matrix/edge --no-frontend
```

`--no-frontend` 将发行清单的 `artifacts.include_frontend` 设为 false，跳过前端构建和复制。与桌面启动器发布目录互斥。此选项不裁剪模型依赖、Worker、API 或节点参考源码。无界面部署仍按所选平台准备完整运行时。

4. 从各发行目录运行 `python/python.exe -I -B launchers/maintenance/invoke_backend_maintenance.py validate-layout --output json`。检查退出码、`valid` 和运行时问题清单。缺失的宿主依赖由发行准备环节补齐，节点包不在运行中安装 Python 依赖。程序区允许只读，数据、日志和现场指定的临时目录需可写。

在将程序区设为只读之前，可从各发行根目录运行 `python/python.exe -I -m compileall -q app/backend app/amvar_node_sdk`。本轮复测使用该方式预编译宿主，降低重复启动候选进程的源码编译开销。缓存必须来自当前解释器和本次源码。节点包独立升级无需重新编译宿主。字节码维护见[维护命令](../deployment/backend-maintenance.md)。

Windows 的 WMI 查询有时返回空架构，精简环境也可能没有处理器环境变量。布局校验、包兼容性和发布执行身份共用[架构识别](../../backend/host_architecture.py)。系统值为空时依据 Windows 解释器构建目标识别 AMD64 和 ARM64，无法确定时拒绝生成节点包执行身份。曾以空架构发布的版本需要按当前环境复核并重新发布。

## 宿主和包级依赖

平台 `validate-layout` 核对当前 profile 的基础依赖。每个包的 `compatibility` 和 `imports` 还要逐项验证。本次 CPU 环境准备时补入平台要求的 `timm 1.0.31`。仅准备 CPU 基线时，三套环境均拒绝启用缺少 `bitsandbytes==0.51.0` 的 LocateAnything 0.1.10。完整验证在新的随包 Python 中预置了这项[包级依赖](../../custom_nodes/locateanything_nodes/requirements.txt)。其他工位按实际使用的包选择依赖。禁止在生产运行期间改写解释器或自动联网安装。

验收探针会在首次写安装记录前核对全套原件的宿主依赖。依赖冲突先处理发行环境，再用新目录验证。离线安装库不会接收构建机的 Python 环境、模型权重或工作流数据。

## 隔离复测

[验收脚本](../../tests/node_pack_f_release.py)仅接受仓库 `.tmp` 下新装配的 Windows CPU 测试目录。输入是 [E1 离线包](node-pack-progress.md) 的 ZIP 和 `SHA256SUMS.txt`，可用 `--archives` 指定目录。矩阵脚本使用 pytest 的测试替身，测试用随包 Python 需可导入 pytest。实际产品运行不依赖 pytest。测试形态各自执行一次，避免和训练或其他压力测试抢占资源。

```powershell
conda activate amvision
foreach ($role in 'standalone','workstation','edge') {
    python -B -m tests.node_pack_f_release .tmp/f-matrix $role
    if ($LASTEXITCODE -ne 0) { throw "节点包验收失败 $role" }
    python -B -m tests.node_pack_f_release .tmp/f-matrix $role --worker-only
    if ($LASTEXITCODE -ne 0) { throw "Worker 验收失败 $role" }
}
python -B -m tests.node_pack_f_handoff .tmp/f-matrix
if ($LASTEXITCODE -ne 0) { throw "跨目录接管验收失败" }
```

- [发行探针](../../tests/node_pack_f_probe.py)从夹具目录启动随包解释器，使用 `-I -B` 和最小 PATH。程序文件设置只读属性，前后核对 `app`、`config`、`custom_nodes`、`frontend`、`launchers`、`manifests` 的相对文件名和 SHA-256。该检查不等于只读磁盘或 Windows ACL 测试。
- 13 个包依次冷安装、启用、执行、升级、执行、回滚、执行、禁用、卸载。使用 SDK 生成临时补丁版并保留算法，联合包重新绑定新后端摘要。检查节点和包版本、加载来源、代表性结果和停用后的可见性。连接器另装 OpenCV 依赖。硬件、网络对端及模型预测使用替身，图像运算、SQLite 写入和点云文件走本地真实实现。
- 安装指针提交后强制退出测试子进程。重启检查回执、代次及日志清理，卸载后再次冷启动。原件与审计历史可保留，已卸载版本不可选。[故障单测](../../tests/test_node_pack_release_recovery.py)另覆盖回执写完后退出、冲突和截断日志、历史版本损坏。出现不一致时停止写入并保留证据，不重放安装和业务调用。
- [Worker 探针](../../tests/node_pack_f_worker.py)另用隔离数据库，从管理 API 导入 Hello 包，保存、发布并调用工作流，核对独立 Worker PID 和输出，停止后禁用包，确认旧发布无法启动再卸载。通过进程内 HTTP 测试客户端验证服务路径，不在现场端口监听。
- [外置库接管](../../tests/node_pack_f_handoff.py)让三套程序先后使用同一份新建的外置安装库。edge 安装 OpenCV 和连接器后端，standalone 导入独立的连接器界面 ZIP 并升级样式，workstation 回滚、停用、启用并卸载界面，最后在 edge 执行连接器节点并卸载两个后端。实测 10 次变更，界面变更期间两个后端的摘要均未改变。此项使用同一宿主版本的不同发行目录，不涵盖宿主大版本间的数据迁移。

## 升级与恢复

先预检离线包和影响范围，运行实例停止并确认释放后由管理员整机切换。已发布应用遵循[执行身份复核](workflow-sdk-migration.md)。回滚需要原件、正确的依赖组合和匹配的应用发布。启动前复核已选版本和实际加载指纹，原先停用的触发入口保持停用。回执丢失时先使用原操作 ID 查询状态，禁止为同一未决操作自动生成新请求。

候选注册超时或失败时保留当前版本，检查变更回执和生效代次。首次在高后台负载下运行时，standalone 的数据库升级和另外两种形态的连接器回滚触发 60 秒超时，三次均保持原生效代次。静态准入现在按顶层模块确认分发归属，保留多提供者检查和文件摘要核验。小文件仅对内容、相对路径和导入授权完全相同的成功解析结果做限量复用。高负载下仍可能明确拒绝变更，维护窗口需留出计算和磁盘余量。
