# 前端产品与界面设计

工作台使用 Vue 3、TypeScript 和 Vite，面向工控机和桌面工作站。页面应优先保证图像可读、操作可达、状态可解释，离线运行时不依赖外部字体或 CDN。

## 设计与实现入口

| 范围 | 参考 |
| --- | --- |
| 全局导航、主题和组件 | [导航与页面](navigation-and-page-plan.md) · [设计系统](design-system.md) · [页面规格](page-specifications.md) |
| 标注 | [作业和编辑器](annotation-pages-design.md) · [自动标注](auto-annotation-design.md) · [实现进度](annotation-implementation-progress.md) |
| 数据集、模型与部署 | [数据集](dataset-pages-design.md) · [模型](model-pages-design.md) · [部署](deployment-pages-design.md) |
| 工作流 | [编辑器架构](../../architecture/workflows/editor.md) · [导入导出](workflow-document-import-export.md) · [版本管理](workflow-version-history.md) · [节点复制](workflow-node-copy-paste.md) |
| 权限与系统配置 | [设置页面](settings-pages-design.md) · [用户和权限](../../development/user-access.md) |
| 前端开发 | [Web UI 架构](../../architecture/frontend/overview.md) · [工程结构](../../architecture/frontend/structure.md) |

## 核对规则

- 用当前 Vue Router、组件、服务端契约和浏览器操作结果核对功能。原型、规划、提示词和设计图用于说明设计意图。
- 在 1024×768、1280×720、1366×768、1440×900、1920×1080 核对亮暗主题、长文件名、表格与分页。页面避免横向溢出，画布和缩略图可在自身区域内平移。
- 大图编辑要区分预览、未保存草稿与已保存结果。失败时保留有效输入，提供原因与可执行的恢复操作。
- 本地生成的图片与清单位于被 Git 忽略的 `generated/`。仓库阅读和开发以可追溯的文字规范、源代码和测试为依据。
