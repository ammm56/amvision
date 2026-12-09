# 标注实现与验收进度

更新：2026-12-09（完成标注模块 V2 干净重构：三态模型、4 核心路由、手动/交互/完全自动三模式分离、内置 SAM3/LocateAnything 预设导入、5 张非落库预览与整批撤回）。

## 当前已实现并验证的范围

### 后端与持久化（Stage A）
- **数据库结构精简**：新增 Alembic 迁移 `e9b4d1c2a701`（清空旧开发态标注表历史包袱，移除候选审阅、复核记录、版本对比与作业级外部交接表；样本表收敛为三态 `unannotated` / `annotated` / `skipped` + `annotation_source` 字段；保留自动标注批次应用表支持安全撤回）。
- **新增与重构 API**：
  - `GET /api/v1/annotations/workflow-presets` 与 `POST /api/v1/annotations/workflow-presets/{preset_id}/import`（内置 5 套 SAM3 / LocateAnything Workflow 预设）。
  - `POST /jobs/{job_id}/append-samples`（向现有作业追加图片包或视频抽帧批次）与 `POST /jobs/{job_id}/samples/batch-action`（批量跳过 / 批量清空）。
  - `POST /jobs/{job_id}/publish`（一步锁定快照并生成 `DatasetVersion`）。
  - `POST /jobs/{job_id}/auto-label/preview`（最多 5 张同步非落库预览）、`POST /jobs/{job_id}/auto-label-runs`（无试跑门槛直接写入，`write_strategy` 控制覆盖策略）与 `POST /jobs/{job_id}/auto-label-runs/{run_id}/undo`（按批次安全撤回，跳过已人工修改样本）。
  - 同步单图预测 `POST /samples/{sample_id}/quick-predict`、点/框交互辅助 `assist-predict` 及直接写入相邻帧的视频传播 `propagate`。
- **已验证**：`ruff check` 全部通过；标注后端测试集（`tests/*annotat*.py`）全部通过；Alembic 升级至 `e9b4d1c2a701 (head)`。

### 前端重构（Stage B & Stage C）
- **路由与清理**：删除 11 个旧复核/候选审阅/对比/外部交接文件，将 13 条冗余路由收敛为 4 条（`/annotations`、`/annotations/new`、`/annotations/:jobId`、`/annotations/:jobId/editor/:sampleId?`）。
- **作业目录与创建**：`AnnotationCatalogPage.vue` 展示三态进度与直达编辑器按钮；`AnnotationCreatePage.vue` 重构为单页双栏（`上传图片包` \| `视频自动抽帧` \| `复用已有数据集`）。
- **作业中心（`AnnotationJobPage.vue`）**：3 页签（`图片样本`、`完全自动标注`、`数据集版本`）+ `类别与规则` 抽屉 + `AppendSamplesDrawer.vue` 追加抽帧抽屉 + `AutoAnnotationPreviewModal.vue` 5 张只读预览抽屉 + `AnnotationVersionsPanel.vue` 一键发布卡片。
- **沉浸式编辑器（`AnnotationEditorPage.vue`）**：
  - 顶栏集成 `手动标注` \| `交互式标注` 切换，彻底移除复核操作；
  - 左侧样本队列默认展开，支持三态筛选；
  - 同作业切图零整页闪烁，标注与自动保存保持视口缩放与平移状态；
  - 底部三段式控制栏保留唯一 `跳过样本 / 取消跳过` 按钮，去除与右侧面板的重复按钮；
  - 交互模式下右侧自动切换 `交互引擎` 页签（已部署单图预测、SAM3/LocateAnything 交互辅助与预设导入、SAM3 视频跨帧直接传播）。

### 端到端与浏览器验证（Stage D）
- **前端构建与单测**：`npm run build`（`vue-tsc --noEmit && vite build`）通过；`npx vitest run src/modules/annotations` 共 14 个测试文件、40 项用例全部通过。
- **实时双主题浏览器验收**：在本地前后端联调环境（`http://127.0.0.1:5173` + `http://127.0.0.1:5600`）覆盖全部 4 个核心路由及 Light（`1024×768`）与 Dark（`1440×900`）双主题，实测创建作业上传图片 ZIP、打开类别抽屉与追加抽屉、一键导入内置 SAM3 预设、画框自动保存保持 100% 缩放、无缝切换下一张、唯一跳过按钮与交互式标注引擎切换，零控制台报错、零 `>=400` 接口错误、零原生 `<select>`，并对发现的 6 处窄屏与右侧面板裁切样式完成修复和复检通过。

## 后续可演进项

1. 外接 MySQL / PostgreSQL 实机迁移与并发压力回归验证。
2. 针对离线发行 profile 完善 `sam3_segment_nodes` 与 `locateanything_nodes` 的可选依赖随包安装说明。
3. 视业务需求补充多标签分类契约与大视频时间轴关键帧预览条。
