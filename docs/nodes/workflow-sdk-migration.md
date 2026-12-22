# 工作流与节点 SDK 迁移

E2 面向本机已安装并启用的节点包。项目中的模板、应用草稿、不可变发布和运行实例分别核对。源码中的节点包版本不能代替安装库的执行身份。迁移工具只在维护时运行，Worker 不解释旧节点格式。

## 只读盘点

开发环境从仓库根目录运行，发行环境使用同目录 Python 和对应配置。命令依赖现有数据库、项目文件和受管安装库。无需前端构建、网络下载或连接相机。

```powershell
conda activate amvision
python -m backend.maintenance.main migrate-workflow-sdk --output json
```

- `packages`、`generation` 和 `unavailable` 表示本次检查的目录。中途切换节点包会中止检查。项目后台服务只列身份和状态。
- `items` 逐项给出模板、草稿、发布版本和候选指纹。检查节点归属、传递依赖、代码和环境摘要、配置、端口类型、必填连线、应用绑定、展示配置及计量资源。未被应用引用的模板也在范围内。发布原件还要通过文件完整性和内容指纹检查。
- `runtimes` 记录实际与期望修订对应的版本、触发入口和活动调用数。判断下次启动看 `desired_version`，运行中同时核对 `active_version`。已停止实例的上次活动修订保留原值。真正切换前须重新读取工作台实时健康和触发状态。
- `valid` 和 `current` 表示通过静态复核。`edit` 表示草稿或模板需要以候选副本重新保存。`republish` 表示来源发布可按新身份生成新版。`review_contract` 表示存在需要下游核对的接口差异。`blocked` 表示候选无法通过校验。单项错误不会隐藏其他项目。检查报告中的逐项状态，命令执行成功不代表所有项都能启动。

只清理违反当前 schema 的可选空值。核心节点只处理已核实缺省语义的路径、ROI 索引和名称前缀。保留合法空值、零、false 和有效连线。已绑定输入端口的必填参数须有真实连线或模板输入。服务和模型节点通过 request 提供的动态值在执行时校验。旧显示 overlay 转为确定性 Presentation 边，已有不同来源则中止。

## 保存和发布

1. 备份原件、配置、发布 ID、制品、实例代数及入口启用状态。修改共享模板前逐份核对引用它的应用，在模板保存锁内复查源文件和候选后通过正式文档服务保存。静态检查无法确认外部设备、动态文件路径、模型服务器或具体部署的可用性。
2. 从指定发布原件生成候选。核对来源版本、变更字段、执行身份和结果后，使用同一候选指纹确认。发布时不合并同名草稿中的其他编辑。

```powershell
python -m backend.maintenance.main migrate-workflow-sdk --source-version-id $versionId --output json
python -m backend.maintenance.main migrate-workflow-sdk --source-version-id $versionId --expected-candidate $candidate --confirm-migration --output json
```

3. 命令只新增或复用相同内容的已发布版本。来源归档、指纹变化、无需发布、接口待复核时拒绝确认。接口变化需核实所有调用方，单独从已核对的最新草稿正常发布。以 `regions.v1` 为例，`items[].score` 可为数字或 null。无分数保持为空，不能当作 0。更新标注来源应重新读取当前修订，历史任务与试跑记录保留原身份。
4. 切换由管理员通过现有控制面执行。仅停用原先启用的入口，确认无在途请求、Worker 已停止和资源已释放。按实例代数选版。原本运行的实例先启动并核对活动修订和实时健康，再恢复原入口。原本停止的实例只选版。禁止重放请求和未决拍摄。
5. 失败时先核对实际状态和修订，再按同一流程恢复已验证的配套制品与发布。不得覆盖历史发布或在依赖不匹配时强制启动。草稿恢复使用已备份的原件，另行确认没有后续编辑。

## 离线复测

```powershell
python -m pytest -q tests/test_e2_workflow_examples.py tests/test_workflow_sdk_migration.py tests/test_workflow_sdk_review.py tests/test_image_presentation.py tests/test_node_pack_workflow_execution.py tests/e2_workflow_comparison.py
```

样例检查覆盖仓库工作流、API 和 Postman。隔离库测试验证真实安装、跨包升级、拒绝过期指纹、从发布原件重发、重复确认、Worker 执行和回滚。图像对照使用相同算法、不同包版本的 OpenCV 和二维连接器，比较 PNG 像素、测量判定和原尺寸预览。算法主动改变的测试单独校验预期输出。上述结果不代表真实相机、现场模型精度或工位节拍验收。
