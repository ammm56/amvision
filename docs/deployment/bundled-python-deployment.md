# 同目录 Python 部署与发布方案

## 文档目的

本文档用于把“发布阶段使用项目同目录 Python 运行时”的约束落实为可执行部署方案，覆盖发布包结构、安装步骤、升级回滚和验证方式。

本文档不依赖目标机器预装系统 Python，也不假设现场额外具备 conda 环境。

## 适用范围

- standalone、workstation、edge 三类发布形态
- 同目录 Python 运行时的目录布局和启动约定
- 发布包安装、升级、回滚和排障流程
- 需要单独交付的系统依赖边界

## 发布包交付要求

每个发布包至少应包含以下内容：

- python：同目录 Python 解释器与依赖
- app：后端服务和 worker 代码
- frontend：工作台静态资源，无界面装配时省略
- custom_nodes：参考源码，实际启用目录由受管安装库决定
- config：默认配置模板与环境配置文件
- data：本地对象存储、缓存或运行期数据目录
- logs：服务与 worker 日志目录
- manifests：版本、兼容性、依赖和构建信息
- launchers：启动、停止、健康检查、版本显示和回滚辅助脚本

## 目标机前置条件

- 满足目标操作系统版本要求
- 若使用 GPU 或特定推理后端，已安装对应驱动或厂商运行时
- 具备所需端口、文件权限和磁盘空间
- 如需对接外部系统，已准备相应网络或证书条件

## 安装流程

### 1. 解压或放置发布包

- 将完整发布包放到目标目录
- 确保数据目录、安装库、临时目录和日志目录可写。节点包变更无需修改应用程序文件。

### 2. 初始化配置

- 复制默认配置模板为现场配置文件
- 配置数据库路径、对象存储路径、端口、外部系统端点和节点包启用项
- 如果采用 side-by-side 升级策略，应确保 config 与 data 可独立保留

### 3. 执行环境检查

- 运行维护脚本或等价入口检查 bundled Python 是否可启动
- 检查 runtime manifest、custom_nodes 目录和必要依赖是否完整
- 检查 GPU、ZeroMQ、本地端口和目录权限是否满足要求

当前 `assemble-release` 的 bundled Python 处理规则如下：

- 后端、启动脚本、节点、SDK 或 cuDNN 变化时，按[生产环境说明](production-environment.md#2-组装发行目录)完整装配。
- 不维护 `runtime-cache/`，也不自动准备大体量 Python 环境；Windows x64 CPU/NVIDIA 和 Ubuntu x64 CPU 环境由构建人员准备到各自发布目录的 `python/`。必须包含标准库与全部依赖，不接受依赖系统 Python 的 venv。
- 首次装配前手动放好 `python/`，Windows 入口为 `python/python.exe`，Ubuntu 为 `python/bin/python3`。目标目录为空或仅含 `python/` 时无需 `--force`，装配器原地保留该目录。未预放时创建空目录。目标平台步骤见 [CPU 离线发行](cpu-offline-release.md)。
- 如果覆盖已有发布目录，组装阶段会先把旧的 `python/` 目录临时移动到旁路目录，完成发布目录重建后再移动回来。
- 如果 release 组装失败，暂存的 `python/` 目录会恢复回发布目录，避免失败时丢失原有运行时。
- `assemble-release` 不接受 Python 来源目录，也不会复制或重建 Python 环境。
- Windows 依赖更新后，停止使用发行目录的所有进程，备份旧 `python/`，再把验证过的 Conda 环境内容手动复制到空的 `python/`。CPU 选择 `amvision_cpu`，NVIDIA 选择 `amvision`。禁止覆盖合并新旧环境。复制后按[生产环境说明](production-environment.md#3-准备-bundled-python)复核。
- 如果当前发布目录原本没有可执行的 Python，组装阶段会在 release manifest 中把 bundled Python 状态标记为 `placeholder-empty`；只有检测到 Windows `python/python.exe` 或 Linux `python/bin/python[3]` 才会标记为已包含。
- full 启动器强制要求目标平台的随包 Python；缺失时直接失败，不回退到系统 Python 或当前 conda 环境。发行子进程清除外部 `PYTHONHOME`、`PYTHONUSERBASE` 和 `PYTHONPATH`，仅加入本包代码目录。
- full Supervisor 启动常驻子进程前会删除父终端继承的 `CONDA_*`、`_CE_CONDA` 和 `_CE_M` 标记，避免同目录 Python 在诊断或子进程中被误认为外部 conda 环境；不会删除正常的 PATH、GPU 或本地运行时配置。

### 4. 启动 backend-service

- 通过发布包自带启动器启动服务进程
- 启动器必须显式调用同目录 Python，而不是依赖 PATH 中的解释器
- 启动后检查健康接口、日志输出和静态资源访问

### 5. 启动 worker

- 按部署形态启动训练、推理、转换或流程 worker
- 验证 worker 能成功连接 QueueBackend、读取节点目录和写回状态

### 6. 执行冒烟验证

- 打开浏览器前端界面并确认基础页面可访问
- 调用 REST 健康检查与版本接口
- 建立 WebSocket 订阅并确认状态事件可达
- 提交一个最小任务，确认任务能排队、执行并写回结果

## 形态差异说明

### standalone

- 默认在单机内同时部署服务、worker、前端资源和本地数据目录
- 可启用本地 ZeroMQ 提供内部 IPC
- 适合功能完整但单机运行的现场环境

### workstation

- 强调工作站界面、局域网接入和外部系统协作
- 可按现场需要附带协议节点包、模块连接节点包或硬件桥接节点包
- 应重点验证端口开放、前端可用性和集成端点回调路径

### edge

- 强调最小依赖集和资源约束
- 使用 `assemble-release --no-frontend` 跳过工作台构建和复制，不与桌面启动器组合。该选项沿用所选 profile 的后端及 Python 依赖。
- 只安装需要的后端节点包。工作台与无界面端的装配、安装和故障复测见[节点包发行验证](../nodes/node-pack-release.md)。
- 应重点验证运行时体积、内存占用和厂商运行时兼容性

## 升级流程

### 推荐策略

- 使用版本目录并行存放新旧发布包
- 将 config、data、logs 尽量独立于应用版本目录
- 通过切换启动器或服务指向的新版本目录完成升级

### 升级步骤

1. 备份当前 config、data 和关键日志
2. 解压新版本到独立目录
3. 执行环境检查与兼容性检查
4. 必要时执行数据库迁移或节点包兼容性校验
5. 启动新版本服务和 worker
6. 完成冒烟验证后再切换正式流量或现场入口

## 回滚流程

1. 停止当前版本服务与 worker
2. 切回上一个完整版本目录
3. 恢复与该版本匹配的配置和节点包启用状态
4. 重新执行健康检查和最小任务验证

## 需要单独列明的系统依赖

- GPU 驱动
- 厂商推理运行时
- 操作系统级通信依赖
- 客户现场网络、证书和权限配置

## 安装后验收清单

- bundled Python 路径正确且不依赖系统 Python
- 系统诊断中的 `bundled_python` 为 true，`conda_env` 和 `conda_prefix` 为空
- REST 健康检查正常
- WebSocket 事件订阅正常
- worker 能消费队列并回写状态
- custom_nodes 目录可扫描，节点包启停符合配置
- 前端静态资源可访问，基础页面正常
- 如启用 ZeroMQ，本地 IPC 信道正常

## 排障优先顺序

1. 先检查 bundled Python 是否被正确调用
2. 再检查配置文件、目录权限和依赖 manifest
3. 再检查队列连接、节点包兼容性和状态回写链路
4. 最后检查外部系统、GPU 或厂商运行时等环境问题

## 推荐后续文档

- [docs/architecture/platform/runtime-packaging.md](../architecture/platform/runtime-packaging.md)
- [docs/api/communication-contracts.md](../api/communication-contracts.md)
- [docs/architecture/platform/backend-service.md](../architecture/platform/backend-service.md)
