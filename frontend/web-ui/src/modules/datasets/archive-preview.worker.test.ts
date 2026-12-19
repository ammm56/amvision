import { BlobWriter, TextReader, ZipWriter } from '@zip.js/zip.js'
import { afterAll, expect, it, vi } from 'vitest'
import { inspect } from '@/modules/datasets/archive-preview.worker'

// jsdom 的 Blob 缺少流读取接口，使用 Node 的原生 Web API。
const { Blob: NodeBlob } = await vi.importActual<{ Blob: typeof Blob }>('node:buffer')
vi.stubGlobal('Blob', NodeBlob)
afterAll(() => vi.unstubAllGlobals())

async function archive(files: Record<string, string>) {
  const zip = new ZipWriter(new BlobWriter(), { useWebWorkers: false, level: 0 })
  for (const [path, text] of Object.entries(files)) await zip.add(path, new TextReader(text))
  return Object.assign(await zip.close(), { name: 'dataset.zip' }) as File
}

it('分类导出包的划分索引不会被识别成 COCO，保留清单顺序和空类别', async () => {
  const result = await inspect(await archive({
    'wrapped/manifest.json': JSON.stringify({ format_id: 'imagenet-classification-v1', category_names: ['z', 'a', 'b'] }),
    'wrapped/annotations/train.json': JSON.stringify({ images: [], categories: [], annotations: [] }),
    'wrapped/train/a/same.jpg': '', 'wrapped/val/z/same.jpg': '',
  }))
  expect(result).toMatchObject({ format: 'imagenet', task: 'classification', samples: 2, splits: { train: 1, val: 1 } })
  expect(result.classes.map(c => [c.name, c.count])).toEqual([['z', 1], ['a', 1], ['b', 0]])
})

it('单独的旧分类索引也能按任务类型识别', async () => {
  const result = await inspect(await archive({
    'annotations/train.json': JSON.stringify({ info: { task_type: 'classification' }, images: [], categories: [] }),
    'train/a/1.jpg': '',
  }))
  expect(result).toMatchObject({ format: 'imagenet', task: 'classification', samples: 1 })
})

it.each([
  ['dota-obb-v1', 'dota', 'obb', '0 0 2 0 2 2 0 2 pin 0'],
  ['yolo-obb-v1', 'yolo', 'obb', '0 0 0 1 0 1 1 0 1'],
  ['yolo-instance-seg-v1', 'yolo', 'segmentation', '0 0 0 1 0 1 1'],
  ['yolo-pose-v1', 'yolo', 'pose', '0 .5 .5 .2 .2 .5 .5 2'],
  ['yolo-detection-v1', 'yolo', 'detection', '0 .5 .5 .2 .2'],
])('按 %s 选择标注解析方式', async (format_id, format, task, annotation) => {
  const result = await inspect(await archive({
    'manifest.json': JSON.stringify({ format_id, category_names: ['pin'] }),
    'annotations/train.json': JSON.stringify({ images: [], categories: [] }),
    'images/train/1.jpg': '', 'labels/train/1.txt': annotation,
  }))
  expect(result).toMatchObject({ format, task, samples: 1, classes: [{ name: 'pin', count: 1 }] })
})

it.each([
  ['coco-keypoints-v1', 'pose'],
  ['coco-instance-seg-v1', 'segmentation'],
  ['coco-detection-v1', 'detection'],
])('按 %s 区分同一 COCO JSON 结构的任务', async (format_id, task) => {
  const zip = await archive({
    'manifest.json': JSON.stringify({ format_id }),
    'annotations/instances_train.json': JSON.stringify({
      images: [{ id: 1, file_name: 'a.png' }], categories: [{ id: 1, name: 'pin' }],
      annotations: [{ image_id: 1, category_id: 1 }],
    }),
    'images/train/a.png': '',
  })
  expect(await inspect(zip)).toMatchObject({ task, format: 'coco', samples: 1, objects: 1, issues: [] })
})

it.each([
  ['voc-detection-v1', 'detection', 'Main'],
  ['voc-instance-seg-v1', 'segmentation', 'Segmentation'],
])('按 %s 读取对应的 VOC 划分', async (format_id, task, section) => {
  const zip = await archive({
    'manifest.json': JSON.stringify({ format_id }),
    [`ImageSets/${section}/train.txt`]: 'part',
    'Annotations/part.xml': '<annotation><object><name>pin</name></object></annotation>',
    'JPEGImages/part.jpg': '',
  })
  expect(await inspect(zip)).toMatchObject({ task, format: 'voc', samples: 1, objects: 1 })
})

it('拒绝与格式冲突的任务声明', async () => {
  const zip = await archive({
    'manifest.json': JSON.stringify({ format_id: 'imagenet-classification-v1', task_type: 'detection' }),
    'train/a/1.jpg': '',
  })
  await expect(inspect(zip)).rejects.toThrow('任务类型')
})

it('自动识别单品类 MVTec AD 异常目录结构并排除 ground_truth 掩膜计数', async () => {
  const zip = await archive({
    'metal/train/good/000.png': '',
    'metal/train/good/001.png': '',
    'metal/test/good/002.png': '',
    'metal/test/scratch/003.png': '',
    'metal/ground_truth/scratch/003_mask.png': '',
  })
  const result = await inspect(zip, 'anomaly')
  expect(result).toMatchObject({
    format: 'mvtec',
    task: 'anomaly',
    samples: 4,
    splits: { train: 2, test: 2 },
  })
  expect(result.classes.map(c => c.name)).toEqual(['normal', 'scratch'])
})

it.each([['train', 'good'], ['val', 'scratch'], ['test', 'dent']])(
  '仅有 %s/%s 的 MVTec ZIP 也保留原划分',
  async (split, label) => {
    const zip = await archive({ [`bottle/${split}/${label}/000.png`]: '' })
    expect(await inspect(zip, 'anomaly')).toMatchObject({
      format: 'mvtec', task: 'anomaly', samples: 1, splits: { [split]: 1 },
    })
  },
)

it('自动识别多 SKU MVTec AD 异常目录结构', async () => {
  const zip = await archive({
    'dataset/sku_a/train/good/000.png': '',
    'dataset/sku_a/test/dent/001.png': '',
    'dataset/sku_a/ground_truth/dent/001_mask.png': '',
    'dataset/sku_b/train/good/000.png': '',
    'dataset/sku_b/test/good/001.png': '',
  })
  const result = await inspect(zip, 'anomaly')
  expect(result).toMatchObject({
    format: 'mvtec',
    task: 'anomaly',
    samples: 4,
    splits: { train: 2, test: 2 },
  })
})

it('支持重新导入已导出的 amvision-anomaly-v1 数据集压缩包（含 manifest.json 与 samples.json）', async () => {
  const zip = await archive({
    'manifest.json': JSON.stringify({
      format_id: 'amvision-anomaly-v1',
      task_type: 'anomaly',
      category_names: ['normal', 'scratch'],
    }),
    'samples.json': JSON.stringify({
      format_id: 'amvision.sample-media.v1',
      task_type: 'anomaly',
      samples: [
        { id: 'ok', split: 'train', image: 'images/train/ok_0.png', label: 'normal' },
        { id: 'ng', split: 'test', image: 'images/test/ng_0.png', mask: 'masks/test/ng_0.png', label: 'anomaly', defect: 'scratch' },
      ],
    }),
    'images/train/ok_0.png': '',
    'images/test/ng_0.png': '',
    'masks/test/ng_0.png': '',
  })
  const result = await inspect(zip, 'anomaly')
  expect(result).toMatchObject({
    format: 'amvision-media',
    task: 'anomaly',
    samples: 2,
    splits: { train: 1, test: 1 },
    issues: [],
  })
})

it.each(['scratch', undefined])('预览拒绝错误或缺失的整图异常标签 %s', async label => {
  const zip = await archive({
    'samples.json': JSON.stringify({
      format_id: 'amvision.sample-media.v1',
      task_type: 'anomaly',
      samples: [{ id: 'ng', split: 'test', image: 'ng.png', label }],
    }),
    'ng.png': '',
  })
  await expect(inspect(zip, 'anomaly')).rejects.toThrow('normal 或 anomaly')
})
