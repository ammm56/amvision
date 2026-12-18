# 许可、来源与贡献

[英文原文](../../LICENSE) · [中文参考译文](../../LICENSE.zh-CN) · [声明与教学授权](../../NOTICE) · [商业授权协议](../../COMMERCIAL_LICENSE.md) · [版本与权属核对](provenance.md)

## 使用许可

- **公开许可**采用 [PolyForm Noncommercial License 1.0.0](../../LICENSE)，SPDX 标识为 `PolyForm-Noncommercial-1.0.0`。个人学习、非商业研究等非商业用途免费。慈善组织、教育机构、公共研究机构等另适用原文列明的机构条款。
- **教育教学免费**。amvar 通过 [NOTICE](../../NOTICE) 向所有个人和机构提供额外教学授权。
- **商业授权**适用于以上许可未覆盖的商业使用。使用前须付费并取得 [amvar](https://www.amvar.io) 授权。除非另有约定，一台设备一份授权。
- 官网订单记录、发票、授权记录、在线账户记录、书面协议等，任一能证明对应授权的凭证均可。
- **修改与分发**按适用许可执行。按 PolyForm 分发时，须向接收人提供许可正文或原文网址，并传递 `NOTICE` 中以 `Required Notice:` 开头的声明。
- 以所用版本附带的许可为准。历史版本已合法取得的权利不受影响。PolyForm [官方版本](https://github.com/polyformproject/polyform-licenses/blob/1.0.0/PolyForm-Noncommercial-1.0.0.md)和 [SPDX 收录信息](https://spdx.org/licenses/PolyForm-Noncommercial-1.0.0.html)可供核对。

## 随项目保留的第三方材料

| 材料 | 声明及许可原文 |
| --- | --- |
| RF-DETR Core 及相关上游代码 | [修改与来源说明](rfdetr-core-notices.md) · [Apache License 2.0](../../backend/service/application/models/rfdetr_core/LICENSE) |
| Anomalib Core 及相关上游代码 | [修改与来源说明](anomalib-core-notices.md) · [Apache License 2.0](../../backend/service/application/models/anomalib_core/LICENSE) · [第三方声明](../../backend/service/application/models/anomalib_core/third-party-programs.txt) · [INP-Former MIT](../../backend/service/application/models/anomalib_core/models/image/inp_former/LICENSE) · [FoundAD MIT](../../backend/service/application/models/anomalib_core/models/image/foundad/LICENSE) · [AnomalyVFM MIT](../../backend/service/application/models/anomalib_core/models/image/anomalyvfm/LICENSE) |
| LiteGraph | [MIT](../../frontend/web-ui/src/lib/litegraph/LICENSE) |
| Noto Sans SC | [SIL Open Font License 1.1](../../frontend/web-ui/public/licenses/Noto-Sans-SC-OFL.txt) |
| pypcd4 补丁 | [版权](../../runtimes/python_patches/pypcd4/COPYRIGHT.txt) · [BSD 3-Clause](../../runtimes/python_patches/pypcd4/LICENSE.txt) |
| trimesh 补丁 | [MIT](../../runtimes/python_patches/trimesh/LICENSE.md) |

发行包在 `licenses/` 保留上表材料。表格仅列已随本仓库归档的声明。打包前还须按实际版本核对 Python 和前端依赖、厂商 SDK、运行时、可选节点、模型权重、数据集与示例图片的许可及分发条件。SDK 可安装与 SDK 可再分发应分别核实。

## 贡献与引用

- 反馈缺陷时优先提供最小复现步骤。不得上传无权公开的客户数据、点云、合同、账号、凭证或第三方源码。
- 提交代码或文档时说明作者、原创范围、上游地址与版本、许可、复制或修改位置和必要声明。涉及雇主、合作方或委托开发时，先确认有权提交并授权。
- 需要纳入商业发行的贡献，合并前须有覆盖修改、分发、再许可和商业使用的合法依据。依据不足时由贡献者及相关权利人另行书面确认。提交 Issue 或 Pull Request 本身不视为转让著作权。
- 上游声明及要求保留的文件头应随相应文件保留。参考目录 `projectsrc/` 不作为运行依赖，也不能据此推断复制或改作权。
