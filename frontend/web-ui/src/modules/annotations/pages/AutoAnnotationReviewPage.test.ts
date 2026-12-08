import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import * as baseApi from '../services/annotation.service'
import * as autoApi from '../services/auto-annotation.service'
import AutoAnnotationReviewPage from './AutoAnnotationReviewPage.vue'

vi.mock('../services/annotation.service', async importOriginal => {
  const actual = await importOriginal<typeof baseApi>()
  return {
    ...actual,
    getJob: vi.fn(),
    saveDraft: vi.fn(),
    getImage: vi.fn(),
  }
})

vi.mock('../services/auto-annotation.service', () => ({
  getRun: vi.fn(),
  runSamples: vi.fn(),
  decideCandidates: vi.fn(),
  bulkDecideCandidates: vi.fn(),
}))

let wrapper: ReturnType<typeof mount> | undefined

const job = {
  id: 'j1',
  project_id: 'p1',
  name: '审阅闭环测试',
  task_type: 'detection' as const,
  state: 'available',
  revision: 4,
  rules_revision: 2,
  rules: {
    categories: [{ id: 0, name: 'bolt', color: '#3385ff', enabled: true, description: '' }],
    instructions: '',
    keypoint_names: [],
    skeleton: [],
  },
  source: { kind: 'image_batch' as const },
  counts: { unannotated: 2 },
  updated_at: '',
}

const run: autoApi.AutoAnnotationRun = {
  id: 'run-1',
  task_id: 'task-1',
  mode: 'batch',
  state: 'succeeded',
  source: {
    deployment_instance_id: 'dep-1',
    name: '零件检测-工作站',
    model_version_id: 'mv-1',
    model_build_id: null,
    labels: ['bolt'],
    revision: 'b'.repeat(64),
    ready: true,
    device: 'CPU',
    backend: 'onnx',
    runtime_state: 'running',
  },
  created_at: '2026-12-04T11:00:00Z',
  error: null,
  score_threshold: 0.3,
  category_mapping: { 0: 0 },
  zero_candidates: 1,
  candidate_counts: { total: 2, pending: 2, accepted: 0, rejected: 0, stale: 0 },
  counts: { total: 2, succeeded: 2, failed: 0, unfinished: 0, cancelled: 0 },
}

const candidateSample: autoApi.AutoAnnotationSample = {
  sample_id: 's1',
  file_name: 'img1.jpg',
  ordinal: 0,
  width: 200,
  height: 150,
  draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: null },
  revision: 0,
  state: 'succeeded',
  attempts: 1,
  error: null,
  elapsed_ms: 42,
  candidates: [
    {
      id: 'cand-1',
      object: { id: 'cand-1', category_id: 0, bbox: [10, 10, 50, 50], polygons: [], rle: null, keypoints: [], rotation: 0 },
      model_label: 'bolt',
      score: 0.91,
      score_kind: 'confidence',
      state: 'pending',
    },
  ],
}

const zeroSample: autoApi.AutoAnnotationSample = {
  sample_id: 's2',
  file_name: 'empty.jpg',
  ordinal: 1,
  width: 200,
  height: 150,
  draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: null },
  revision: 0,
  state: 'succeeded',
  attempts: 1,
  error: null,
  elapsed_ms: 18,
  candidates: [],
}

beforeEach(() => {
  vi.resetAllMocks()
  if (typeof globalThis.ResizeObserver === 'undefined') {
    vi.stubGlobal(
      'ResizeObserver',
      class ResizeObserver {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    )
  }
  setActivePinia(createPinia())
  useSessionStore().currentUser = {
    principal_id: 'annotator',
    scopes: ['annotations:read', 'annotations:write'],
    project_ids: ['p1'],
  } as never
  vi.mocked(baseApi.getJob).mockResolvedValue(job as never)
  vi.mocked(baseApi.getImage).mockRejectedValue(new Error('no image in jsdom'))
  vi.mocked(autoApi.getRun).mockResolvedValue(run)
  vi.mocked(autoApi.runSamples).mockResolvedValue({ items: [candidateSample, zeroSample], total: 2 })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

async function openReview() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/annotations/:jobId/auto-label/runs/:runId/review', component: AutoAnnotationReviewPage },
      { path: '/annotations/:jobId/auto-label/runs/:runId', component: { template: '<div />' } },
      { path: '/annotations/:jobId/samples/:sampleId', component: { template: '<div />' } },
      { path: '/annotations/:jobId/auto-label', component: { template: '<div />' } },
    ],
  })
  await router.push('/annotations/j1/auto-label/runs/run-1/review')
  await router.isReady()
  wrapper = mount(
    { template: '<router-view />' },
    {
      global: {
        plugins: [router, i18n],
        stubs: { AnnotationImage: true },
      },
    },
  )
  await flushPromises()
  return wrapper
}

it('accepts current sample candidates, runs bulk accept with conflict summary, and marks zero-candidate negative', async () => {
  vi.mocked(autoApi.decideCandidates).mockResolvedValue({ revision: 1, state: 'accepted' })
  vi.mocked(autoApi.bulkDecideCandidates).mockResolvedValue({
    action: 'accept',
    processed_samples: 2,
    succeeded_samples: 1,
    conflicted_samples: 1,
    failed_samples: 0,
    skipped_samples: 0,
    applied_candidates: 1,
    items: [
      { sample_id: 's1', file_name: 'img1.jpg', status: 'succeeded', candidate_count: 1, error: null },
      { sample_id: 's2', file_name: 'manual.jpg', status: 'conflict', candidate_count: 1, error: '样本草稿已更新' },
    ],
  })
  vi.mocked(baseApi.saveDraft).mockResolvedValue({} as never)

  const page = await openReview()
  const acceptAllBtn = page.findAll('button').find(btn => btn.text().includes('接受当前图全部'))!
  await acceptAllBtn.trigger('click')
  await flushPromises()
  expect(autoApi.decideCandidates).toHaveBeenCalledWith('j1', 'run-1', candidateSample, ['cand-1'], 'accept')

  const bulkTrigger = page.findAll('button').find(btn => btn.text().includes('接受筛选结果（转草稿）'))!
  await bulkTrigger.trigger('click')
  await flushPromises()
  const confirmBulk = page.findAll('button').find(btn => btn.text() === '确认一键转草稿')!
  await confirmBulk.trigger('click')
  await flushPromises()
  expect(autoApi.bulkDecideCandidates).toHaveBeenCalled()
  expect(page.text()).toContain('写入 1 张样本（1 个候选），冲突 1 张')
  expect(page.text()).toContain('manual.jpg')

  // 切换到零候选样本并标为无目标（空图）。
  const nextBtn = page.findAll('button').find(btn => btn.text() === '下一张')!
  await nextBtn.trigger('click')
  await flushPromises()
  expect(page.text()).toContain('模型未发现目标（0 个候选）')

  const negativeBtn = page.findAll('button').find(btn => btn.text().includes('标为无目标（空图）'))!
  await negativeBtn.trigger('click')
  await flushPromises()
  expect(baseApi.saveDraft).toHaveBeenCalledWith(
    'j1',
    's2',
    0,
    2,
    expect.objectContaining({ disposition: 'negative' }),
  )
})

it('renders nullable scores as 未提供分数 and renders SVG polygon overlays for segmentation workflow-app runs', async () => {
  const createObjUrl = vi.fn(() => 'blob:mock-image-url')
  const revokeObjUrl = vi.fn()
  const origCreate = URL.createObjectURL
  const origRevoke = URL.revokeObjectURL
  URL.createObjectURL = createObjUrl
  URL.revokeObjectURL = revokeObjUrl
  vi.mocked(baseApi.getJob).mockResolvedValue({
    ...job,
    task_type: 'segmentation',
  } as never)
  vi.mocked(baseApi.getImage).mockResolvedValue(new Blob(['png'], { type: 'image/png' }) as never)
  vi.mocked(autoApi.getRun).mockResolvedValue({
    ...run,
    score_threshold: null,
    image_input: 'image_in',
    output_binding: 'regions_out',
    source: {
      kind: 'workflow-app',
      workflow_runtime_id: 'wf-rt-1',
      name: 'SAM3 文本分割',
      display_version: 'v2',
      revision: 'c'.repeat(64),
      ready: true,
      runtime_state: 'running',
    },
  })
  vi.mocked(autoApi.runSamples).mockResolvedValue({
    total: 1,
    items: [
      {
        ...candidateSample,
        candidates: [
          {
            id: 'cand-seg-1',
            object: {
              id: 'cand-seg-1',
              category_id: 0,
              bbox: [10, 10, 50, 40],
              polygons: [[10, 10, 60, 10, 60, 50, 10, 50]],
              rle: null,
              keypoints: [],
              rotation: 0,
            },
            model_label: 'bolt',
            score: null,
            score_kind: null,
            state: 'pending',
          },
        ],
      },
    ],
  })

  try {
    const page = await openReview()
    expect(page.text()).toContain('未提供分数')
    const polygon = page.find('svg.ann-review-overlay polygon')
    expect(polygon.exists()).toBe(true)
    expect(polygon.attributes('points')).toBe('10,10 60,10 60,50 10,50')

    const infoTab = page.findAll('[role="tab"]').find(el => el.text().includes('运行信息'))!
    await infoTab.trigger('click')
    await flushPromises()
    expect(page.text()).toContain('应用名称')
    expect(page.text()).toContain('SAM3 文本分割')
    expect(page.text()).toContain('v2')
    expect(page.text()).toContain('未限制')
  } finally {
    URL.createObjectURL = origCreate
    URL.revokeObjectURL = origRevoke
  }
})

it('renders OBB rotated rects and Pose keypoints/skeleton overlays', async () => {
  const createObjUrl = vi.fn(() => 'blob:mock-pose-obb')
  const revokeObjUrl = vi.fn()
  const origCreate = URL.createObjectURL
  const origRevoke = URL.revokeObjectURL
  URL.createObjectURL = createObjUrl
  URL.revokeObjectURL = revokeObjUrl
  vi.mocked(baseApi.getImage).mockResolvedValue(new Blob(['png'], { type: 'image/png' }) as never)
  vi.mocked(autoApi.getRun).mockResolvedValue(run)

  try {
    // OBB 旋转框渲染验证
    vi.mocked(baseApi.getJob).mockResolvedValue({ ...job, task_type: 'obb' } as never)
    vi.mocked(autoApi.runSamples).mockResolvedValue({
      total: 1,
      items: [
        {
          ...candidateSample,
          candidates: [
            {
              id: 'cand-obb-1',
              object: { id: 'cand-obb-1', category_id: 0, bbox: [40, 45, 20, 10], polygons: [], rle: null, keypoints: [], rotation: 30 },
              model_label: 'bolt',
              score: 0.9,
              score_kind: 'confidence',
              state: 'pending',
            },
          ],
        },
      ],
    })
    const obbPage = await openReview()
    const obbRect = obbPage.find('svg.ann-review-overlay g.ann-cand-shape rect')
    expect(obbRect.exists()).toBe(true)
    expect(obbRect.attributes('transform')).toBe('rotate(30 50 50)')
    obbPage.unmount()

    // Pose 关键点与骨架连线渲染验证
    vi.mocked(baseApi.getJob).mockResolvedValue({
      ...job,
      task_type: 'pose',
      rules: { ...job.rules, keypoint_names: ['head', 'tail'], skeleton: [[0, 1]] },
    } as never)
    vi.mocked(autoApi.runSamples).mockResolvedValue({
      total: 1,
      items: [
        {
          ...candidateSample,
          candidates: [
            {
              id: 'cand-pose-1',
              object: {
                id: 'cand-pose-1',
                category_id: 0,
                bbox: [10, 10, 80, 80],
                polygons: [],
                rle: null,
                keypoints: [[20, 20, 2], [60, 60, 1]],
                rotation: 0,
              },
              model_label: 'bolt',
              score: 0.88,
              score_kind: 'confidence',
              state: 'pending',
            },
          ],
        },
      ],
    })
    const posePage = await openReview()
    expect(posePage.findAll('svg.ann-review-overlay line').length).toBeGreaterThanOrEqual(1)
    expect(posePage.findAll('svg.ann-review-overlay circle').length).toBeGreaterThanOrEqual(2)
  } finally {
    URL.createObjectURL = origCreate
    URL.revokeObjectURL = origRevoke
  }
})

it('switches queue sort to hard-sample ordering and displays minimum sample score', async () => {
  vi.mocked(autoApi.runSamples).mockResolvedValue({
    items: [{ ...candidateSample, min_score: 0.42 }, zeroSample],
    total: 2,
  })
  const page = await openReview()
  const expandBtn = page.find('button[aria-label="展开样本队列"]')
  if (expandBtn.exists()) {
    await expandBtn.trigger('click')
    await flushPromises()
  }
  expect(page.text()).toContain('最低 42%')

  await page.get('button[aria-label="队列排序"]').trigger('click')
  const lowOption = Array.from(document.body.querySelectorAll('[role="option"], button')).find(el =>
    el.textContent?.includes('低置信度优先'),
  ) as HTMLElement | undefined
  expect(lowOption).toBeTruthy()
  lowOption!.click()
  await flushPromises()

  expect(autoApi.runSamples).toHaveBeenLastCalledWith('j1', 'run-1', 0, 20, '', 'lowest_confidence')
})
