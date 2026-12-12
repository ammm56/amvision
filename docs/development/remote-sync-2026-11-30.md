# 2026-11-30 远程更新与合并验证

## 更新范围

- 本地 `main` 从 `84f4c1a4` 快进到 `248e3adc`，合入 `origin/main` 的 39 个提交，无分叉和文本冲突。
- 远程范围涉及 548 个文件，包含数据集、模型、部署与推理工作台、批量推理、Workflow App 运行配置和执行记录等更新。
- 合并前工作区干净。本轮不修改业务数据库、原始点云或日常 App，不启停日常服务。
- 点云上传暂存、运行 mmap 和显示缓存保持现有实现；5 GB 点云方案不在本轮实施范围。

## 本地修正

1. 数据库迁移回归仍以 `1c92ab5f486e` 为最新版本，而远程已增加推理记录和批次迁移 `4e8b2c1a9f03`。更新测试目标，并显式保留前后两段迁移链断言。
2. 转换参数回归仍要求拒绝 OpenVINO INT8，与远程新实现不符。补充 INT8 正向断言，非法值拒绝用 FP64 覆盖；不改变转换实现或校验规则。

## 开发依赖

远程在 `requirements.txt` 和 `requirements_cpu.txt` 新增 `nncf>=3.4,<4`。本轮在现有 `amvision` conda 环境补齐 NNCF 3.4.0 及其缺少的依赖；未替换 PyTorch、NumPy、OpenVINO 或受控 Open3D。`pip check` 通过，NNCF 与 OpenVINO 导入成功。

前端清单和锁文件在本次远程范围内未变更，未重新安装前端依赖。

## Windows 验证

| 检查 | 结果 |
| --- | --- |
| 前端类型检查与生产构建 | 通过；保留 Vite 大分包体积提示，不影响构建完成 |
| 全量前端测试，限制 4 个测试 worker | 1485 通过、2 跳过、0 失败 |
| 后端最终组合回归 | 76 通过、2 跳过、0 失败 |
| 本轮两份测试文件 Ruff | 通过 |
| 合并范围及工作区 `git diff --check` | 通过 |
| Python 依赖完整性 | 通过 |

后端组合覆盖：新库与既有版本迁移、Preview 进程池清理、推理记录与批次 API、Workflow 运行配置与执行记录 API、模型提交回执、服务诊断、TensorRT INT8 数值校验、转换产物校验、共享转换参数及 Pose 评估策略。两项跳过属于 Linux 专用清理/信号场景。

首次前端全量测试与构建和后端测试同时运行时，两项生命周期用例超时；单文件 39 项通过，限制测试 worker 后全量通过，未放宽测试超时。

接口组合早期有一次退出阶段的 DeploymentRuntimeReconciler 停止超时，业务断言已通过；合并阶段的最终组合未复现。后续定向复现已确认属于测试替身装配不一致，具体证据与修正见下节，不能再归因于未经证实的资源竞争。

受限执行环境的 Windows asyncio 回环连接曾阻塞 TestClient 初始化；后续 API 验证在允许本机回环通信的执行环境进行，仍仅使用隔离临时数据库。

## 协调线程停止超时的定向核查

### 根因与复现

批量推理测试将 `application.state` 的 detection supervisor 替换成 Fake，但 `BackendServiceRuntime`、`DeploymentRuntimeReconciler.bindings_by_task_type` 和 Workflow 上下文仍引用启动装配时的真实 supervisor。API 把 Fake 标记为运行中并持久化 `desired_state=running`，真实协调器随后发现自己的 supervisor 没有进程，因而发起真实模型恢复。测试权重只是占位文件，并非可运行模型。

定向复现仅让原用例等到协调器开始恢复，没有延长停止超时、阻塞模型响应或注入模拟的停止异常。Windows 实际创建了测试部署进程，并取得停止失败时的线程栈：

```text
DeploymentRuntimeReconciler._run_loop
  -> reconcile_once -> _reconcile_running_state
  -> DeploymentProcessSupervisor.start_deployment
  -> _warm_process_until_ready -> _send_request
  -> pending.event.wait
```

此时协调线程正在等待真实子进程的 warmup 响应，超过原有停止等待 `max(1.0, reconcile_interval_seconds * 2)`（默认 4 秒）。并非数据库锁，也不是单凭测试总耗时推断的故障。测试是否恰好覆盖到后台协调轮次，解释了之前同一用例偶尔通过、偶尔退出超时。

### 修正与停止边界

- 在既有 `tests/yolox_test_support.py` 内增加模型操作绑定辅助函数，复用已有 Fake，保留装配时共享的真实 supervisor 对象；API、协调器、Workflow 和生命周期使用同一个对象。只替换模型操作方法，调用记录共享同一列表。
- 两个批量推理测试和既有 YOLO API 测试工厂统一采用该方式，未禁用协调线程，也未放宽任何超时。
- 新增 sync/async API 回归，等待真实协调线程完成状态回写，核对 API/协调器/Workflow 身份一致、不误启动真实模型、不虚增恢复次数、停止确认后恢复，以及 supervisor/dispatcher 退出。
- 新增 sync/async 在途预热回归，沿真实协调逻辑验证：停止超时保留线程；禁止重复启动；迟到预热成功不能回写就绪状态或启动 async dispatcher；线程退出后仍须确认停止，再允许恢复。
- 原有上层停止回归继续验证协调器停止失败时不关闭依赖、不可重新启动、再次停止成功后才释放资源。

生产装配本来就共享 supervisor，不存在上述测试替身分裂。本轮没有发现由这次合并引入的生产停止/恢复逻辑回归，因此未修改生产代码。真实部署如仍有超出停止门禁的在途预热，仍会明确报停止超时并保留依赖，而不是保证第一次停止立即成功；这是既有安全边界，不能改成忽略错误或提前释放资源。

本轮验证仅限 Windows 定向复现、受影响 API 与生命周期回归；未重跑 WSL、性能、长稳或真实模型精度测试。临时模型进程和 Broker 均属于测试自身，不操作日常服务。

最终候选的组合回归 **64 项全部通过**，用时 139.09 秒，包含 `test_api_deployment_binding`、`test_inference_records_and_batches_api`、`test_deployment_runtime_reconciler`、`test_background_lifecycle_boundaries`、`test_backend_service_shutdown` 以及共用辅助代码的 detection deployment、YOLOX inference、validation session API 测试。本轮四份变更测试文件 Ruff 与 `git diff --check` 均通过。

## 边界与后续

- 本轮不是 548 个文件的逐行全量审计，也不是完整模型训练、转换和部署实机认证。
- 未重跑 WSL、GPU 转换、性能、长稳、极限点云容量或离线发行验收。
- 业务数据库未执行人工迁移；正式启动仍使用项目既有迁移与启动流程。
- 本轮测试进程退出后清理 `.tmp/remote-sync` 和本轮 pytest 缓存，不保留临时数据库、日志或报告作为交付资产。
- 后续协调线程核查完成后清理 `.tmp/reconciler-audit`（含临时诊断脚本、隔离数据库和 XML）及本轮 pytest 缓存。
- 合并后的测试修正、协调线程核查回归及本文档属于本地新增修改，不包含在远程提交 `248e3adc` 中。
