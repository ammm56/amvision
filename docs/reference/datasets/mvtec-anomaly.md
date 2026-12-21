# 异常检测数据集格式（`amvision-anomaly-v1` / `mvtec-anomaly-v1`）

异常检测任务使用 `task_type="anomaly"`。[导入 API](../../api/datasets-imports.md) 中的 `format_type` 表示格式族，[导出 API](../../api/datasets-exports.md) 中的 `format_id` 表示导出格式和版本。

| 来源 | 导入 `format_type` | 导出 `format_id` | 识别依据 |
| --- | --- | --- | --- |
| 平台标准样本包 | `amvision-media` | `amvision-anomaly-v1` | `samples.json` 与配对文件 |
| MVTec AD | `mvtec` | `mvtec-anomaly-v1` | 单品类或多 SKU 目录 |

## 标准样本包

ZIP 根目录的 `samples.json` 使用固定的清单标识 `amvision.sample-media.v1`。以下示例展示两条样本的字段，实际 ZIP 还需包含引用的文件。

```json
{
  "format_id": "amvision.sample-media.v1",
  "task_type": "anomaly",
  "samples": [
    {"id": "part-01", "split": "train", "image": "images/01.png", "label": "normal"},
    {"id": "part-02", "split": "test", "image": "images/02.png", "label": "anomaly", "defect": "scratch", "mask": "masks/02.png"}
  ]
}
```

每条样本需要唯一的 `id`、`split`、`image` 和 `label`。`label` 只能为 `normal` 或 `anomaly`。缺失或无效标签会导致校验失败。可选的 `mask` 为与原图同尺寸的单通道 PNG，背景为 0，缺陷为 1 或 255。正常样本的掩膜不得含缺陷像素。更多字段见[样本契约](../../../backend/contracts/datasets/sample_media.py)。

## MVTec AD 目录结构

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

## MVTec AD 掩膜配对与校验规则

- 掩膜文件支持与原图同名或 `<stem>_mask.<ext>` 命名，统一映射为单通道二值掩膜（`0` 正常、`> 0` 异常），写入版本存储的 `.asset-mask` 资产并登记于 `sample_media.assets`。
- 掩膜尺寸必须与对应原图完全一致，否则导入阶段拒绝并报告错配样本。
- `train/good/` 仅映射为 `label="normal"`；`test/good/` 映射为测试集正常样本；其余 `test/<defect>/` 目录映射为 `label="anomaly"` 并保留 `category`（SKU 名称）与 `defect`（缺陷子类名称），供评估报告按 SKU 与缺陷子类拆解指标。
- 无监督模式训练时，`train` 划分如包含异常样本将由 preflight 自动过滤并记录告警；`supersimplenet` 监督模式则要求 `train` 划分提供异常样本及对应像素掩膜。

划分与标定回退规则见[训练与评估](../../architecture/models/training-evaluation.md#异常检测的划分与标定)。异常检测 TensorRT INT8 校准只使用原数据集 `train` 中标记为正常的图片。

## 图像输入与滑窗

新训练任务默认采用整图缩放。Dinomaly、INP-Former 和 FoundAD DINOv2 默认 518×518，宽高均为 14 的倍数。AnomalyVFM 默认 768×768，其他模型默认 512×512。FoundAD DINOv3、GLASS 和 AnomalyVFM 的宽高均为 16 的倍数。已有模型继续读取产物中的输入规格。

工作台的训练参数页可选择尺寸预设或直接填写宽高。滑窗模式首次开启时建议重叠 20%，步长按整数像素取整。高级参数可独立设置原图切片尺寸、步长和整图分数聚合方式。接口省略步长时沿用半片步长，最低 32 像素。切片与中心裁剪互斥。

切片尺寸指原图上的窗口范围，输入尺寸指单片缩放后送入网络的尺寸。小缺陷优先选择相同的窗口与输入尺寸。运行时按单片输入像素数自动限制批量，256×256 最多 8 片，512×512 最多 2 片，768×768 及以上逐片执行。静态模型只处理单片。通过部署及工作流调用时，运行时按模型元数据切片，融合重叠区域并恢复原图坐标。单独调用导出的计算图需要在外部实现同样的处理。TensorRT INT8 校准使用正常训练图的窗口，按校准样本预算分层抽取。

## 图像分辨率边界

- 默认导入、标注与非滑窗异常推理遵守 `16,777,216` 像素上限（16MP）。
- 启用外部滑窗切片集成（Tiled Ensemble，`metadata.json.tiling`）时，推理与切片训练路径按受控上限放宽至 `100,000,000` 像素（单边 `<= 16,384`、单图总切片数 `<= 2,048`），静态导出图仍保持单切片输入尺寸。
