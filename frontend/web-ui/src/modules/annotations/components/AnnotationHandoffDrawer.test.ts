import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import * as api from '../services/annotation.service'
import AnnotationHandoffDrawer from './AnnotationHandoffDrawer.vue'

vi.mock('../services/annotation.service', () => ({
  listVersions: vi.fn(),
  listHandoffs: vi.fn(),
  exportHandoff: vi.fn(),
  getOperation: vi.fn(),
  downloadHandoffZip: vi.fn(),
  previewHandoffReturn: vi.fn(),
  applyHandoffReturn: vi.fn(),
}))

const job = {
  id: 'j1',
  project_id: 'p1',
  name: 'Det Job',
  task_type: 'detection' as const,
  state: 'available',
  revision: 3,
  rules_revision: 1,
  rules: { categories: [{ id: 0, name: 'bolt', color: '#3385ff', enabled: true, description: '' }], keypoint_names: [], skeleton: [], instructions: '' },
  source: { kind: 'image_batch' },
  counts: { draft: 2 },
  updated_at: '',
}

describe('AnnotationHandoffDrawer', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    setActivePinia(createPinia())
    vi.mocked(api.listVersions).mockResolvedValue({
      items: [{ id: 'ver-1', number: 1, description: 'v1', created_by: 'u', created_at: '2026-12-04T00:00:00Z', digest: 'd1', summary: null }],
      total: 1,
      offset: 0,
      limit: 50,
    })
    vi.mocked(api.listHandoffs).mockResolvedValue({
      items: [{ handoff_id: 'h-1', version_id: 'ver-1', version_number: 1, sample_count: 2, created_at: '2026-12-04T00:00:00Z', created_by: 'u' }],
      total: 1,
      offset: 0,
      limit: 20,
    })
  })

  it('exports handoff, previews returned COCO JSON, applies selected changes, and omits forbidden strings', async () => {
    vi.mocked(api.exportHandoff).mockResolvedValue({ task_id: 'task-hoff-1' })
    vi.mocked(api.getOperation).mockResolvedValue({ task_id: 'task-hoff-1', state: 'succeeded', result: {}, progress: null, error: null })
    vi.mocked(api.previewHandoffReturn).mockResolvedValue({
      preview_id: 'prev-1',
      expected_revision: 3,
      rows: [
        { sample_id: 's1', file_name: 'a.jpg', base_revision: 1, current_revision: 1, state: 'ready', added: 1, removed: 0, modified: 0 },
        { sample_id: 's2', file_name: 'b.jpg', base_revision: 1, current_revision: 2, state: 'conflict', reason: '本地样本已修改' },
      ],
    })
    vi.mocked(api.applyHandoffReturn).mockResolvedValue({ applied: 1, job_revision: 4 })

    const wrapper = mount(AnnotationHandoffDrawer, {
      global: { plugins: [i18n] },
      props: { job, selectedSampleIds: ['s1'] },
    })
    await flushPromises()

    expect(wrapper.text()).not.toMatch(/契约|Runtime|binding_id|Generation/)

    await wrapper.findAll('button').find(b => b.text().includes('生成 COCO 交接包'))!.trigger('click')
    await flushPromises()
    expect(api.exportHandoff).toHaveBeenCalledWith('j1', 3, 'ver-1', ['s1'])

    await wrapper.findAll('button').find(b => b.text().includes('导入回传 JSON'))!.trigger('click')
    const fileInput = wrapper.find('input[type="file"]').element as HTMLInputElement
    const file = new File([JSON.stringify({ images: [], categories: [], annotations: [] })], 'return.json', { type: 'application/json' })
    Object.defineProperty(fileInput, 'files', { value: [file], configurable: true })
    await wrapper.find('input[type="file"]').trigger('change')
    await flushPromises()

    expect(wrapper.text()).toContain('可应用 1')
    expect(wrapper.text()).toContain('冲突 1')

    await wrapper.findAll('button').find(b => b.text().includes('应用所选回传'))!.trigger('click')
    await flushPromises()
    expect(api.applyHandoffReturn).toHaveBeenCalledWith('j1', 'h-1', 'prev-1', 3, ['s1'])
    expect(wrapper.emitted('applied')).toHaveLength(1)
  })

  it('supports OBB YOLO-OBB ZIP and semantic mask PNG ZIP labels and pixel diff summary', async () => {
    vi.mocked(api.exportHandoff).mockResolvedValue({ task_id: 'task-hoff-2' })
    vi.mocked(api.getOperation).mockResolvedValue({ task_id: 'task-hoff-2', state: 'succeeded', result: {}, progress: null, error: null })
    vi.mocked(api.previewHandoffReturn).mockResolvedValue({
      preview_id: 'prev-sem',
      expected_revision: 3,
      rows: [
        { sample_id: 's1', file_name: 'm1.png', base_revision: 1, current_revision: 1, state: 'ready', changed_pixels: 120, changed_ratio: 0.25 },
      ],
    })

    const obbWrapper = mount(AnnotationHandoffDrawer, {
      global: { plugins: [i18n] },
      props: { job: { ...job, task_type: 'obb' as const }, selectedSampleIds: [] },
    })
    await flushPromises()
    expect(obbWrapper.text()).toContain('外部 YOLO-OBB 标注交接')
    expect(obbWrapper.text()).toContain('生成 YOLO-OBB 交接包')
    expect(obbWrapper.find('input[type="file"]').attributes('accept')).toBe('.zip,application/zip')
    obbWrapper.unmount()

    const semWrapper = mount(AnnotationHandoffDrawer, {
      global: { plugins: [i18n] },
      props: { job: { ...job, task_type: 'semantic-segmentation' as const }, selectedSampleIds: [] },
    })
    await flushPromises()
    expect(semWrapper.text()).toContain('外部语义掩膜交接')
    expect(semWrapper.text()).toContain('生成语义掩膜交接包')

    await semWrapper.findAll('button').find(b => b.text().includes('导入回传 ZIP'))!.trigger('click')
    const fileInput = semWrapper.find('input[type="file"]').element as HTMLInputElement
    const file = new File(['zip-bytes'], 'masks.zip', { type: 'application/zip' })
    Object.defineProperty(fileInput, 'files', { value: [file], configurable: true })
    await semWrapper.find('input[type="file"]').trigger('change')
    await flushPromises()

    expect(semWrapper.text()).toContain('120 px (25.00%)')
    semWrapper.unmount()
  })
})
