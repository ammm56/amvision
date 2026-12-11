# 标注页面与数据接口

## 设计稿对应的路由

| 路由 | 操作 | 设计稿 |
| --- | --- | --- |
| `/annotations` | 筛选、分页、创建、重命名、进入和删除作业 | 01，筛选独占一行 |
| `/annotations/new` | 图片包三步、数据集版本四步、视频五步 | 02–04 |
| `/annotations/:jobId` | 图片样本、追加、类别与规则、质量预检、版本和快照 | 05、06、24、25 |
| `/annotations/:jobId/editor/:sampleId?` | 手动、交互式和自动标注 | 06 的编辑器母版修订稿，07–16、18–23 |

编辑器使用样本 ID 定位；文件名用于展示。母版采用独立顶栏组件和居中的三种模式。自动标注从同一编辑器进入，选定样本范围由作业工作台传入。中央查看结果，底部缩略图切换样本。亮暗主题共用布局。[标注设计总览](generated/标注/设计总览.html) · [自动标注设计总览](generated/标注/自动标注设计总览.html)

## 受管图片批次

以下路径相对于 `/api/v1/annotations`。批次接口均检查 `project_id` 与批次归属。

| 请求 | 作用 |
| --- | --- |
| GET `/image-batches/{batch_id}/members` | 用 offset、limit 分页，返回固定成员序号和文件名 |
| GET `/image-batches/{batch_id}/members/{member_id}/image` | 原始图片或 thumbnail 小图；按顺序重复传入四个 crop 坐标 x、y、width、height，再应用 clockwise rotation 0、90、180、270 |
| POST `/image-batches/{batch_id}/derive` | members 按最终顺序传入 member_id，可附 crop、rotation；返回任务 ID |
| GET `/video-batches/{task_id}` | 获取抽帧或整理进度；成功后使用返回的 image_batch_id 创建或追加 |

派生任务固定保留成员，再在 Worker 中裁剪、旋转，生成独立图片包。发布和标注均以派生图的像素尺寸为准。

## 候选、草稿与发布

SAM3 的 regions.v1 保留原有 polygon_xy，同时提供 polygons 与 holes 两组可编辑轮廓。单图交互预测返回候选，采纳后走草稿保存和修订校验。批量预览最多五张。响应包含 rules_revision、source_revision 和每个样本的 draft_revision，用于丢弃过期预览。正式运行使用任务写入记录支持安全撤回。

GET `/jobs/{job_id}/publication-samples` 接受 mode、train、val、split、q、offset、limit，返回当前页草稿、总数、各划分计数及本次标注／沿用来源数。preserve_source 使用固定来源划分，继承图片由 `/jobs/{job_id}/source-images/{sample_id}` 读取。

作业发布和固定快照发布均接受已有 dataset_id 或新 dataset_name，新数据集 ID 由服务分配。split_ratios 按训练、验证、测试顺序传入三个合计为 100 的整数。旧请求只传 train_ratio 时保留两段划分。版本内样本具有自己的 ID，可通过 metadata.annotation_sample_id 对照原标注样本。固定快照可关联多次发布生成的独立版本。

复标发布预览中，语义掩膜通过现有 semantic-mask 接口的 inherited 参数读取。摘要固定为来源快照记录的值，颜色和透明度仅影响预览。
