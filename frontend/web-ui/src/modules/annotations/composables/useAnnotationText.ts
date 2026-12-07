import { useI18n } from 'vue-i18n'

/** 标注模块沿用项目当前语言，业务说明保持简短。 */
export function useAnnotationText() {
  const { locale } = useI18n()
  const text = (zh: string, en: string) => locale.value.startsWith('zh') ? zh : en
  const status = (value: string) => ({ unannotated: text('未标注', 'Unannotated'), draft: text('草稿', 'Draft'), skipped: text('已跳过', 'Skipped'), pending_review: text('待复核', 'Pending review'), approved: text('已通过', 'Approved'), returned: text('退回', 'Returned'), preparing: text('准备中', 'Preparing'), preparation_failed: text('准备失败', 'Preparation failed'), preparation_cancelled: text('已取消', 'Cancelled'), preparation_timed_out: text('准备超时', 'Preparation timed out'), available: text('可标注', 'Ready') }[value] ?? value)
  const typeName = (value: string) => ({ detection: text('目标检测', 'Detection'), classification: text('图像分类', 'Classification'), segmentation: text('实例分割', 'Instance segmentation'), 'semantic-segmentation': text('语义分割', 'Semantic segmentation'), obb: text('旋转框', 'Oriented boxes'), pose: text('关键点', 'Keypoints'), anomaly: text('异常 / 瑕疵', 'Anomaly / defects') }[value] ?? value)
  return { text, status, typeName }
}
