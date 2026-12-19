import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import * as api from '../services/annotation.service'
import * as autoApi from '../services/auto-annotation.service'
import { readAnnotationSelection, storeAnnotationSelection } from '../services/annotation-selection'
import AnnotationEditorPage from './AnnotationEditorPage.vue'

vi.mock('../services/annotation.service', () => ({
  getJob: vi.fn(),
  listSamples: vi.fn(),
  getSample: vi.fn(),
  saveDraft: vi.fn(),
  getImage: vi.fn(),
  listWorkflowPresets: vi.fn(),
  importWorkflowPreset: vi.fn(),
}))

vi.mock('../services/auto-annotation.service', () => ({
  listAssistSources: vi.fn(),
  listPropagationSources: vi.fn(),
  listSources: vi.fn(),
  predictInteractiveAssist: vi.fn(),
  propagateKeyframe: vi.fn(),
  quickPredictSample: vi.fn(),
}))

let wrapper: ReturnType<typeof mount> | undefined
const draft = { objects: [], disposition: 'normal', reason: '', is_anomalous: null }
const sample = {
  id: 's1',
  ordinal: 0,
  file_name: 'test.jpg',
  width: 100,
  height: 80,
  image_digest: 'digest',
  revision: 3,
  status: 'unannotated',
  annotation_source: 'none',
  draft,
}
const job = {
  id: 'j1',
  project_id: 'p1',
  name: 'Annotation',
  task_type: 'detection',
  state: 'available',
  revision: 5,
  rules_revision: 2,
  rules: {
    categories: [{ id: 0, name: 'bolt', color: '#3385ff', enabled: true, description: '' }],
    instructions: '',
    keypoint_names: [],
    skeleton: [],
  },
  source: { kind: 'image_batch' },
  counts: { unannotated: 1, annotated: 0, skipped: 0 },
  updated_at: '',
}

beforeEach(() => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  useSessionStore().currentUser = {
    principal_id: 'editor',
    scopes: ['annotations:read', 'annotations:write', 'annotations:run', 'workflows:read', 'models:read'],
    project_ids: ['p1'],
  } as never
  vi.mocked(api.getJob).mockResolvedValue(job as never)
  vi.mocked(api.getSample).mockResolvedValue(sample as never)
  vi.mocked(api.listSamples).mockResolvedValue({ items: [sample], total: 1, offset: 0, limit: 40 } as never)
  vi.mocked(api.listWorkflowPresets).mockResolvedValue({ items: [] } as never)
  vi.mocked(autoApi.listAssistSources).mockResolvedValue({ items: [] } as never)
  vi.mocked(autoApi.listPropagationSources).mockResolvedValue({ items: [] } as never)
  vi.mocked(autoApi.listSources).mockResolvedValue({ items: [] } as never)
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  vi.useRealTimers()
})

async function open(path = '/annotations/j1/editor/s1') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/annotations/:jobId/editor/:sampleId?', component: AnnotationEditorPage }],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(
    { template: '<router-view />' },
    {
      global: {
        plugins: [router, i18n],
        stubs: {
          AnnotationCanvas: {
            name: 'AnnotationCanvas',
            props: ['draft', 'selected', 'selectedIds', 'lockedIds', 'showCrosshair'],
            template: '<div />',
            emits: ['change', 'select', 'toggleSelect', 'assistPoint', 'assistBox'],
          },
          AnnotationImage: true,
          AutoAnnotationPanel: {
            name: 'AutoAnnotationPanel', props: ['selectedOnly', 'selectedSamples'], template: '<div />',
          },
        },
      },
    },
  )
  await flushPromises()
  return wrapper
}

it.each([true, false])('locks auto-label selection when the stored scope is available: %s', async found => {
  const ids = Array.from({ length: 450 }, (_, i) => `s${i + 1}`)
  const scope = storeAnnotationSelection('editor', 'j1', ids)
  expect(scope).toBeTruthy()
  expect(readAnnotationSelection('another-user', 'j1', scope)).toEqual([])
  expect(readAnnotationSelection('editor', 'another-job', scope)).toEqual([])
  const reference = found ? scope : 'expired'
  const page = await open(`/annotations/j1/editor/s1?mode=auto&scope=selected&selection=${reference}&ids=ignored`)
  await vi.waitFor(() => expect(page.findComponent({ name: 'AutoAnnotationPanel' }).exists()).toBe(true))
  const panel = page.getComponent({ name: 'AutoAnnotationPanel' })
  expect(panel.props('selectedOnly')).toBe(true)
  expect(panel.props('selectedSamples')).toEqual(found ? ids : [])
})

it('continues to accept older auto-label selection links', async () => {
  const page = await open('/annotations/j1/editor/s1?mode=auto&scope=selected&ids=s1&ids=s8')
  await vi.waitFor(() => expect(page.findComponent({ name: 'AutoAnnotationPanel' }).exists()).toBe(true))
  const panel = page.getComponent({ name: 'AutoAnnotationPanel' })
  expect(panel.props('selectedOnly')).toBe(true)
  expect(panel.props('selectedSamples')).toEqual(['s1', 's8'])
})

it('groups viewport controls beside the filename and keeps sample actions in the footer', async () => {
  const page = await open()
  const caption = page.get('.ann-canvas-caption')
  expect(caption.text()).toContain(sample.file_name)
  expect(caption.findAll('.ann-canvas-caption__actions > *').map(action => action.attributes('aria-label') ?? action.text())).toEqual([
    '缩小', '100%', '放大', '显示标注', '适应视图', '1:1',
  ])

  const footer = page.get('.ann-editor-bottombar')
  expect(footer.findAll('button').map(button => button.text())).toEqual(['上一张', '下一张', '跳过样本'])
  expect(footer.text()).toContain('无目标')
})

it('persists exact sample and rules revisions with manual source, and only acknowledges server success', async () => {
  const page = await open()
  vi.useFakeTimers()
  const changed = { ...draft, disposition: 'negative' }
  vi.mocked(api.saveDraft).mockResolvedValue({ ...sample, revision: 4, status: 'annotated', annotation_source: 'manual', draft: changed } as never)
  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('change', changed)
  await page.vm.$nextTick()
  expect(page.text()).toContain('未保存')
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  expect(api.saveDraft).toHaveBeenCalledWith('j1', 's1', 3, 2, changed, 'manual')
  expect(page.text()).toContain('已保存')
  expect(localStorage.getItem('amvision:annotation:editor:p1:j1:s1:digest')).toBeNull()
})

it('preserves local draft on 409 conflict without losing edits', async () => {
  const page = await open()
  vi.useFakeTimers()
  vi.mocked(api.saveDraft).mockRejectedValue(Object.assign(new Error('revision conflict'), { status: 409 }))
  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('change', { ...draft, disposition: 'negative' })
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  expect(page.text()).toContain('未保存')
  expect(page.text()).toContain('revision conflict')
  expect(localStorage.getItem('amvision:annotation:editor:p1:j1:s1:digest')).not.toBeNull()
})

it('keeps manual defect regions when whole-image prediction returns normal', async () => {
  const region = { id: 'manual-1', category_id: 0, bbox: [5, 5, 20, 20], polygons: [], rle: null, keypoints: [], rotation: 0 }
  const original = { ...draft, is_anomalous: true, objects: [region] }
  vi.mocked(api.getJob).mockResolvedValue({ ...job, task_type: 'anomaly' } as never)
  vi.mocked(api.getSample).mockResolvedValue({ ...sample, draft: original } as never)
  vi.mocked(autoApi.listSources).mockResolvedValue({
    items: [{ deployment_instance_id: 'dep-1', name: '瑕疵部署', labels: [], revision: 'rev-1', ready: true,
      task_type: 'anomaly', runtime_state: 'running', decision_threshold: 0.5 }],
  } as never)
  vi.mocked(autoApi.quickPredictSample).mockResolvedValue({
    sample_id: 's1', draft_revision: 3, rules_revision: 2, objects: [], scores: [], elapsed_ms: 20, warnings: [],
    is_anomalous: false, verdict: 'normal', anomaly_score: 0.4999996, decision_threshold: 0.5,
  })
  const page = await open()
  vi.useFakeTimers()
  await page.findAll('.ui-segment').find(el => el.text().includes('交互式标注'))!.get('input').setValue(true)
  await flushPromises()
  await page.get('button[data-method="quick"]').trigger('click')
  await page.findAll('button').find(b => b.text().includes('一键预测并写入画布'))!.trigger('click')
  await flushPromises()
  expect(autoApi.quickPredictSample).toHaveBeenCalledOnce()
  expect(page.findComponent({ name: 'AnomalyTools' }).props('draft')).toMatchObject(original)
  await vi.advanceTimersByTimeAsync(750)
  expect(api.saveDraft).not.toHaveBeenCalled()
})

it('switches between manual and interactive modes, runs sync quick predict, and writes objects directly to canvas', async () => {
  vi.mocked(autoApi.listSources).mockResolvedValue({
    items: [
      {
        deployment_instance_id: 'dep-1',
        name: '检测部署',
        labels: ['bolt'],
        revision: 'rev-dep',
        ready: true,
        device: 'GPU0',
        runtime_state: 'running',
      },
    ],
  } as never)
  vi.mocked(autoApi.quickPredictSample).mockResolvedValue({
    sample_id: 's1',
    draft_revision: 3,
    rules_revision: 2,
    objects: [{ id: 'pred-1', category_id: 0, bbox: [5, 5, 20, 20], polygons: [], rle: null, keypoints: [], rotation: 0 }],
    scores: [0.91],
    elapsed_ms: 28,
    warnings: [],
  } as never)
  vi.mocked(api.saveDraft).mockResolvedValue({
    ...sample,
    revision: 4,
    status: 'annotated',
    annotation_source: 'interactive',
  } as never)

  const page = await open()
  vi.useFakeTimers()
  await page.findAll('.ui-segment').find(el => el.text().includes('交互式标注'))!.get('input').setValue(true)
  await flushPromises()

  await page.get('button[data-method="quick"]').trigger('click')
  await page.findAll('button').find(b => b.text().includes('一键预测并写入画布'))!.trigger('click')
  await flushPromises()
  expect(autoApi.quickPredictSample).toHaveBeenCalledWith(
    'j1',
    's1',
    expect.objectContaining({ deployment_instance_id: 'dep-1', expected_draft_revision: 3 }),
  )
  const updatedDraft = page.findComponent({ name: 'AnnotationCanvas' }).props('draft') as api.Draft
  expect(updatedDraft.objects).toHaveLength(1)

  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  expect(api.saveDraft).toHaveBeenCalledWith(
    'j1',
    's1',
    3,
    2,
    expect.objectContaining({ objects: [expect.objectContaining({ category_id: 0 })] }),
    'interactive',
  )
})

it('skips and resumes a populated sample using single bottombar button without deleting its objects', async () => {
  const content = { ...draft, objects: [{ id: 'box', category_id: 0, bbox: [1, 2, 10, 20], polygons: [], rle: null, keypoints: [], rotation: 0 }] }
  vi.mocked(api.getSample).mockResolvedValue({ ...sample, draft: content } as never)
  const page = await open()
  vi.useFakeTimers()

  expect(page.findAll('button').filter(b => b.text() === '跳过样本')).toHaveLength(1)
  expect(page.find('.ann-editor-bottombar').text()).toContain('跳过样本')
  expect(page.find('.ann-right-panel').text()).not.toContain('跳过样本')

  await page.findAll('button').find(b => b.text() === '跳过样本')!.trigger('click')
  await page.find('textarea').setValue('模糊')
  await page.findAll('button').find(b => b.text() === '保存跳过原因')!.trigger('click')
  vi.mocked(api.saveDraft).mockResolvedValue({
    ...sample,
    revision: 4,
    status: 'skipped',
    draft: { ...content, disposition: 'skipped', reason: '模糊' },
  } as never)
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  expect(vi.mocked(api.saveDraft).mock.calls[0][4]).toMatchObject({ objects: content.objects, disposition: 'skipped', reason: '模糊' })

  await page.findAll('button').find(b => b.text() === '取消跳过')!.trigger('click')
  vi.mocked(api.saveDraft).mockResolvedValue({ ...sample, revision: 5, status: 'annotated', draft: content } as never)
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  expect(vi.mocked(api.saveDraft).mock.calls[1]).toEqual(['j1', 's1', 4, 2, content, 'manual'])
})

it('resolves an object conflict against the newly read revision without silent replacement', async () => {
  const box = { id: 'box', category_id: 0, bbox: [1, 2, 10, 20], polygons: [], rle: null, keypoints: [], rotation: 0 }
  const base = { ...draft, objects: [box] }
  const local = { ...draft, objects: [{ ...box, bbox: [3, 2, 10, 20] }] }
  const server = { ...draft, objects: [{ ...box, bbox: [5, 2, 10, 20] }] }
  vi.mocked(api.getSample).mockResolvedValue({ ...sample, draft: base } as never)
  const page = await open()
  vi.useFakeTimers()
  vi.mocked(api.saveDraft).mockRejectedValueOnce(Object.assign(new Error('conflict'), { status: 409 }))
  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('change', local)
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  vi.mocked(api.getSample).mockResolvedValue({ ...sample, revision: 4, draft: server } as never)
  await page.findAll('button').find(b => b.text() === '核对修订冲突')!.trigger('click')
  await flushPromises()
  const confirm = page.findAll('button').find(b => b.text() === '合并到编辑器')!
  expect(confirm.attributes('disabled')).toBeDefined()
  await page.find('input[type="radio"][value="local"]').setValue()
  vi.mocked(api.saveDraft).mockResolvedValue({ ...sample, revision: 5, draft: local } as never)
  await confirm.trigger('click')
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  expect(vi.mocked(api.saveDraft).mock.calls[1]).toEqual(['j1', 's1', 4, 2, local, 'manual'])
  expect(page.text()).toContain('已保存')
})

it('does not label a failed initial read as saved', async () => {
  vi.mocked(api.getSample).mockRejectedValue(new Error('offline'))
  const page = await open()
  expect(page.text()).toContain('offline')
  expect(page.text()).not.toContain('已保存')
})

it('keeps retained recovery content protected until it is resolved or explicitly discarded', async () => {
  localStorage.setItem('amvision:annotation:editor:p1:j1:s1:digest', JSON.stringify({ revision: 3, base: draft, draft: { ...draft, disposition: 'negative' } }))
  const page = await open()
  vi.useFakeTimers()
  expect(page.text()).toContain('待核对草稿')
  expect(page.text()).not.toContain('已保存')
  await page.findAll('button').find(b => b.text() === '保留并关闭')!.trigger('click')
  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('change', { ...draft, disposition: 'skipped', reason: 'other' })
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  expect(api.saveDraft).not.toHaveBeenCalled()
  expect(JSON.parse(localStorage.getItem('amvision:annotation:editor:p1:j1:s1:digest')!).draft.disposition).toBe('negative')
})

it('assigns image-level label with classification card and shortcut key', async () => {
  vi.mocked(api.getJob).mockResolvedValue({
    ...job,
    task_type: 'classification',
    rules: { ...job.rules, categories: [{ id: 2, name: 'nut', color: '#00a36c', shortcut: '2', enabled: true, description: '' }] },
  } as never)
  const page = await open()
  vi.useFakeTimers()
  vi.mocked(api.saveDraft).mockResolvedValue({
    ...sample,
    revision: 4,
    status: 'annotated',
    draft: { objects: [{ id: 'cls', category_id: 2, bbox: null, polygons: [], rle: null, keypoints: [], rotation: 0 }], disposition: 'normal', reason: '', is_anomalous: null },
  } as never)
  await page.get('.annotation-editor').trigger('keydown', { key: '2' })
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  expect(api.saveDraft).toHaveBeenCalledWith(
    'j1',
    's1',
    3,
    2,
    expect.objectContaining({
      objects: [expect.objectContaining({ category_id: 2 })],
    }),
    'manual',
  )
})

it('changes a saved class via its custom shortcut and clears it via Delete', async () => {
  const original = { id: 'saved-class', category_id: 0, bbox: null, polygons: [], rle: null, keypoints: [], rotation: 0 }
  vi.mocked(api.getJob).mockResolvedValue({
    ...job,
    task_type: 'classification',
    rules: { ...job.rules, categories: [...job.rules.categories, { id: 2, name: 'nut', color: '#00a36c', shortcut: 'N', enabled: true, description: '' }] },
  } as never)
  vi.mocked(api.getSample).mockResolvedValue({ ...sample, draft: { ...draft, objects: [original] } } as never)
  vi.mocked(api.saveDraft).mockImplementation(async (_job, _sample, revision, _rules, content) => ({
    ...sample, revision: revision + 1, draft: content,
  }) as never)

  const page = await open()
  const editor = page.get('.annotation-editor')
  expect(page.get('.ann-classify-card.is-selected').text()).toContain('bolt')
  await editor.trigger('keydown', { key: 'n', ctrlKey: true })
  expect(page.get('.ann-classify-card.is-selected').text()).toContain('bolt')
  await editor.trigger('keydown', { key: 'n' })
  expect(page.get('.ann-classify-card.is-selected').text()).toContain('nut')
  await editor.trigger('keydown', { key: 's', ctrlKey: true })
  await flushPromises()
  expect(api.saveDraft).toHaveBeenLastCalledWith('j1', 's1', 3, 2, { ...draft, objects: [{ ...original, category_id: 2 }] }, 'manual')

  await editor.trigger('keydown', { key: 'Delete' })
  expect(page.find('.ann-classify-card.is-selected').exists()).toBe(false)
  await editor.trigger('keydown', { key: 's', ctrlKey: true })
  await flushPromises()
  expect(api.saveDraft).toHaveBeenLastCalledWith('j1', 's1', 4, 2, draft, 'manual')
})

it('aborts in-flight interactive assist prediction when switching samples and discards late responses', async () => {
  vi.mocked(autoApi.listAssistSources).mockResolvedValue({
    items: [
      {
        kind: 'workflow-app',
        workflow_runtime_id: 'rt-1',
        application_id: 'app-1',
        name: 'SAM3 交互',
        workflow_app_version_id: 'ver-1',
        display_version: 'v1',
        revision_id: 'rev-1',
        generation: 1,
        worker_epoch: 'epoch-1',
        runtime_state: 'running',
        image_inputs: [{ binding_id: 'image', label: '图像', payload_type_id: 'image-ref.v1' }],
        prompt_inputs: [{ binding_id: 'prompts', label: '提示', payload_type_id: 'prompt-regions.v1' }],
        text_inputs: [],
        outputs: [{ binding_id: 'regions', label: '区域', payload_type_id: 'regions.v1' }],
        ready: true,
        revision: 'b'.repeat(64),
      },
    ],
  } as never)

  let capturedSignal: AbortSignal | undefined
  let resolveSlowCall!: (val: unknown) => void
  vi.mocked(autoApi.predictInteractiveAssist).mockImplementation((_job, _sample, _body, signal) => {
    capturedSignal = signal
    return new Promise(resolve => {
      resolveSlowCall = resolve
    }) as never
  })

  const s2 = { ...sample, id: 's2', ordinal: 1, file_name: 's2.jpg' }
  const page = await open()

  await page.findAll('.ui-segment').find(el => el.text().includes('交互式标注'))!.get('input').setValue(true)
  await flushPromises()
  await page.get('button[data-method="sam"]').trigger('click')
  await page.findAll('button').find(b => b.text().includes('开始点选/框选交互'))!.trigger('click')
  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('assistPoint', { x: 10, y: 12, label: 'positive' })
  await page.vm.$nextTick()
  expect(capturedSignal?.aborted).toBe(false)

  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('assistPoint', { x: 12, y: 14, label: 'negative' })
  await flushPromises()
  expect(autoApi.predictInteractiveAssist).toHaveBeenCalledTimes(1)
  // 切换到下一张样本后应立即 abort 旧请求并清空预览
  vi.mocked(api.getSample).mockResolvedValueOnce(s2 as never)
  await page.findComponent({ name: 'EditorSampleQueue' }).vm.$emit('selectSample', 's2')
  await flushPromises()
  expect(capturedSignal?.aborted).toBe(true)

  // 迟到响应到达 s2 时不得污染当前样本预览或草稿
  resolveSlowCall({
    sample_id: 's1',
    draft_revision: 3,
    rules_revision: 2,
    source_revision: 'b'.repeat(64),
    worker_epoch: 'epoch-1',
    elapsed_ms: 40,
    objects: [{ id: 'late-obj', category_id: 0, bbox: [1, 1, 10, 10], polygons: [], rle: null, keypoints: [], rotation: 0 }],
    scores: [0.9],
    warnings: [],
  })
  await flushPromises()
  expect(autoApi.predictInteractiveAssist).toHaveBeenCalledTimes(1)
  expect(page.findAll('button').some(b => b.text().includes('采纳到草稿'))).toBe(false)
})

it('shows rules conflict warning and blocks picking local objects whose category was disabled', async () => {
  const box = { id: 'box-disabled', category_id: 0, bbox: [1, 2, 10, 20], polygons: [], rle: null, keypoints: [], rotation: 0 }
  const localDraft = { ...draft, objects: [box] }
  const serverDraft = { ...draft, objects: [] }
  const page = await open()
  vi.useFakeTimers()
  vi.mocked(api.saveDraft).mockRejectedValueOnce(Object.assign(new Error('rules changed'), { status: 409 }))
  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('change', localDraft)
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()

  vi.mocked(api.getSample).mockResolvedValue({ ...sample, revision: 4, draft: serverDraft } as never)
  vi.mocked(api.getJob).mockResolvedValue({
    ...job,
    rules_revision: 3,
    rules: { ...job.rules, categories: [{ id: 0, name: 'bolt', color: '#3385ff', enabled: false, description: '' }] },
  } as never)
  await page.findAll('button').find(b => b.text() === '核对修订冲突')!.trigger('click')
  await flushPromises()

  expect(page.text()).toContain('作业标注规则已从 r2 变更为 r3')
  expect(page.text()).toContain('类别已失效')
  const localRadio = page.find('input[type="radio"][value="local"]').element as HTMLInputElement
  expect(localRadio.disabled).toBe(true)
})

it('supports crosshair toggle, Ctrl+D clamped duplicate, session lock, multi-select batch ops, and ?object preselection', async () => {
  const b1 = { id: 'obj-1', category_id: 1, bbox: [85, 65, 12, 12] as [number, number, number, number], polygons: [], rle: null, keypoints: [], rotation: 0 }
  const b2 = { id: 'obj-2', category_id: 1, bbox: [10, 10, 15, 15] as [number, number, number, number], polygons: [], rle: null, keypoints: [], rotation: 0 }
  vi.mocked(api.getJob).mockResolvedValue({
    ...job,
    rules: {
      ...job.rules,
      categories: [
        { id: 0, name: 'bolt', color: '#3385ff', shortcut: '1', enabled: true, description: '' },
        { id: 1, name: 'nut', color: '#22c55e', shortcut: '2', enabled: true, description: '' },
      ],
    },
  } as never)
  vi.mocked(api.getSample).mockResolvedValue({ ...sample, draft: { ...draft, objects: [b1, b2] } } as never)

  const page = await open('/annotations/j1/editor/s1?object=obj-1')
  vi.useFakeTimers()

  const canvasComp = page.findComponent({ name: 'AnnotationCanvas' })
  expect(canvasComp.props('selected')).toBe('obj-1')
  expect(canvasComp.props('showCrosshair')).toBe(false)

  await page.get('.annotation-editor').trigger('keydown', { key: 'x' })
  expect(canvasComp.props('showCrosshair')).toBe(true)

  vi.mocked(api.saveDraft).mockImplementation(async (_j, _s, rev, _rr, nextDraft) => ({
    ...sample,
    revision: rev + 1,
    draft: nextDraft,
  }) as never)
  await page.get('.annotation-editor').trigger('keydown', { key: 'd', ctrlKey: true })
  await page.vm.$nextTick()
  const afterDup = canvasComp.props('draft') as api.Draft
  expect(afterDup.objects).toHaveLength(3)
  const duplicated = afterDup.objects[2]!
  expect(duplicated.bbox![0] + duplicated.bbox![2]).toBeLessThanOrEqual(100)
  expect(duplicated.bbox![1] + duplicated.bbox![3]).toBeLessThanOrEqual(80)

  const lockBtns = page.findAll('button[aria-label="锁定对象"]')
  await lockBtns[0]!.trigger('click')
  expect(canvasComp.props('lockedIds') as string[]).toContain('obj-1')
  const delBtns = page.findAll('button[aria-label="删除对象"]')
  expect(delBtns[0]!.attributes('disabled')).toBeDefined()

  const checks = page.findAll('.ann-object-row__check')
  await checks[0]!.setValue(true)
  await checks[1]!.setValue(true)
  await page.vm.$nextTick()
  await page.findAll('button').find(b => b.text() === '批量改类')!.trigger('click')
  const afterReclass = canvasComp.props('draft') as api.Draft
  expect(afterReclass.objects.find(o => o.id === 'obj-1')!.category_id).toBe(1)
  expect(afterReclass.objects.find(o => o.id === 'obj-2')!.category_id).toBe(0)

  await page.findAll('button').find(b => b.text() === '批量删除')!.trigger('click')
  const afterBatchDel = canvasComp.props('draft') as api.Draft
  expect(afterBatchDel.objects.some(o => o.id === 'obj-1')).toBe(true)
  expect(afterBatchDel.objects.some(o => o.id === 'obj-2')).toBe(false)
})

it('navigates within active queue filter without reloading job or unmounting canvas', async () => {
  const s7 = { ...sample, id: 's7', ordinal: 6, file_name: 's7.jpg', status: 'annotated' }
  const s8 = { ...sample, id: 's8', ordinal: 7, file_name: 's8.jpg', status: 'unannotated', draft }
  vi.mocked(api.listSamples).mockImplementation(async (_jobId, statusFilter) => {
    if (statusFilter === 'unannotated') {
      return { items: [s7, s8], total: 2, offset: 0, limit: 40 } as never
    }
    return { items: [sample, s7, s8], total: 8, offset: 0, limit: 40 } as never
  })
  vi.mocked(api.getSample).mockImplementation(async (_jobId, sampleId) => {
    return (sampleId === 's8' ? s8 : s7) as never
  })

  const page = await open('/annotations/j1/editor/s7?status=unannotated')
  expect(page.text()).toContain('1 / 2')
  const prevBtn = page.findAll('button').find(b => b.text().includes('上一张'))!
  const nextBtn = page.findAll('button').find(b => b.text().includes('下一张'))!
  expect(prevBtn.attributes('disabled')).toBeDefined()
  expect(nextBtn.attributes('disabled')).toBeUndefined()

  const canvasBeforeSwitch = page.findComponent({ name: 'AnnotationCanvas' }).vm
  await page.get('.annotation-editor').trigger('keydown', { key: 'ArrowRight' })
  await flushPromises()
  expect(page.text()).toContain('s8.jpg')
  expect(page.text()).toContain('2 / 2')
  expect(vi.mocked(api.getJob)).toHaveBeenCalledTimes(1)
  expect(page.findComponent({ name: 'AnnotationCanvas' }).vm).toBe(canvasBeforeSwitch)
})

it('translates edge-adjacent polygon and hole uniformly on Ctrl+D without vertex squashing', async () => {
  const polyObj = {
    id: 'poly-1',
    category_id: 0,
    bbox: null,
    polygons: [[92, 72, 98, 72, 98, 78, 92, 78]],
    holes: [[94, 74, 96, 74, 96, 76, 94, 76]],
    rle: null,
    keypoints: [],
    rotation: 0,
  }
  vi.mocked(api.getJob).mockResolvedValue({ ...job, task_type: 'segmentation' } as never)
  vi.mocked(api.getSample).mockResolvedValue({ ...sample, draft: { ...draft, objects: [polyObj] } } as never)

  const page = await open('/annotations/j1/editor/s1?object=poly-1')
  vi.useFakeTimers()
  await page.get('.annotation-editor').trigger('keydown', { key: 'd', ctrlKey: true })
  await page.vm.$nextTick()

  const segTools = page.findComponent({ name: 'InstanceSegmentationTools' })
  const nextDraft = segTools.props('draft') as api.Draft
  expect(nextDraft.objects).toHaveLength(2)
  expect(nextDraft.objects[1]!.polygons[0]).toEqual([80, 60, 86, 60, 86, 66, 80, 66])
  expect(nextDraft.objects[1]!.holes?.[0]).toEqual([82, 62, 84, 62, 84, 64, 82, 64])
})
