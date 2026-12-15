import {
  createDatasetExport, getDatasetExportDetail, listDatasetExports,
  type DatasetExportSummary,
} from '@/modules/datasets/services/dataset.service'
import type { DatasetVersion } from '@/modules/datasets/services/dataset-workspace.service'
import { usableTrainingExport } from '@/modules/datasets/training-export'

// 用户选的是整个版本。筛选导出、部分类别和仅测试集的记录不能替代它。
export function completeVersionExport(item: DatasetExportSummary, version: DatasetVersion): boolean {
  const metadata = item.metadata
  const splits = Object.entries(version.split_counts).filter(([, count]) => count > 0)
  const included = metadata?.included_splits
  const counts = metadata?.split_counts as Record<string, number> | undefined
  return item.project_id === version.project_id && item.task_type === version.task_type
    && item.dataset_id === version.dataset_id && item.dataset_version_id === version.dataset_version_id
    && !metadata?.selection && !metadata?.source_category_ids
    && (included == null || (Array.isArray(included) && splits.every(([name]) => included.includes(name))))
    && !metadata?.annotation_handoff && (!version.split_counts.test || item.include_test_split)
    && (item.status !== 'completed' || (item.sample_count === version.sample_count
      && item.category_names.length === version.category_count
      && splits.every(([name, count]) => item.split_names.includes(name) && (!counts || counts[name] === count))))
}

function waitForWorker(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const cancel = () => { clearTimeout(timer); reject(signal.reason) }
    const timer = setTimeout(() => { signal.removeEventListener('abort', cancel); resolve() }, 1200)
    signal.addEventListener('abort', cancel, { once: true })
  })
}

/** 仅点击确认后生成。重开弹窗先查询该版本，复用已完成或仍在执行的同一项任务。 */
export async function prepareTrainingInput(
  version: DatasetVersion, formatId: string, signal: AbortSignal, zh: boolean,
): Promise<DatasetExportSummary> {
  const records = await listDatasetExports(version.dataset_id, version.dataset_version_id, signal)
  signal.throwIfAborted()
  const matching = records.filter(item => item.format_id === formatId && completeVersionExport(item, version))
  const ready = matching.find(item => usableTrainingExport(item))
  if (ready) return ready
  const pending = matching.find(item => item.status === 'queued' || item.status === 'running')
  const { dataset_export_id: id } = pending ?? await createDatasetExport({
    projectId: version.project_id, datasetId: version.dataset_id, datasetVersionId: version.dataset_version_id,
    formatId, includeTestSplit: !!version.split_counts.test,
  })
  const deadline = Date.now() + 300_000
  while (Date.now() < deadline) {
    signal.throwIfAborted()
    const row = await getDatasetExportDetail(id, signal)
    signal.throwIfAborted()
    if (row.status === 'completed') {
      if (row.dataset_export_id !== id || row.format_id !== formatId || !completeVersionExport(row, version) || !usableTrainingExport(row))
        throw new Error(zh ? '导出结果与所选版本或训练要求不一致，请刷新后重试。' : 'Training input does not match the selected version. Refresh and retry.')
      return row
    }
    if (row.status !== 'queued' && row.status !== 'running')
      throw new Error(row.error_message || (zh ? '准备训练数据失败或已取消。' : 'Training data preparation failed or was cancelled.'))
    await waitForWorker(signal)
  }
  throw new Error(zh ? '数据仍在准备中，请在任务列表检查导出进度和 Worker 状态。' : 'Check export progress and worker status in Tasks.')
}
