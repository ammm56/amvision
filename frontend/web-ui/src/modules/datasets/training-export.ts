import type { DatasetExportSummary } from './services/dataset.service'

/** 数据集详情、训练向导和复制任务共用相同的训练输入条件。 */
export function usableTrainingExport(item: DatasetExportSummary, formats?: string[]): boolean {
  const counts = item.metadata?.split_counts as Record<string, number> | undefined
  return item.status === 'completed' && !item.metadata?.files_cleaned_at && !!item.manifest_object_key?.trim()
    && item.sample_count > 0 && item.split_names.includes('train') && (!counts || counts.train > 0)
    && (!formats?.length || formats.some(format => format.toLowerCase() === item.format_id.toLowerCase()))
}
