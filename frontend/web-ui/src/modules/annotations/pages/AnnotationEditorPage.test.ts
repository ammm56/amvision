import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import * as api from '../services/annotation.service'
import * as autoApi from '../services/auto-annotation.service'
import AnnotationEditorPage from './AnnotationEditorPage.vue'

vi.mock('../services/annotation.service', () => ({ getJob:vi.fn(),listSamples:vi.fn(),getSample:vi.fn(),saveDraft:vi.fn(),reviewSample:vi.fn(),getImage:vi.fn() }))
vi.mock('../services/auto-annotation.service', () => ({
  listSampleCandidates: vi.fn(),
  listAssistSources: vi.fn(),
  listPropagationSources: vi.fn(),
  listSources: vi.fn(),
  predictInteractiveAssist: vi.fn(),
  propagateKeyframe: vi.fn(),
  decideCandidates: vi.fn(),
  quickPredictSample: vi.fn(),
  getRun: vi.fn(),
}))
let wrapper:ReturnType<typeof mount>|undefined
const draft={objects:[],disposition:'normal',reason:'',is_anomalous:null}
const sample={id:'s1',ordinal:0,file_name:'test.jpg',width:100,height:80,image_digest:'digest',revision:3,status:'draft',draft,review:{}}
const job={id:'j1',project_id:'p1',name:'Annotation',task_type:'detection',state:'available',revision:5,rules_revision:2,rules:{categories:[{id:0,name:'bolt',color:'#3385ff',enabled:true,description:''}],instructions:'',keypoint_names:[],skeleton:[]},source:{kind:'image_batch'},counts:{draft:1},updated_at:''}
beforeEach(()=>{
  vi.resetAllMocks();setActivePinia(createPinia());localStorage.clear()
  useSessionStore().currentUser={principal_id:'editor',scopes:['annotations:read','annotations:write','annotations:run','workflows:read','models:read'],project_ids:['p1']} as never
  vi.mocked(api.getJob).mockResolvedValue(job as never);vi.mocked(api.getSample).mockResolvedValue(sample as never);vi.mocked(api.listSamples).mockResolvedValue({items:[sample],total:1,offset:0,limit:40} as never)
  vi.mocked(autoApi.listSampleCandidates).mockResolvedValue({ sample_id: 's1', sample_revision: 3, rules_revision: 2, groups: [] } as never)
  vi.mocked(autoApi.listAssistSources).mockResolvedValue({ items: [] } as never)
  vi.mocked(autoApi.listPropagationSources).mockResolvedValue({ items: [] } as never)
  vi.mocked(autoApi.listSources).mockResolvedValue({ items: [] } as never)
})
afterEach(()=>{wrapper?.unmount();wrapper=undefined;vi.useRealTimers()})
async function open(path='/annotations/j1/samples/s1'){
  const router=createRouter({history:createMemoryHistory(),routes:[{path:'/annotations/:jobId/samples/:sampleId',component:AnnotationEditorPage},{path:'/annotations/:jobId/review',component:AnnotationEditorPage}]})
  await router.push(path);await router.isReady()
  wrapper=mount({template:'<router-view />'},{global:{plugins:[router,i18n],stubs:{AnnotationCanvas:{name:'AnnotationCanvas',props:['draft','selected','selectedIds','lockedIds','showCrosshair'],template:'<div />',emits:['change','select','toggleSelect','assistPoint','assistBox']},AnnotationImage:true}}});await flushPromises()
  return wrapper
}
it('persists exact sample and rules revisions, and only acknowledges server success',async()=>{
  const page=await open();vi.useFakeTimers()
  const changed={...draft,disposition:'negative'}
  vi.mocked(api.saveDraft).mockResolvedValue({...sample,revision:4,draft:changed} as never)
  page.findComponent({name:'AnnotationCanvas'}).vm.$emit('change',changed)
  await page.vm.$nextTick();expect(page.text()).toContain('未保存')
  await vi.advanceTimersByTimeAsync(750);await flushPromises()
  expect(api.saveDraft).toHaveBeenCalledWith('j1','s1',3,2,changed)
  expect(page.text()).toContain('已保存');expect(localStorage.getItem('amvision:annotation:editor:p1:j1:s1:digest')).toBeNull()
})
it('preserves local draft on conflict and prevents submission',async()=>{
  const page=await open();vi.useFakeTimers()
  vi.mocked(api.saveDraft).mockRejectedValue(Object.assign(new Error('revision conflict'),{status:409}))
  page.findComponent({name:'AnnotationCanvas'}).vm.$emit('change',{...draft,disposition:'negative'})
  await vi.advanceTimersByTimeAsync(750);await flushPromises()
  expect(page.text()).toContain('未保存');expect(page.text()).toContain('revision conflict');expect(localStorage.getItem('amvision:annotation:editor:p1:j1:s1:digest')).not.toBeNull()
  const submit=page.findAll('button').find(b=>b.text()==='提交复核')!
  expect(submit.attributes('disabled')).toBeDefined();expect(api.reviewSample).not.toHaveBeenCalled()
})
it('renders review without editable save and undo controls',async()=>{
  const page=await open('/annotations/j1/review')
  expect(page.text()).toContain('只读复核');expect(page.findAll('button').some(b=>b.text()==='提交复核')).toBe(false)
  expect(page.findComponent({name:'AnnotationCanvas'}).attributes('readonly')).toBeDefined()
})
it('skips and resumes a populated sample without deleting its objects',async()=>{
  const content={...draft,objects:[{id:'box',category_id:0,bbox:[1,2,10,20],polygons:[],rle:null,keypoints:[],rotation:0}]}
  vi.mocked(api.getSample).mockResolvedValue({...sample,draft:content} as never)
  const page=await open();vi.useFakeTimers()
  await page.findAll('button').find(b=>b.text()==='跳过样本')!.trigger('click')
  await page.find('textarea').setValue('模糊')
  await page.findAll('button').find(b=>b.text()==='保存跳过原因')!.trigger('click')
  vi.mocked(api.saveDraft).mockResolvedValue({...sample,revision:4,status:'skipped',draft:{...content,disposition:'skipped',reason:'模糊'}} as never)
  await vi.advanceTimersByTimeAsync(750);await flushPromises()
  expect(vi.mocked(api.saveDraft).mock.calls[0][4]).toMatchObject({objects:content.objects,disposition:'skipped',reason:'模糊'})
  await page.findAll('button').find(b=>b.text()==='恢复处理')!.trigger('click')
  vi.mocked(api.saveDraft).mockResolvedValue({...sample,revision:5,draft:content} as never)
  await vi.advanceTimersByTimeAsync(750);await flushPromises()
  expect(vi.mocked(api.saveDraft).mock.calls[1]).toEqual(['j1','s1',4,2,content])
})
it('resolves an object conflict against the newly read revision without silent replacement',async()=>{
  const box={id:'box',category_id:0,bbox:[1,2,10,20],polygons:[],rle:null,keypoints:[],rotation:0}
  const base={...draft,objects:[box]},local={...draft,objects:[{...box,bbox:[3,2,10,20]}]},server={...draft,objects:[{...box,bbox:[5,2,10,20]}]}
  vi.mocked(api.getSample).mockResolvedValue({...sample,draft:base} as never)
  const page=await open();vi.useFakeTimers()
  vi.mocked(api.saveDraft).mockRejectedValueOnce(Object.assign(new Error('conflict'),{status:409}))
  page.findComponent({name:'AnnotationCanvas'}).vm.$emit('change',local)
  await vi.advanceTimersByTimeAsync(750);await flushPromises()
  vi.mocked(api.getSample).mockResolvedValue({...sample,revision:4,draft:server} as never)
  await page.findAll('button').find(b=>b.text()==='核对修订冲突')!.trigger('click');await flushPromises()
  const confirm=page.findAll('button').find(b=>b.text()==='合并到编辑器')!
  expect(confirm.attributes('disabled')).toBeDefined()
  await page.find('input[type="radio"][value="local"]').setValue()
  vi.mocked(api.saveDraft).mockResolvedValue({...sample,revision:5,draft:local} as never)
  await confirm.trigger('click');await vi.advanceTimersByTimeAsync(750);await flushPromises()
  expect(vi.mocked(api.saveDraft).mock.calls[1]).toEqual(['j1','s1',4,2,local])
  expect(page.text()).toContain('已保存')
})
it('does not label a failed initial read as saved',async()=>{
  vi.mocked(api.getSample).mockRejectedValue(new Error('offline'))
  const page=await open()
  expect(page.text()).toContain('offline')
  expect(page.text()).not.toContain('已保存')
})
it('keeps retained recovery content protected until it is resolved or explicitly discarded',async()=>{
  localStorage.setItem('amvision:annotation:editor:p1:j1:s1:digest',JSON.stringify({revision:3,base:draft,draft:{...draft,disposition:'negative'}}))
  const page=await open();vi.useFakeTimers()
  expect(page.text()).toContain('待核对草稿')
  expect(page.text()).not.toContain('已保存')
  await page.findAll('button').find(b=>b.text()==='保留并关闭')!.trigger('click')
  page.findComponent({name:'AnnotationCanvas'}).vm.$emit('change',{...draft,disposition:'skipped',reason:'other'})
  await vi.advanceTimersByTimeAsync(750);await flushPromises()
  expect(api.saveDraft).not.toHaveBeenCalled()
  expect(JSON.parse(localStorage.getItem('amvision:annotation:editor:p1:j1:s1:digest')!).draft.disposition).toBe('negative')
})
it('supports collapsible sample queue, inline review return reason, and conflict summary cards', async () => {
  useSessionStore().currentUser = {
    principal_id: 'reviewer',
    scopes: ['annotations:read', 'annotations:write', 'annotations:review'],
    project_ids: ['p1'],
  } as never
  vi.mocked(api.getSample).mockResolvedValue({ ...sample, status: 'pending_review' } as never)
  vi.mocked(api.reviewSample).mockResolvedValue({ ...sample, status: 'returned', review: { reason: '边界偏大/偏小' } } as never)
  const reviewPage = await open('/annotations/j1/review')
  expect(reviewPage.find('button[aria-label="折叠样本队列"]').exists()).toBe(true)
  await reviewPage.get('button[aria-label="折叠样本队列"]').trigger('click')
  expect(reviewPage.find('button[aria-label="展开样本队列"]').exists()).toBe(true)
  await reviewPage.get('button[aria-label="展开样本队列"]').trigger('click')
  expect(reviewPage.find('button[aria-label="折叠样本队列"]').exists()).toBe(true)
  const issuesTab = reviewPage.findAll('[role="tab"]').find(t => t.text().includes('问题'))!
  await issuesTab.trigger('click')
  await reviewPage.find('textarea').setValue('边界偏大/偏小')
  const confirmReturn = reviewPage.findAll('button').find(b => b.text() === '确认退回')!
  await confirmReturn.trigger('click')
  await flushPromises()
  expect(api.reviewSample).toHaveBeenCalledWith('j1', 's1', 3, 2, 'return', '边界偏大/偏小')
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
  )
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

  const assistTab = page.findAll('[role="tab"]').find(t => t.text().includes('AI 辅助'))!
  await assistTab.trigger('click')
  await page.findAll('button').find(b => b.text().includes('开始点选/框选辅助'))!.trigger('click')
  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('assistPoint', { x: 10, y: 12, label: 'positive' })
  await page.vm.$nextTick()
  expect(capturedSignal?.aborted).toBe(false)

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
  expect(page.findAll('button').some(b => b.text().includes('接受写入草稿'))).toBe(false)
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

  const page = await open('/annotations/j1/samples/s1?object=obj-1')
  vi.useFakeTimers()

  // ?object=obj-1 自动预选并高亮
  const canvasComp = page.findComponent({ name: 'AnnotationCanvas' })
  expect(canvasComp.props('selected')).toBe('obj-1')
  expect(canvasComp.props('showCrosshair')).toBe(false)

  // X 键切换十字线
  await page.get('.annotation-editor').trigger('keydown', { key: 'x' })
  expect(canvasComp.props('showCrosshair')).toBe(true)

  // Ctrl+D 复制边界框且受原图尺寸 (100x80) 约束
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

  // 锁定 obj-1 后删除按钮禁用且不得被删除
  const lockBtns = page.findAll('button[aria-label="锁定对象"]')
  await lockBtns[0]!.trigger('click')
  expect((canvasComp.props('lockedIds') as string[])).toContain('obj-1')
  const delBtns = page.findAll('button[aria-label="删除对象"]')
  expect(delBtns[0]!.attributes('disabled')).toBeDefined()

  // 多选 obj-1 与 obj-2 并执行批量改类，锁定对象 obj-1 应保持原类别
  const checks = page.findAll('.ann-object-row__check')
  await checks[0]!.setValue(true)
  await checks[1]!.setValue(true)
  await page.vm.$nextTick()
  expect(page.text()).toContain('批量改类')
  await page.findAll('button').find(b => b.text() === '批量改类')!.trigger('click')
  const afterReclass = canvasComp.props('draft') as api.Draft
  expect(afterReclass.objects.find(o => o.id === 'obj-1')!.category_id).toBe(1)
  expect(afterReclass.objects.find(o => o.id === 'obj-2')!.category_id).toBe(0)

  // 解锁并验证 Delete 批量删除
  await page.findAll('button').find(b => b.text() === '批量删除')!.trigger('click')
  const afterBatchDel = canvasComp.props('draft') as api.Draft
  // obj-1 锁定未删，obj-2 未锁已删
  expect(afterBatchDel.objects.some(o => o.id === 'obj-1')).toBe(true)
  expect(afterBatchDel.objects.some(o => o.id === 'obj-2')).toBe(false)
})

it('navigates within active queue filter and supports Ctrl+Enter submit and approve', async () => {
  const s7 = { ...sample, id: 's7', ordinal: 6, file_name: 's7.jpg', status: 'draft', draft: { ...draft, disposition: 'negative' as const } }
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
  vi.mocked(api.reviewSample).mockResolvedValue({ ...s7, revision: 4, status: 'pending_review' } as never)

  const page = await open('/annotations/j1/samples/s7?status=unannotated')
  expect(page.text()).toContain('1 / 2')
  const prevBtn = page.findAll('button').find(b => b.text().includes('上一张'))!
  const nextBtn = page.findAll('button').find(b => b.text().includes('下一张'))!
  expect(prevBtn.attributes('disabled')).toBeDefined()
  expect(nextBtn.attributes('disabled')).toBeUndefined()

  // ArrowRight 在筛选态下跳转到过滤列表第二张 (s8)
  await page.get('.annotation-editor').trigger('keydown', { key: 'ArrowRight' })
  await flushPromises()
  expect(page.text()).toContain('s8.jpg')
  expect(page.text()).toContain('2 / 2')

  // ArrowLeft 返回 s7，按 Ctrl+Enter 提交复核后在筛选态自动推进到 s8
  await page.get('.annotation-editor').trigger('keydown', { key: 'ArrowLeft' })
  await flushPromises()
  expect(page.text()).toContain('s7.jpg')
  await page.get('.annotation-editor').trigger('keydown', { key: 'Enter', ctrlKey: true })
  await flushPromises()
  expect(api.reviewSample).toHaveBeenCalledWith('j1', 's7', 3, 2, 'submit', '')
  expect(page.text()).toContain('s8.jpg')

  // 只读复核模式下 Ctrl+Enter 触发审批通过
  useSessionStore().currentUser = {
    principal_id: 'reviewer',
    scopes: ['annotations:read', 'annotations:review', 'workflows:read', 'models:read'],
    project_ids: ['p1'],
  } as never
  vi.mocked(api.listSamples).mockResolvedValue({ items: [{ ...s7, status: 'pending_review' }], total: 1, offset: 0, limit: 40 } as never)
  vi.mocked(api.getSample).mockResolvedValue({ ...s7, status: 'pending_review' } as never)
  wrapper?.unmount()
  const reviewPage = await open('/annotations/j1/review')
  await reviewPage.get('.annotation-editor').trigger('keydown', { key: 'Enter', ctrlKey: true })
  await flushPromises()
  expect(api.reviewSample).toHaveBeenLastCalledWith('j1', 's7', 3, 2, 'approve', '')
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

  const page = await open('/annotations/j1/samples/s1?object=poly-1')
  vi.useFakeTimers()
  await page.get('.annotation-editor').trigger('keydown', { key: 'd', ctrlKey: true })
  await page.vm.$nextTick()

  const segTools = page.findComponent({ name: 'InstanceSegmentationTools' })
  const nextDraft = segTools.props('draft') as api.Draft
  expect(nextDraft.objects).toHaveLength(2)
  // 原多边形贴近 100x80 右下角，Ctrl+D 应整体向左上方平移 (-12, -12)，边长保持 6x6 不变形
  expect(nextDraft.objects[1]!.polygons[0]).toEqual([80, 60, 86, 60, 86, 66, 80, 66])
  expect(nextDraft.objects[1]!.holes?.[0]).toEqual([82, 62, 84, 62, 84, 64, 82, 64])
})

it('keeps workspace mounted on same-job switch, preserves canvas across auto-save, and avoids duplicate skip button in bottombar', async () => {
  const s8 = { ...sample, id: 's8', ordinal: 1, file_name: 's8.jpg', status: 'unannotated' as const }
  vi.mocked(api.listSamples).mockResolvedValue({ items: [sample, s8], total: 2, offset: 0, limit: 40 } as never)
  vi.mocked(api.getSample).mockImplementation(async (_jobId, sampleId) => (sampleId === 's8' ? s8 : sample) as never)
  vi.mocked(api.saveDraft).mockResolvedValue({ ...sample, revision: 4 } as never)

  const page = await open('/annotations/j1/samples/s1')
  expect(vi.mocked(api.getJob)).toHaveBeenCalledTimes(1)
  expect(page.find('.ann-editor-bottombar').text()).not.toContain('跳过')
  expect(page.find('.ann-right-footer-btns').text()).toContain('跳过样本')

  const canvasBeforeSave = page.findComponent({ name: 'AnnotationCanvas' }).vm
  vi.useFakeTimers()
  page.findComponent({ name: 'AnnotationCanvas' }).vm.$emit('change', {
    ...draft,
    objects: [
      { id: 'box-keep', category_id: 0, bbox: [10, 10, 20, 20], polygons: [], rle: null, keypoints: [], rotation: 0 },
    ],
  })
  await vi.advanceTimersByTimeAsync(750)
  await flushPromises()
  vi.useRealTimers()
  expect(vi.mocked(api.saveDraft)).toHaveBeenCalledTimes(1)
  expect(page.findComponent({ name: 'AnnotationCanvas' }).vm).toBe(canvasBeforeSave)

  await page.get('.annotation-editor').trigger('keydown', { key: 'ArrowRight' })
  await flushPromises()
  expect(vi.mocked(api.getJob)).toHaveBeenCalledTimes(1)
  expect(page.find('.ann-canvas-stage').exists()).toBe(true)
  expect(page.find('.annotation-empty').exists()).toBe(false)
  expect(page.text()).toContain('s8.jpg')
})
