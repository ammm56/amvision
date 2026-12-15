import { expect, it, vi } from 'vitest'
import { apiRequest } from '@/shared/api/http-client'
import { listProjectDatasetExports, type DatasetExportSummary } from './services/dataset.service'
import { usableTrainingExport } from './training-export'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn() }))

const record: DatasetExportSummary = {
  project_id: 'p', dataset_id: 'd', dataset_version_id: 'v', dataset_export_id: 'e',
  format_id: 'imagenet-classification-v1', task_type: 'classification', status: 'completed',
  manifest_object_key: 'e/manifest.json', created_at: '2026-12-15', include_test_split: false,
  sample_count: 10, split_names: ['train'], category_names: ['ok', 'ng'], metadata: {},
}

it('does not offer cleaned, test-only, or empty training splits for training', () => {
  expect(usableTrainingExport(record)).toBe(true)
  expect(usableTrainingExport({ ...record, split_names: ['test'] })).toBe(false)
  expect(usableTrainingExport({ ...record, metadata: { split_counts: { train: 0, test: 10 } } })).toBe(false)
  expect(usableTrainingExport({ ...record, metadata: { files_cleaned_at: '2026-12-15' } })).toBe(false)
})

it('includes older exports without mixing projects, tasks, statuses or duplicate rows', async () => {
  const recent = Array.from({ length: 200 }, (_, id) => ({ ...record, dataset_export_id: String(id) }))
  const extras = [record, { ...record, project_id: 'q' }, { ...record, task_type: 'detection' }, { ...record, status: 'failed' }]
  vi.mocked(apiRequest).mockResolvedValueOnce(recent)
    .mockResolvedValueOnce({ items: recent.slice(0, 100), total: 204 })
    .mockResolvedValueOnce({ items: recent.slice(100), total: 204 })
    .mockResolvedValueOnce({ items: extras, total: 204 })
  const all = await listProjectDatasetExports('p', 'classification', 'completed')
  expect(all).toEqual([...recent, record])
})
