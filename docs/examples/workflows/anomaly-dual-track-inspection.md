# 工业质检双轨复判工作流（监督检测 + 异常检测三端口 + 灰区复判）

本文档说明 [anomaly_dual_track_inspection.template.json](anomaly_dual_track_inspection.template.json) 与 [anomaly_dual_track_inspection.application.json](anomaly_dual_track_inspection.application.json) 的节点结构、三端口契约及工业产线落地用法。

## 1. 架构目标

在真实工业视觉产线中，单一监督检测或单一无监督异常检测均存在盲区：

- **已知高频缺陷轨道（`core.model.detection`）**：使用已有监督目标检测部署精准拦截已知类别缺陷（如典型划痕、崩边、缺件）。
- **未知缺陷兜底轨道（`core.model.anomaly`）**：并行运行异常检测部署（如 PatchCore、MH-PatchCore、EfficientAD、SuperSimpleNet 或 Dinomaly），使用模型版本或部署快照锁定的判定阈值兜底未见过的异常形态。
- **灰区二次复判路由（`gray_zone`）**：通过 `gray_zone_margin` 标记靠近判定阈值的灰区样本（`|anomaly_score - decision_threshold| <= gray_zone_margin`），路由至本地 VLM / 多模态复判节点或人工复检队列，兼顾产线节拍与低过杀率。

## 2. `core.model.anomaly` 三端口设计

`core.model.anomaly`（单图）与 `core.model.anomaly-batch`（批量）统一提供三类输出端口：

| 端口名称 | 单图契约 | 批量契约 | 典型下游用途 |
| --- | --- | --- | --- |
| `anomaly` / `anomaly_batch` | `anomaly-result.v1` | `anomaly-results-batch.v1` | 经 `core.logic.payload-to-value` 转 `value.v1`，供规则判定、PLC / MES 协议输出及 `gray_zone` 条件路由 |
| `heatmap_image` / `heatmap_images` | `image-ref.v1` | `image-refs.v1` | 8-bit 灰度归一化异常热图 PNG，供图像预览、归档存图或叠加渲染 |
| `mask_image` / `mask_images` | `image-ref.v1` | `image-refs.v1` | 0/255 二值缺陷掩膜 PNG，直接连接 `custom.opencv.connected-components`、`custom.opencv.contour`、`core.vision.regions-area-sum` 等视觉量测节点 |

### 阈值只读约定

`core.model.anomaly` 与 `core.model.anomaly-batch` 参数中不提供 `score_threshold`、`decision_threshold` 或 `pixel_threshold` 覆写项，严格沿用已发布异常部署锁定的 `active_thresholds` / `anomaly_thresholds_override`，保证推理与产线验收口径一致。

## 3. 工作流连线说明

```mermaid
flowchart LR
    IMG["core.io.image-base64-decode"] --> DET["core.model.detection\n(已知缺陷轨道)"]
    IMG --> ANOM["core.model.anomaly\n(gray_zone_margin=0.08)"]
    ANOM -- "mask_image (image-ref.v1)" --> CC["custom.opencv.connected-components"]
    CC -- "regions (regions.v1)" --> AREA["core.vision.regions-area-sum"]
    ANOM -- "anomaly (anomaly-result.v1)" --> P2V["core.logic.payload-to-value"]
    P2V --> GZ["value-field-extract (gray_zone)"]
    GZ --> CMP["core.logic.compare (== true)"]
    CMP --> IF["core.logic.if-else\n(route_vlm_secondary_review / direct_decision)"]
    ANOM -- "heatmap_image (image-ref.v1)" --> OUT_HM["template output: heatmap_image"]
    AREA --> SUM["core.logic.object-create"]
    IF --> SUM
```

## 4. 验证方式

模板与应用的图结构、端口类型匹配与绑定校验已纳入 `tests/test_workflow_anomaly_nodes.py`：

```powershell
conda activate amvision
python -m pytest tests/test_workflow_anomaly_nodes.py
```
