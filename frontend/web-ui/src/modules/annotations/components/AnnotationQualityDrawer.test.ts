import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n } from '@/platform/i18n'
import * as api from '../services/annotation.service'
import AnnotationQualityDrawer from './AnnotationQualityDrawer.vue'

vi.mock('../services/annotation.service', async importOriginal => {
  const actual = await importOriginal<typeof import('../services/annotation.service')>()
  return {
    ...actual,
    runQualityCheck: vi.fn(),
  }
})

let wrapper: ReturnType<typeof mount> | undefined

const job = {
  id: 'j1',
  project_id: 'p1',
  name: 'det-job',
  task_type: 'detection',
  state: 'available',
  revision: 2,
  rules_revision: 1,
  rules: {
    categories: [{ id: 0, name: 'bolt', color: '#3385ff', enabled: true, description: '' }],
    keypoint_names: [],
    skeleton: [],
    instructions: '',
  },
  source: { kind: 'image_batch' },
  counts: { annotated: 1 },
  updated_at: '',
} as unknown as api.AnnotationJob

beforeEach(() => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  vi.mocked(api.runQualityCheck).mockResolvedValue({
    summary: {
      scope: 'all',
      total_samples: 2,
      checked_samples: 2,
      status_counts: { annotated: 1, unannotated: 1 },
      disposition_counts: { normal: 2, negative: 0, skipped: 0 },
      empty_ratio: 0,
      skipped_ratio: 0,
      total_objects: 3,
      blocking_count: 1,
      warning_count: 1,
      passed: false,
    },
    category_distribution: [
      { category_id: 0, name: 'bolt', color: '#3385ff', enabled: true, sample_count: 1, object_count: 3 },
    ],
    issues: [
      {
        severity: 'blocking',
        code: 'invalid_category',
        sample_id: 's-1',
        ordinal: 0,
        file_name: 'img1.png',
        object_id: 'obj-9',
        category_id: 99,
        message: '引用了不存在的类别 #99',
        metrics: {},
      },
      {
        severity: 'warning',
        code: 'duplicate_overlap',
        sample_id: 's-1',
        ordinal: 0,
        file_name: 'img1.png',
        object_id: 'obj-2',
        category_id: 0,
        message: '同类「bolt」存在高度重叠框（IoU 0.92）',
        metrics: { iou: 0.92 },
      },
    ],
    total_issues: 2,
    truncated: false,
  })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

it('runs quality check when opened, filters by severity, and navigates to sample with ?object query', async () => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/annotations/j1', component: { template: '<div />' } },
      { path: '/annotations/:jobId/editor/:sampleId?', component: { template: '<div />' } },
    ],
  })
  await router.push('/annotations/j1')
  await router.isReady()

  wrapper = mount(AnnotationQualityDrawer, {
    props: { open: true, job },
    global: {
      plugins: [router, i18n],
      stubs: {
        SideDrawer: {
          template: '<div v-if="open" class="drawer-stub"><slot /><slot name="footer" /></div>',
          props: ['open', 'title', 'closeLabel', 'size', 'plain', 'busy'],
        },
      },
    },
  })
  await flushPromises()

  expect(api.runQualityCheck).toHaveBeenCalledWith('j1', expect.objectContaining({ iou_threshold: 0.85, scope: 'all' }))
  expect(wrapper.text()).toContain('存在阻断问题')
  expect(wrapper.text()).toContain('bolt')
  expect(wrapper.findAll('.ann-qc-issue-row')).toHaveLength(2)

  // 过滤为仅阻断
  await wrapper.find('input[type="radio"][value="blocking"]').setValue()
  expect(wrapper.findAll('.ann-qc-issue-row')).toHaveLength(1)
  expect(wrapper.text()).toContain('引用了不存在的类别 #99')

  // 点击前往定位跳转到样本并附带 ?object=obj-9
  const jumpBtn = wrapper.findAll('button').find(b => b.text().includes('前往定位'))!
  await jumpBtn.trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.fullPath).toBe('/annotations/j1/editor/s-1?object=obj-9')
})
