import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import { apiRequest } from '@/shared/api/http-client'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import Select from '@/shared/ui/components/Select.vue'
import { readAnnotationSelection } from '../services/annotation-selection'
import * as api from '../services/annotation.service'
import AnnotationJobPage from './AnnotationJobPage.vue'

vi.mock('../services/annotation.service', () => ({
  getJob: vi.fn(),
  listSamples: vi.fn(),
  retryPreparation: vi.fn(),
  jobPath: vi.fn((id: string) => `/jobs/${id}`),
}))
vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn() }))

const job: api.AnnotationJob = {
  id: 'job', name: 'Assembly', project_id: 'project', task_type: 'detection', state: 'available', revision: 1,
  counts: {}, rules_revision: 1, rules: { categories: [], instructions: '', keypoint_names: [], skeleton: [] },
  source: { kind: 'image_batch' }, updated_at: '',
}

it('opens auto-label from several pages with a short scope URL and restores the workbench on return', async () => {
  setActivePinia(createPinia())
  sessionStorage.clear()
  useSessionStore().currentUser = {
    principal_id: 'operator', scopes: ['annotations:read', 'annotations:write', 'annotations:run', 'models:read'],
  } as never
  const ids = Array.from({ length: 130 }, (_, i) => `sample-${i}`)
  vi.mocked(api.getJob).mockResolvedValue({ ...job, counts: { unannotated: ids.length } })
  vi.mocked(api.listSamples).mockImplementation(async (_, __, offset = 0, options) => {
    const limit = options?.limit ?? 40
    return {
      items: ids.slice(offset, offset + limit).map<api.AnnotationSample>((id, i) => ({
        id, ordinal: offset + i, width: 100, height: 50, file_name: 'same-name.jpg', status: 'unannotated',
        annotation_source: 'none', image_digest: id, revision: 0,
        draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: null },
      })), total: ids.length, offset, limit,
    }
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/annotations/:jobId', component: AnnotationJobPage },
      { path: '/annotations/:jobId/editor/:sampleId', component: { template: '<div />' } },
    ],
  })
  await router.push('/annotations/job')
  const page = mount({ template: '<router-view />' }, {
    global: {
      plugins: [router, i18n],
      stubs: {
        AnnotationImage: true, AnnotationRulesPanel: true, AppendSamplesDrawer: true, AnnotationQualityDrawer: true,
      },
    },
  })
  const click = (label: string) => page.findAll('button').find(button => button.text() === label)!.trigger('click')
  try {
    await flushPromises()
    expect(page.getComponent(PaginationControls).props('limit')).toBe(20)
    page.getComponent(PaginationControls).vm.$emit('update:limit', 40)
    await page.get('button[aria-label="列表视图"]').trigger('click')
    for (const offset of [0, 40, 80]) {
      if (offset) page.getComponent(PaginationControls).vm.$emit('go', offset)
      await flushPromises()
      await click('选择本页')
    }
    expect(page.text()).toContain('已选 120 张')
    await click('自动标注所选')
    await flushPromises()
    const current = router.currentRoute.value
    expect(current.path).toBe('/annotations/job/editor/sample-0')
    expect(current.query.scope).toBe('selected')
    expect(current.query.ids).toBeUndefined()
    expect(readAnnotationSelection('operator', 'job', current.query.selection)).toEqual(ids.slice(0, 120))
    await router.push('/annotations/job')
    await flushPromises()
    expect(page.getComponent(PaginationControls).props('limit')).toBe(40)
    expect(page.getComponent(PaginationControls).props('offset')).toBe(80)
    expect(page.get('button[aria-label="列表视图"]').attributes('aria-pressed')).toBe('true')
  } finally {
    page.unmount()
  }
})

it('retries sample preparation and only reads the sample queue after the job is available', async () => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  sessionStorage.clear()
  useSessionStore().currentUser = { principal_id: 'operator', scopes: ['annotations:read', 'annotations:write'] } as never
  vi.mocked(api.getJob).mockResolvedValueOnce({
    ...job, state: 'preparation_failed',
    preparation: { task_id: 'first', state: 'failed', progress: {}, error: '准备图片时失败' },
  }).mockResolvedValue(job)
  vi.mocked(api.retryPreparation).mockResolvedValue({ task_id: 'retry' })
  vi.mocked(apiRequest).mockResolvedValue({ state: 'succeeded', progress: { percent: 100 }, error: null })
  vi.mocked(api.listSamples).mockResolvedValue({ items: [], total: 0, offset: 0, limit: 40 })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/annotations/:jobId', component: AnnotationJobPage }],
  })
  await router.push('/annotations/job')
  const page = mount(AnnotationJobPage, {
    global: {
      plugins: [router, i18n],
      stubs: { AnnotationRulesPanel: true, AppendSamplesDrawer: true, AnnotationQualityDrawer: true },
    },
  })
  try {
    await flushPromises()
    expect(page.text()).toContain('准备图片时失败')
    expect(api.listSamples).not.toHaveBeenCalled()
    await page.findAll('button').find(button => button.text() === '重新准备样本')!.trigger('click')
    await flushPromises()
    expect(api.retryPreparation).toHaveBeenCalledWith('job', 1)
    expect(apiRequest).toHaveBeenCalledWith('/jobs/job/operations/retry')
    expect(api.listSamples).toHaveBeenCalledOnce()
    expect(page.text()).not.toContain('准备图片时失败')
  } finally {
    page.unmount()
  }
})

it('shows video sources on individual samples and keeps batch names in the workbench tooltip', async () => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  sessionStorage.clear()
  useSessionStore().currentUser = { principal_id: 'operator', scopes: ['annotations:read'] } as never
  vi.mocked(api.getJob).mockResolvedValue({
    ...job, counts: { unannotated: 2, annotated: 1 },
    source: { kind: 'image_batch', video_file_name: 'original.mp4' },
  })
  const sample: api.AnnotationSample = {
    id: 'initial', ordinal: 0, width: 100, height: 50, file_name: 'frame.jpg', image_digest: 'digest', revision: 0,
    status: 'unannotated', annotation_source: 'none', draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: null },
  }
  const zip: api.AnnotationSample = {
    ...sample, id: 'zip', ordinal: 1, file_name: 'extra.jpg', source: { batch_file_name: 'six.zip' },
  }
  const video: api.AnnotationSample = {
    ...sample, id: 'video', ordinal: 2, status: 'annotated', annotation_source: 'manual',
    source: { batch_file_name: 'additional_frames.zip', video_file_name: 'additional.mp4' },
  }
  vi.mocked(api.listSamples).mockImplementation(async (_, status, offset = 0, options) => {
    const items = [sample, zip, video].filter(item => (!status || status === item.status) &&
      (!options?.annotation_source || options.annotation_source === item.annotation_source))
    return { items, total: items.length, offset, limit: 40 }
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/annotations/:jobId', component: AnnotationJobPage }],
  })
  await router.push('/annotations/job')
  const page = mount(AnnotationJobPage, {
    global: {
      plugins: [router, i18n],
      stubs: { AnnotationImage: true, AnnotationRulesPanel: true, AppendSamplesDrawer: true, AnnotationQualityDrawer: true },
    },
  })
  try {
    await flushPromises()
    expect(page.text()).not.toContain('original.mp4')
    expect(page.findAll('.ann-sample-video').map(label => label.text())).toEqual(['additional.mp4'])
    expect(page.text()).not.toContain('.zip')
    expect(page.findAll('.ann-sample-card__name').map(name => name.attributes('title'))).toEqual([
      'frame.jpg', 'extra.jpg\n追加批次 · six.zip', 'frame.jpg\n追加批次 · additional_frames.zip',
    ])
    await page.get('button[aria-label="列表视图"]').trigger('click')
    expect(page.findAll('.ann-sample-video').map(label => label.text())).toEqual(['additional.mp4'])
    await page.findAll('.ann-count-pill').find(item => item.text().startsWith('已标注'))!.trigger('click')
    page.findAllComponents(Select).find(select => select.props('ariaLabel') === '标注来源筛选')!.vm.$emit('update:modelValue', 'manual')
    await flushPromises()
    expect(api.listSamples).toHaveBeenLastCalledWith('job', 'annotated', 0, expect.objectContaining({ annotation_source: 'manual' }))
    expect(page.findAll('tbody tr')).toHaveLength(1)
    expect(page.get('tbody tr').text()).toContain('additional.mp4')
  } finally {
    page.unmount()
  }
})
