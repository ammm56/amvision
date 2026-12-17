# 异常检测数据集格式（`amvision-anomaly-v1` / `mvtec-anomaly-v1`）

异常检测任务（`task_type="anomaly"`）支持两种公开 ZIP 导入与导出格式：平台标准样本媒体格式 `amvision-anomaly-v1` 与工业标准目录格式 `mvtec-anomaly-v1`。

## 1. `mvtec-anomaly-v1` 目录结构

同时支持**单品类**与**多 SKU（Multi-SKU）**两种目录布局，服务端在导入 ZIP 时自动识别。

### 单品类结构

```text
<dataset_zip>/
├── train/
│   └── good/
│       ├── 000.png
│       └── 001.png
├── test/
│   ├── good/
│   │   └── 000.png
│   └── scratch/
│       └── 000.png
└── ground_truth/            # 可选；提供像素级缺陷二值掩膜
    └── scratch/
        └── 000_mask.png
```

### 多 SKU 结构

```text
<dataset_zip>/
├── metal_plate/
│   ├── train/good/*.png
│   ├── test/good/*.png
│   ├── test/scratch/*.png
│   └── ground_truth/scratch/*_mask.png
└── ceramic_tile/
    ├── train/good/*.png
    ├── test/good/*.png
    ├── test/crack/*.png
    └── ground_truth/crack/*_mask.png
```

## 2. 掩膜配对与校验规则

- 掩膜文件支持与原图同名或 `<stem>_mask.<ext>` 命名，统一映射为单通道二值掩膜（`0` 正常、`> 0` 异常），写入版本存储的 `.asset-mask` 资产并登记于 `sample_media.assets`。
- 掩膜尺寸必须与对应原图完全一致，否则导入阶段拒绝并报告错配样本。
- `train/good/` 仅映射为 `label="normal"`；`test/good/` 映射为测试集正常样本；其余 `test/<defect>/` 目录映射为 `label="anomaly"` 并保留 `category`（SKU 名称）与 `defect`（缺陷子类名称），供评估报告按 SKU 与缺陷子类拆解指标。
- 无监督模式训练时，`train` 划分如包含异常样本将由 preflight 自动过滤并记录告警；`supersimplenet` 监督模式则要求 `train` 划分提供异常样本及对应像素掩膜。

## 3. 图像分辨率边界

- 默认导入、标注与非滑窗异常推理遵守 `16,777,216` 像素上限（16MP）。
- 启用外部滑窗切片集成（Tiled Ensemble，`metadata.json.tiling`）时，推理与切片训练路径按受控上限放宽至 `100,000,000` 像素（单边 `<= 16,384`、单图总切片数 `<= 2,048`），静态导出图仍保持单切片输入尺寸。
