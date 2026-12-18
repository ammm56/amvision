import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n } from '@/platform/i18n'
import * as baseApi from '../services/annotation.service'
import * as api from '../services/auto-annotation.service'
import AutoAnnotationPanel from './AutoAnnotationPanel.vue'

vi.mock('../services/annotation.service', async importOriginal => {
  const actual = await importOriginal<typeof import('../services/annotation.service')>()
  return {
    ...actual,
    listWorkflowPresets: vi.fn(),
    importWorkflowPreset: vi.fn(),
    getImage: vi.fn(),
  }
})

vi.mock('../services/auto-annotation.service', async importOriginal => {
  const actual = await importOriginal<typeof import('../services/auto-annotation.service')>()
  return {
    ...actual,
    listSources: vi.fn(),
    listWorkflowSources: vi.fn(),
    listRuns: vi.fn(),
    listTemplates: vi.fn(),
    createTemplate: vi.fn(),
    deleteTemplate: vi.fn(),
    previewAutoLabel: vi.fn(),
    startRun: vi.fn(),
    cancelRun: vi.fn(),
    retryRun: vi.fn(),
    undoAutoLabelRun: vi.fn(),
  }
})

let wrapper: ReturnType<typeof mount> | undefined

const job = {
  id: 'j1',
  project_id: 'p1',
  name: '零件检测标注',
  task_type: 'detection' as const,
  state: 'available',
  revision: 3,
  rules_revision: 2,
  rules: {
    categories: [
      { id: 0, name: 'bolt', color: '#3385ff', enabled: true, description: '' },
      { id: 1, name: 'nut', color: '#f59e0b', enabled: true, description: '' },
    ],
    instructions: '',
    keypoint_names: [],
    skeleton: [],
  },
  source: { kind: 'dataset_version' as const, dataset_version_id: 'dv1' },
  counts: { unannotated: 10, annotated: 0, skipped: 0 },
  updated_at: '',
}

const readySource: api.AutoAnnotationSource = {
  deployment_instance_id: 'dep-1',
  name: '零件检测-工作站',
  model_version_id: 'mv-1',
  model_build_id: 'mb-1',
  labels: ['bolt', 'washer'],
  revision: 'a'.repeat(64),
  ready: true,
  sync_ready: true,
  async_ready: false,
  available_modes: ['sync'],
  device: 'GPU0',
  backend: 'tensorrt',
  runtime_state: 'running',
}

const completedBatch: api.AutoAnnotationRun = {
  id: 'run-batch-1',
  task_id: 'task-1',
  state: 'succeeded',
  source: readySource,
  created_at: '2026-12-04T10:00:00Z',
  error: null,
  score_threshold: 0.3,
  write_strategy: 'unannotated_only',
  category_mapping: { 0: 0, 1: null },
  applied_samples: 8,
  applied_objects: 22,
  reverted: false,
  counts: { total: 8, succeeded: 8, failed: 0, unfinished: 0, cancelled: 0 },
}

const readyWorkflowSource: api.WorkflowAutoAnnotationSource = {
  kind: 'workflow-app',
  workflow_runtime_id: 'wf-rt-1',
  application_id: 'app-1',
  name: 'SAM3 文本分割',
  workflow_app_version_id: 'wfv-1',
  display_version: 'v1',
  revision_id: 'rev-1',
  generation: 1,
  runtime_state: 'running',
  image_inputs: [{ binding_id: 'image_in', label: '输入图像', payload_type_id: 'image.v1', required: true }],
  text_inputs: [{ binding_id: 'prompt_in', label: '文本提示', payload_type_id: 'text.v1', required: true }],
  outputs: [
    { binding_id: 'located_regions', label: '定位框', payload_type_id: 'regions.v1' },
    { binding_id: 'regions', label: '分割结果', payload_type_id: 'regions.v1' },
  ],
  ready: true,
  revision: 'c'.repeat(64),
}

const stoppedWorkflowSource: api.WorkflowAutoAnnotationSource = {
  ...readyWorkflowSource,
  workflow_runtime_id: 'wf-rt-stopped',
  name: '未启动分割应用',
  runtime_state: 'stopped',
  ready: false,
}

beforeEach(() => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  document.body.innerHTML = ''
  vi.mocked(api.listSources).mockResolvedValue({ items: [readySource] })
  vi.mocked(api.listWorkflowSources).mockResolvedValue({ items: [] })
  vi.mocked(baseApi.listWorkflowPresets).mockResolvedValue({ items: [] })
  vi.mocked(baseApi.getImage).mockResolvedValue(new Blob(['img'], { type: 'image/png' }))
  vi.mocked(api.listTemplates).mockResolvedValue({ items: [], total: 0 })
  vi.mocked(api.listRuns).mockResolvedValue({ items: [completedBatch] })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  document.body.innerHTML = ''
})

async function mountPanel(taskType: string = 'detection') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/annotations/:jobId', component: { template: '<div />' } },
      { path: '/deployments', component: { template: '<div />' } },
      { path: '/workflows/apps', component: { template: '<div />' } },
      { path: '/workflows/apps/:appId', component: { template: '<div />' } },
    ],
  })
  await router.push('/annotations/j1?tab=auto')
  await router.isReady()
  wrapper = mount(AutoAnnotationPanel, {
    props: {
      job: { ...job, task_type: taskType as never },
      selectedSamples: ['s1', 's2'],
      canRun: true,
      canWrite: true,
    },
    global: { plugins: [router, i18n] },
  })
  await flushPromises()
  return wrapper
}

async function pickSelectOption(ariaLabel: string, optionLabel: string) {
  await wrapper!.get(`button[aria-label="${ariaLabel}"]`).trigger('click')
  await flushPromises()
  const option = [...document.body.querySelectorAll<HTMLButtonElement>('[role="option"]')].find(el =>
    el.textContent?.includes(optionLabel),
  )
  expect(option).toBeDefined()
  option!.click()
  await flushPromises()
}

it('auto-matches deployment labels, previews 5 samples without saving, and starts direct batch run', async () => {
  vi.mocked(api.listRuns).mockResolvedValue({ items: [] })
  vi.mocked(api.previewAutoLabel).mockResolvedValue({
    sample_count: 1,
    items: [
      {
        sample_id: 's1',
        file_name: 'part_01.jpg',
        width: 800,
        height: 600,
        objects: [{ id: 'p1', category_id: 0, bbox: [10, 10, 50, 50], polygons: [], rle: null, keypoints: [], rotation: 0 }],
        scores: [0.92],
        elapsed_ms: 42,
        error: null,
      },
    ],
    warnings: [],
  })
  vi.mocked(api.startRun).mockResolvedValue(completedBatch)

  const panel = await mountPanel('detection')
  // 验证最右侧图标式引擎切换（部署模型 vs Workflow 应用）
  const depToggle = panel.get('button[aria-label="本项目已部署模型"]')
  const wfToggle = panel.get('button[aria-label="本地 Workflow 应用（SAM3 / LocateAnything）"]')
  expect(depToggle.attributes('aria-pressed')).toBe('true')
  expect(wfToggle.attributes('aria-pressed')).toBe('false')

  const configBody = panel.get<HTMLElement>('.ann-auto-panel__body').element
  configBody.scrollTop = 240
  await wfToggle.trigger('click')
  expect(configBody.scrollTop).toBe(0)
  await depToggle.trigger('click')

  await pickSelectOption('训练部署', '零件检测-工作站')

  // bolt 自动匹配；washer 未匹配，选择忽略
  expect(panel.get('ul[aria-label="模型类别映射"]').text()).toContain('bolt')
  expect(panel.find('table').exists()).toBe(false)
  expect(panel.get('button[aria-label="运行范围"]').text()).toContain('已选样本 · 2 张')
  const batchButton = panel.findAll('button').find(btn => btn.text().includes('开始批量自动标注'))!
  expect(batchButton.attributes('disabled')).toBeDefined()

  await pickSelectOption('映射类别 washer', '忽略此类别')
  expect(batchButton.attributes('disabled')).toBeUndefined()

  // 触发 5 张非落库预览
  const previewBtn = panel.findAll('button').find(btn => btn.text().includes('抽样预览'))!
  await previewBtn.trigger('click')
  await flushPromises()
  expect(api.previewAutoLabel).toHaveBeenCalledWith(
    'j1',
    expect.objectContaining({
      source_kind: 'deployment',
      deployment_instance_id: 'dep-1',
      category_mapping: { 0: 0, 1: null },
      expected_rules_revision: 2,
      sample_ids: ['s1', 's2'],
    }),
  )
  expect(panel.emitted('preview')?.at(-1)?.[0]).toMatchObject({items:[expect.objectContaining({file_name:'part_01.jpg'})]})

  const emissions = panel.emitted('preview')?.length
  await panel.setProps({ selectedSamples: ['s1', 's2'] })
  expect(panel.emitted('preview')?.length).toBe(emissions)
  await panel.get('input[aria-label="最低分数"]').setValue(0.55)
  expect(panel.emitted('preview')?.at(-1)?.[0]).toBeNull()

  // 直接发起批量运行（无需前置试跑）
  await pickSelectOption('写入策略', '覆盖非跳过样本的现有标注')
  await batchButton.trigger('click')
  await flushPromises()
  expect(api.startRun).toHaveBeenCalledWith(
    'j1',
    expect.objectContaining({
      source_kind: 'deployment',
      deployment_instance_id: 'dep-1',
      write_strategy: 'overwrite',
      category_mapping: { 0: 0, 1: null },
    }),
  )
})

it('shows built-in workflow presets, supports 1-click import, and launches workflow batch', async () => {
  const preset: baseApi.WorkflowPreset = {
    preset_id: 'sam3-text-segment', name: 'SAM3 文本批分割', description: '使用文本提示词进行分割',
    mode: 'auto', task_types: ['segmentation'], application_id: 'preset-sam3-seg',
    template_id: 'sam3-text-segment', template_version: '1.0.0',
    imported: false, published: false, runtime_ready: false, workflow_runtime_id: null,
  }
  vi.mocked(baseApi.listWorkflowPresets).mockResolvedValue({
    items: [
      preset,
      { ...preset, preset_id: 'interactive', mode: 'interactive', name: '交互专用预设' },
      { ...preset, preset_id: 'other-task', task_types: ['classification'], name: '分类专用预设' },
    ],
  })
  vi.mocked(baseApi.importWorkflowPreset).mockResolvedValue({
    preset_id: 'sam3-text-segment',
    name: 'SAM3 文本批分割',
    application_id: 'preset-sam3-seg',
    template_id: 'sam3-text-segment',
    template_version: '1.0.0',
    imported: true,
    already_existed: false,
    published: true,
    workflow_app_version_id: 'wfv-v1',
    display_version: 'v1',
  })
  vi.mocked(api.listWorkflowSources).mockResolvedValue({
    items: [stoppedWorkflowSource, readyWorkflowSource],
  })
  vi.mocked(api.listRuns).mockResolvedValue({ items: [] })
  vi.mocked(api.startRun).mockResolvedValue({ ...completedBatch, id: 'run-wf-1' })

  const panel = await mountPanel('segmentation')
  expect(panel.text()).toContain('SAM3 文本批分割')
  expect(panel.text()).not.toContain('交互专用预设')
  expect(panel.text()).not.toContain('分类专用预设')

  const importBtn = panel.get('button[aria-label*="一键导入预设"]')
  expect(importBtn.attributes('title')).toContain('自动发布默认版本 v1')
  await importBtn.trigger('click')
  await flushPromises()
  expect(baseApi.importWorkflowPreset).toHaveBeenCalledWith('p1', 'sam3-text-segment')

  await pickSelectOption('本地 Workflow 应用', '未启动分割应用')
  expect(panel.get('.ann-auto-source__status').text()).toContain('未启动')

  await pickSelectOption('本地 Workflow 应用', 'SAM3 文本分割')
  expect(panel.find('ul[aria-label="Workflow 类别映射"]').exists()).toBe(true)
  expect(panel.find('table').exists()).toBe(false)
  await panel.get('textarea[aria-label="文本输入 文本提示"]').setValue('bolt, nut')
  await flushPromises()

  const batchButton = panel.findAll('button').find(btn => btn.text().includes('开始批量自动标注'))!
  await batchButton.trigger('click')
  await flushPromises()
  expect(api.startRun).toHaveBeenCalledWith(
    'j1',
    expect.objectContaining({
      source_kind: 'workflow-app',
      workflow_runtime_id: 'wf-rt-1',
      write_strategy: 'unannotated_only',
      output_binding: 'regions',
      text_inputs: { prompt_in: 'bolt, nut' },
    }),
  )
})

it('supports batch undo confirmation for applied auto-label runs', async () => {
  vi.mocked(api.undoAutoLabelRun).mockResolvedValue({
    run_id: 'run-batch-1',
    reverted_samples: 6,
    skipped_modified_samples: 2,
    total_applications: 8,
  })

  const panel = await mountPanel('detection')
  expect(panel.text()).toContain('8 张')
  expect(panel.text()).toContain('22 对象')

  const undoBtn = panel.findAll('button').find(btn => btn.text().includes('撤回本批'))!
  await undoBtn.trigger('click')
  await flushPromises()

  const confirmBtn = panel.findAll('button').find(el => el.text().includes('确认撤回'))!
  expect(confirmBtn).toBeDefined()
  await confirmBtn.trigger('click')
  await flushPromises()

  expect(api.undoAutoLabelRun).toHaveBeenCalledWith('j1', 'run-batch-1')
})

it('disambiguates duplicate deployment names with short instance ids and sorts ready first', async () => {
  vi.mocked(api.listSources).mockResolvedValue({
    items: [
      { ...readySource, deployment_instance_id: 'dep-dup-aaaaaa', name: 'PatchCore 瓶口缺陷检测', ready: false, runtime_state: 'stopped', device: 'cpu' },
      { ...readySource, deployment_instance_id: 'dep-dup-bbbbbb', name: 'PatchCore 瓶口缺陷检测', ready: true, runtime_state: 'running', device: 'cpu' },
    ],
  })

  const panel = await mountPanel('anomaly')
  const trigger = panel.get('[aria-label="训练部署"]')
  expect(trigger.text()).toContain('PatchCore 瓶口缺陷检测 #bbbbbb')
  await trigger.trigger('click')
  const options = Array.from(document.querySelectorAll('[role="option"]')).map(el => el.textContent ?? '')
  expect(options.some(text => text.includes('PatchCore 瓶口缺陷检测 #bbbbbb'))).toBe(true)
  expect(options.some(text => text.includes('PatchCore 瓶口缺陷检测 #aaaaaa'))).toBe(true)
  const readyIdx = options.findIndex(text => text.includes('#bbbbbb'))
  const stoppedIdx = options.findIndex(text => text.includes('#aaaaaa'))
  expect(readyIdx).toBeGreaterThan(-1)
  expect(readyIdx).toBeLessThan(stoppedIdx)
})
