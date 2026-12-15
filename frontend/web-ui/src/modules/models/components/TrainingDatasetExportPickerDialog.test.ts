import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createDatasetExport, getDatasetExportDetail, listDatasetExports, type DatasetExportSummary } from '@/modules/datasets/services/dataset.service'
import { listDatasetVersionPage } from '@/modules/datasets/services/dataset-workspace.service'
import TrainingDatasetExportPickerDialog from './TrainingDatasetExportPickerDialog.vue'

vi.mock('@/modules/datasets/services/dataset-workspace.service', () => ({ listDatasetVersionPage: vi.fn() }))
vi.mock('@/modules/datasets/services/dataset.service', () => ({
  listDatasetExports: vi.fn(), createDatasetExport: vi.fn(), getDatasetExportDetail: vi.fn(),
}))

const i18n = createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': {} } })
const exported: DatasetExportSummary = {
  dataset_id: 'dataset-id', dataset_version_id: 'version-id', dataset_export_id: 'export-v3',
  display_name: '零件检测', version_number: 3, project_id: 'project-id', format_id: 'coco-detection-v1',
  status: 'completed', task_type: 'detection', created_at: '2026-01-01T10:00:00Z', include_test_split: false,
  split_names: ['train', 'val'], sample_count: 16, category_names: ['bolt', 'washer_long_name'], manifest_object_key: 'exports/manifest.json', metadata: {},
}

describe('training dataset export picker', () => {
  const full = { ...exported, task_type: 'classification', format_id: 'imagenet-classification-v1',
    metadata: { included_splits: ['val', 'train'], split_counts: { train: 12, val: 4 } } }
  const version = { ...full, split_counts: full.metadata.split_counts, category_count: 2 }
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(listDatasetVersionPage).mockResolvedValue({ items: [version, exported], total: 2 } as never)
  })

  function picker(records: DatasetExportSummary[] = []) {
    return mount(TrainingDatasetExportPickerDialog, {
      props: { open: true, loading: false, namesLoading: false, namesError: false, projectId: full.project_id,
        taskType: full.task_type, canExport: true, supportedFormats: [full.format_id], exports: records,
        title: '选择训练数据集', closeLabel: '关闭', emptyTitle: '暂无版本', applyLabel: '用于训练', searchValue: '', selectedExportId: null },
      global: { plugins: [i18n] },
    })
  }
  it('prepares an imported classification version without a previous export only on confirmation', async () => {
    vi.mocked(listDatasetExports).mockResolvedValue([])
    vi.mocked(createDatasetExport).mockResolvedValue({ dataset_export_id: full.dataset_export_id } as never)
    vi.mocked(getDatasetExportDetail).mockResolvedValue(full)
    const wrapper = picker()
    try {
      await flushPromises()
      expect(createDatasetExport).not.toHaveBeenCalled()
      const use = wrapper.findAll('button').find(button => button.text() === '准备并使用')!
      await Promise.all([use.trigger('click'), use.trigger('click')])
      await flushPromises()
      expect(createDatasetExport).toHaveBeenCalledExactlyOnceWith({
        projectId: full.project_id, datasetId: full.dataset_id, datasetVersionId: full.dataset_version_id,
        formatId: full.format_id, includeTestSplit: false,
      })
      expect(wrapper.emitted('apply-export')).toEqual([[full]])
    } finally { wrapper.unmount() }
  })

  it('reuses an explicit full split selection ahead of partial exports and excludes other tasks', async () => {
    const partial = { ...full, dataset_export_id: 'subset', sample_count: 12, split_names: ['train'] }
    const wrapper = picker([partial, full, exported])
    try {
      await flushPromises()
      expect(wrapper.findAll('input[type="radio"]')).toHaveLength(2)
      expect(wrapper.text()).not.toContain('待准备')
      await wrapper.findAll('button').find(button => button.text() === '用于训练')!.trigger('click')
      expect(wrapper.emitted('apply-export')).toEqual([[full]])
      expect(createDatasetExport).not.toHaveBeenCalled()
    } finally { wrapper.unmount() }
  })

  it('resumes an existing job and rejects a completed export with different splits', async () => {
    vi.mocked(listDatasetExports).mockResolvedValue([{ ...full, status: 'running' }])
    vi.mocked(getDatasetExportDetail).mockResolvedValue({ ...full, metadata: { split_counts: { train: 11, val: 5 } } })
    const wrapper = picker()
    try {
      await flushPromises()
      await wrapper.findAll('button').find(button => button.text() === '准备并使用')!.trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('导出结果与所选版本或训练要求不一致')
      expect(wrapper.emitted('apply-export')).toBeUndefined()
      expect(createDatasetExport).not.toHaveBeenCalled()
    } finally { wrapper.unmount() }
  })

  it('ignores late completion when switching projects during preparation', async () => {
    vi.mocked(listDatasetExports).mockResolvedValue([{ ...full, status: 'queued' }])
    let finish!: (item: DatasetExportSummary) => void
    vi.mocked(getDatasetExportDetail).mockReturnValue(new Promise(resolve => { finish = resolve }))
    const wrapper = picker()
    try {
      await flushPromises()
      await wrapper.findAll('button').find(button => button.text() === '准备并使用')!.trigger('click')
      await flushPromises()
      expect(getDatasetExportDetail).toHaveBeenCalledOnce()
      await wrapper.setProps({ projectId: 'another-project' })
      finish(full)
      await flushPromises()
      expect(wrapper.emitted('apply-export')).toBeUndefined()
      expect(wrapper.text()).not.toContain(full.display_name)
    } finally { wrapper.unmount() }
  })
  it('groups readable dataset names, searches versions and applies the original export identity', async () => {
    const second = { ...exported, dataset_export_id: 'export-v1', version_number: 1 }
    const incompatible = { ...exported, dataset_export_id: 'mismatch', dataset_id: 'other-dataset', display_name: '其他数据', format_id: 'yolo-detection-v1' }
    const wrapper = mount(TrainingDatasetExportPickerDialog, {
      props: { open: true, loading: false, namesLoading: false, namesError: false,
        title: '选择导出', closeLabel: '关闭', emptyTitle: '暂无导出', applyLabel: '用于训练', searchValue: '',
        exports: [exported, second, incompatible], selectedExportId: exported.dataset_export_id, supportedFormats: ['coco-detection-v1'] },
      global: { plugins: [i18n] },
    })
    try {
      expect(wrapper.findAll('.training-export-picker__dataset')).toHaveLength(2)
      expect(wrapper.text()).toContain('零件检测')
      expect(wrapper.findAll('.training-export-picker__category-list li').map(item => item.text())).toEqual(['bolt', 'washer_long_name'])
      expect(wrapper.text()).not.toContain('dataset-id')
      const apply = () => wrapper.findAll('button').find(button => button.text() === '用于训练')!
      await wrapper.setProps({ searchValue: 'v1' })
      expect(wrapper.findAll('input[type="radio"]')).toHaveLength(1)
      expect(wrapper.get<HTMLInputElement>('input[type="radio"]').element.checked).toBe(true)
      await apply().trigger('click')
      expect(wrapper.emitted('apply-export')).toEqual([[second]])
      await wrapper.setProps({ searchValue: '其他数据' })
      expect(wrapper.text()).toContain('格式不兼容')
      expect(apply().attributes('disabled')).toBeDefined()
    } finally {
      wrapper.unmount()
    }
  })
})
