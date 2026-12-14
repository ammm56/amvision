# 标注实现与验收进度

2026-12-14 按 0.1.10 的页面、路由及预设接口核对。

## 工作台与编辑器

- 作业目录、创建向导、作业详情和编辑器共用四条路由。创建向导支持图片包、视频抽帧和已有数据集版本。
- 作业中心保留图片样本和数据集版本两个页签。支持追加、类别与规则、标注快照、训练集／验证集／测试集划分和发布。旧 `?tab=auto` 链接进入编辑器的自动模式。
- 编辑器顶部切换手动标注、交互式标注、自动标注。手动和交互模式左侧为图片队列，支持未标注、已标注和已跳过三态筛选。实例分割页面不提供转为语义分割入口。
- 交互模式右侧按任务和运行实例选择辅助方式。SAM3 点框仅用于交互。预览候选在采纳后计入草稿，保存后更新样本状态。
- 自动模式左侧选择部署模型或本地工作流。按作业类型、输入输出契约筛选工作流。中央大图叠加结果，底部缩略图切换图片，右侧显示对象与属性。

## 接口与持久化

样本状态包括 `unannotated`、`annotated`、`skipped`。标注来源由 `annotation_source` 记录，批次撤回恢复原来源，并跳过批次结束后人工修改的样本。

主要操作沿用下列接口。

  - `GET /api/v1/annotations/workflow-presets` 和 `POST /api/v1/annotations/workflow-presets/{preset_id}/import` 提供 SAM3 点框交互、SAM3 文本分割、LocateAnything 文本定位、LocateAnything + SAM3 定位分割共 4 套预设。
  - `POST /jobs/{job_id}/append-samples`（向现有作业追加图片包或视频抽帧批次）与 `POST /jobs/{job_id}/samples/batch-action`（批量跳过 / 批量清空）。
  - `POST /jobs/{job_id}/publish`（一步锁定快照并生成 `DatasetVersion`）。
  - `POST /jobs/{job_id}/auto-label/preview`（最多 5 张同步非落库预览）、`POST /jobs/{job_id}/auto-label-runs`（无试跑门槛直接写入，`write_strategy` 控制覆盖策略）与 `POST /jobs/{job_id}/auto-label-runs/{run_id}/undo`（按批次安全撤回，跳过已人工修改样本）。
  - 支持同步单图预测 `POST /samples/{sample_id}/quick-predict` 和点框辅助 `assist-predict`。视频跨帧传播已停用，旧 `propagate` 请求返回 HTTP 409 和 `annotation_video_propagation_disabled`。

## 2026-12-09 历史验收记录
- **前端构建与单测**：`npm run build`（`vue-tsc --noEmit && vite build`）通过；`npx vitest run src/modules/annotations` 共 14 个测试文件、40 项用例全部通过。
- **实时双主题浏览器验收**：在本地前后端联调环境（`http://127.0.0.1:5173` + `http://127.0.0.1:5600`）覆盖全部 4 个核心路由及 Light（`1024×768`）与 Dark（`1440×900`）双主题，实测创建作业上传图片 ZIP、打开类别抽屉与追加抽屉、一键导入内置 SAM3 预设、画框自动保存保持 100% 缩放、无缝切换下一张、唯一跳过按钮与交互式标注引擎切换，零控制台报错、零 `>=400` 接口错误、零原生 `<select>`，并对发现的 6 处窄屏与右侧面板裁切样式完成修复和复检通过。

## 后续可演进项

1. 外接 MySQL / PostgreSQL 实机迁移与并发压力回归验证。
2. 针对离线发行 profile 完善 `sam3_segment_nodes` 与 `locateanything_nodes` 的可选依赖随包安装说明。
3. 视业务需求补充多标签分类契约与大视频时间轴关键帧预览条。
