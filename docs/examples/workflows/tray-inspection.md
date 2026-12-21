# 满盘检测的盘型与判定

平面盘和圆凸点盘使用不同的定位配方。轮廓决定整盘位置，网格决定每个槽位的裁剪范围。圆凸点盘沿用平面盘参数时，裁剪区域会偏离物料。先检查定位图和首尾槽位，再判断分类结果。

## 圆凸点盘参数示例

以下是实样验证过的三个节点的参数片段，仅适用于相同成像比例和摆放方向。它们不包含部署标识、文件路径或设备配置，不能直接作为完整应用导入。

在工作台复制已有检测应用，保留原应用及触发绑定。按下列参数配置副本，为副本指定当前项目中的分类部署，核对类别名称后再发布。

```json
{
  "custom.opencv.contour": {
    "threshold": 82,
    "threshold_mode": "binary",
    "retrieval_mode": "external",
    "approximation": "none",
    "min_area": 3000000,
    "max_contours": 1,
    "processing_max_long_edge": 2048
  },
  "core.vision.roi-grid-create": {
    "rows": 8,
    "columns": 10,
    "origin_x": 168,
    "origin_y": 163,
    "roi_width": 184,
    "roi_height": 184,
    "step_x": 226,
    "step_y": 196,
    "row_major": true,
    "bounds_policy": "reject"
  },
  "core.model.classification-results-summary": {
    "expected_count": 80,
    "target_state": "full",
    "empty_labels": ["slot_empty"],
    "full_labels": ["slot_barcode_surface_full"],
    "abnormal_labels": ["slot_pcb_surface_abnormal", "slot_pcb_surface_full", "slot_barcode_surface_abnormal"],
    "min_score": 0,
    "include_items": false,
    "include_raw_categories": false
  }
}
```

调用时提供图像及 `request_json` 中的 `savepath` 和 `barqrcode`。字段提取节点将缺失策略设为 `error`。统计写入节点的 `save_location` 通过连线传入，避免副本仍写到原应用目录。

## 回归检查

实样覆盖两种盘型，共 45 张。按各自配方复测，9 张条码面满盘图均识别出 80 个合格槽位，6 张焊盘面满盘图均识别出 80 个反面槽位。判定规则要求条码面朝上，焊盘面朝上即使数量齐全也不合格。

圆凸点盘应用通过运行实例接口复测的结果如下。调用成功只说明流程执行完成，放行以业务结果中的 `passed` 为准。

| 输入 | 合格槽位 | 空位 | 反面槽位 | 放行 |
| --- | ---: | ---: | ---: | --- |
| 条码面满盘 | 80 | 0 | 0 | 是 |
| 焊盘面满盘 | 0 | 0 | 80 | 否 |
| 缺料 | 69 | 11 | 0 | 否 |
