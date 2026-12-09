import { useI18n } from 'vue-i18n'

/** 标注模块沿用项目当前语言，状态收敛为三态并保留作业准备态。 */
export function useAnnotationText() {
  const { locale } = useI18n()
  const text = (zh: string, en: string) => (locale.value.startsWith('zh') ? zh : en)
  const status = (value: string) =>
    ({
      unannotated: text('未标注', 'Unannotated'),
      annotated: text('已标注', 'Annotated'),
      skipped: text('已跳过', 'Skipped'),
      preparing: text('准备中', 'Preparing'),
      preparation_failed: text('准备失败', 'Preparation failed'),
      preparation_cancelled: text('已取消', 'Cancelled'),
      preparation_timed_out: text('准备超时', 'Preparation timed out'),
      available: text('可标注', 'Ready'),
    })[value] ?? value
  const annotationSourceLabel = (value: string) =>
    ({
      none: text('未标注', 'None'),
      manual: text('手动', 'Manual'),
      interactive: text('交互', 'Interactive'),
      auto: text('自动', 'Auto'),
    })[value] ?? value
  const typeName = (value: string) =>
    ({
      detection: text('目标检测', 'Detection'),
      classification: text('图像分类', 'Classification'),
      segmentation: text('实例分割', 'Instance segmentation'),
      'semantic-segmentation': text('语义分割', 'Semantic segmentation'),
      obb: text('旋转框', 'Oriented boxes'),
      pose: text('关键点', 'Keypoints'),
      anomaly: text('异常 / 瑕疵', 'Anomaly / defects'),
    })[value] ?? value
  return { text, status, annotationSourceLabel, typeName }
}
