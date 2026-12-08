import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n } from '@/platform/i18n'
import * as api from '../services/auto-annotation.service'
import AutoAnnotationPanel from './AutoAnnotationPanel.vue'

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
    compareRuns: vi.fn(),
    startRun: vi.fn(),
    cancelRun: vi.fn(),
    retryRun: vi.fn(),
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
  counts: { unannotated: 10, draft: 0, pending_review: 0, approved: 0, returned: 0, skipped: 0 },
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
  device: 'GPU0',
  backend: 'tensorrt',
  runtime_state: 'running',
}

const succeededTrial: api.AutoAnnotationRun = {
  id: 'run-trial-1',
  task_id: 'task-1',
  mode: 'trial',
  state: 'succeeded',
  source: readySource,
  created_at: '2026-12-04T10:00:00Z',
  error: null,
  score_threshold: 0.3,
  category_mapping: { 0: 0, 1: null },
  zero_candidates: 0,
  candidate_counts: { total: 4, pending: 4, accepted: 0, rejected: 0, stale: 0 },
  counts: { total: 2, succeeded: 2, failed: 0, unfinished: 0, cancelled: 0 },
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
  outputs: [{ binding_id: 'regions_out', label: '分割结果', payload_type_id: 'regions.v1' }],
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
  vi.mocked(api.listTemplates).mockResolvedValue({ items: [], total: 0 })
  vi.mocked(api.listRuns).mockResolvedValue({ items: [succeededTrial] })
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
      { path: '/annotations/:jobId/auto-label', component: { template: '<div />' } },
      { path: '/annotations/:jobId/auto-label/runs/:runId', component: { template: '<div />' } },
      { path: '/annotations/:jobId/auto-label/runs/:runId/review', component: { template: '<div />' } },
      { path: '/deployments', component: { template: '<div />' } },
      { path: '/workflows/apps', component: { template: '<div />' } },
    ],
  })
  await router.push('/annotations/j1/auto-label')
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

it('auto-matches deployment labels, runs trial, and unlocks batch run', async () => {
  vi.mocked(api.listRuns).mockResolvedValue({ items: [] })
  vi.mocked(api.startRun).mockResolvedValueOnce(succeededTrial).mockResolvedValueOnce({
    ...succeededTrial,
    id: 'run-batch-1',
    mode: 'batch',
  })

  const panel = await mountPanel('detection')
  await pickSelectOption('训练部署', '零件检测-工作站')

  // bolt 应自动匹配到同名类别；washer 未匹配，需手动选择“忽略此类别”。
  expect(panel.find('table[aria-label="模型类别映射表"]').text()).toContain('bolt')
  const trialButton = panel.findAll('button').find(btn => btn.text().includes('试跑（最多 12 张）'))!
  expect(trialButton.attributes('disabled')).toBeDefined()

  await pickSelectOption('映射类别 washer', '忽略此类别')
  expect(trialButton.attributes('disabled')).toBeUndefined()

  await trialButton.trigger('click')
  await flushPromises()
  expect(api.startRun).toHaveBeenCalledWith(
    'j1',
    expect.objectContaining({
      deployment_instance_id: 'dep-1',
      mode: 'trial',
      category_mapping: { 0: 0, 1: null },
      expected_rules_revision: 2,
    }),
  )

  const batchButton = panel.findAll('button').find(btn => btn.text().includes('开始批量运行'))!
  expect(batchButton.attributes('disabled')).toBeUndefined()
  await batchButton.trigger('click')
  await flushPromises()
  expect(api.startRun).toHaveBeenLastCalledWith(
    'j1',
    expect.objectContaining({
      mode: 'batch',
      trial_run_id: 'run-trial-1',
    }),
  )
})

it('shows unsupported notice for non-auto-label tasks while rendering history', async () => {
  const panel = await mountPanel('semantic-segmentation')
  expect(panel.text()).toContain('当前任务类型暂不支持训练部署自动预标注')
  expect(panel.text()).toContain('零件检测-工作站')
  expect(panel.text()).toContain('待审 4 / 4')
})

it('supports obb deployment auto-label, templates, auto_write_draft batch mode, and A/B run selection', async () => {
  vi.mocked(api.listRuns).mockResolvedValue({
    items: [
      succeededTrial,
      { ...succeededTrial, id: 'run-trial-2', score_threshold: 0.5 },
    ],
  })
  vi.mocked(api.createTemplate).mockResolvedValue({
    id: 'tpl-1',
    project_id: 'p1',
    task_type: 'obb',
    name: 'OBB 螺栓模板',
    source_kind: 'deployment',
    config: { deployment_instance_id: 'dep-1', category_mapping: { 0: 0, 1: null }, score_threshold: 0.3, apply_mode: 'auto_write_draft' },
    created_by: 'u1',
    created_at: '',
    updated_at: '',
  })
  vi.mocked(api.startRun)
    .mockResolvedValueOnce(succeededTrial)
    .mockResolvedValueOnce({ ...succeededTrial, id: 'run-batch-aw', mode: 'batch', apply_mode: 'auto_write_draft' })

  const panel = await mountPanel('obb')
  expect(panel.text()).not.toContain('当前任务类型暂不支持训练部署自动预标注')

  await pickSelectOption('训练部署', '零件检测-工作站')
  await pickSelectOption('映射类别 washer', '忽略此类别')

  // 切换批量应用模式为自动写入草稿，并保存为模板。
  await pickSelectOption('批量结果应用方式', '批量运行自动写入草稿（仍需复核）')
  const saveTplBtn = panel.findAll('button').find(btn => btn.text().includes('保存为模板'))!
  await saveTplBtn.trigger('click')
  await flushPromises()
  const tplNameInput = panel.get('input[aria-label="模板名称输入框"]')
  await tplNameInput.setValue('OBB 螺栓模板')
  await flushPromises()
  const confirmSaveTpl = panel.findAll('button').find(btn => btn.text() === '保存模板')!
  await confirmSaveTpl.trigger('click')
  await flushPromises()
  expect(api.createTemplate).toHaveBeenCalledWith(
    expect.objectContaining({ task_type: 'obb', name: 'OBB 螺栓模板' }),
  )

  // 试跑始终传 review_candidates，批量传入 auto_write_draft。
  const trialButton = panel.findAll('button').find(btn => btn.text().includes('试跑（最多 12 张）'))!
  await trialButton.trigger('click')
  await flushPromises()
  expect(api.startRun).toHaveBeenCalledWith(
    'j1',
    expect.objectContaining({ mode: 'trial', apply_mode: 'review_candidates' }),
  )

  const batchButton = panel.findAll('button').find(btn => btn.text().includes('开始批量运行'))!
  await batchButton.trigger('click')
  await flushPromises()
  expect(api.startRun).toHaveBeenLastCalledWith(
    'j1',
    expect.objectContaining({ mode: 'batch', apply_mode: 'auto_write_draft' }),
  )

  // 选择两条历史运行以启用 A/B 对比按钮。
  const boxes = panel.findAll('input[type="checkbox"][aria-label*="参与对比"]')
  await boxes[0]!.setValue(true)
  await boxes[1]!.setValue(true)
  await flushPromises()
  expect(panel.text()).toContain('A/B 对比 (2/2)')
})

it('guards stopped workflow apps, submits workflow-app segmentation trial with null score threshold, and unlocks batch run', async () => {
  const wfTrialRun: api.AutoAnnotationRun = {
    ...succeededTrial,
    id: 'run-wf-trial-1',
    score_threshold: null,
    category_mapping: { bolt: 0, nut: 1 },
    image_input: 'image_in',
    text_inputs: { prompt_in: 'bolt, nut' },
    output_binding: 'regions_out',
    category_field: 'class_name',
    source: {
      kind: 'workflow-app',
      workflow_runtime_id: 'wf-rt-1',
      name: 'SAM3 文本分割',
      display_version: 'v1',
      revision: 'c'.repeat(64),
      ready: true,
      runtime_state: 'running',
    },
  }
  vi.mocked(api.listWorkflowSources).mockResolvedValue({
    items: [stoppedWorkflowSource, readyWorkflowSource],
  })
  vi.mocked(api.listRuns).mockResolvedValue({ items: [] })
  vi.mocked(api.startRun)
    .mockResolvedValueOnce(wfTrialRun)
    .mockResolvedValueOnce({ ...wfTrialRun, id: 'run-wf-batch-1', mode: 'batch' })

  // segmentation 作业默认进入“本地 Workflow 应用”页签。
  const panel = await mountPanel('segmentation')
  expect(panel.find('[role="tab"][aria-selected="true"]').text()).toContain('本地 Workflow 应用')

  // 选中未启动应用时给出提示且禁止试跑。
  await pickSelectOption('本地 Workflow 应用', '未启动分割应用')
  expect(panel.text()).toContain('当前应用未处于运行中状态')
  const trialButton = panel.findAll('button').find(btn => btn.text().includes('试跑（最多 12 张）'))!
  expect(trialButton.attributes('disabled')).toBeDefined()

  // 切换为运行中的应用，填写必填提示词，保留空分数阈值（发送 null）。
  await pickSelectOption('本地 Workflow 应用', 'SAM3 文本分割')
  const promptInput = panel.get('input[aria-label="文本输入 文本提示"]')
  await promptInput.setValue('bolt, nut')
  await flushPromises()
  expect(trialButton.attributes('disabled')).toBeUndefined()

  await trialButton.trigger('click')
  await flushPromises()
  expect(api.startRun).toHaveBeenCalledWith(
    'j1',
    expect.objectContaining({
      source_kind: 'workflow-app',
      workflow_runtime_id: 'wf-rt-1',
      mode: 'trial',
      image_input: 'image_in',
      output_binding: 'regions_out',
      category_field: 'class_name',
      text_inputs: { prompt_in: 'bolt, nut' },
      category_mapping: { bolt: 0, nut: 1 },
      score_threshold: null,
      expected_rules_revision: 2,
    }),
  )

  const batchButton = panel.findAll('button').find(btn => btn.text().includes('开始批量运行'))!
  expect(batchButton.attributes('disabled')).toBeUndefined()
  await batchButton.trigger('click')
  await flushPromises()
  expect(api.startRun).toHaveBeenLastCalledWith(
    'j1',
    expect.objectContaining({
      source_kind: 'workflow-app',
      mode: 'batch',
      trial_run_id: 'run-wf-trial-1',
    }),
  )
})

it('shows workflow model session badges, CPU fallback notice, and fills prompts + mappings from categories', async () => {
  const nf4PlusSam3Source: api.WorkflowAutoAnnotationSource = {
    ...readyWorkflowSource,
    workflow_runtime_id: 'wf-rt-dual',
    name: 'LocateAnything + SAM3',
    model_sessions: [
      {
        loader_node_id: 'load_locateanything',
        model_family: 'locateanything',
        model_asset_id: 'locateanything/default',
        device: 'cuda:0',
        precision: 'nf4',
        quantization_mode: 'nf4-full',
        state: 'ready',
      },
      {
        loader_node_id: 'load_sam3',
        model_family: 'sam3',
        model_asset_id: 'sam3/default',
        device: 'cuda:0',
        precision: 'fp16',
        state: 'ready',
      },
    ],
  }
  const cpuFallbackSource: api.WorkflowAutoAnnotationSource = {
    ...readyWorkflowSource,
    workflow_runtime_id: 'wf-rt-cpu',
    name: 'LocateAnything CPU 回退',
    model_sessions: [
      {
        loader_node_id: 'load_locateanything',
        model_family: 'locateanything',
        model_asset_id: 'locateanything/default',
        device: 'cpu',
        precision: 'bf16',
        state: 'ready',
      },
    ],
  }
  vi.mocked(api.listWorkflowSources).mockResolvedValue({
    items: [nf4PlusSam3Source, cpuFallbackSource],
  })
  vi.mocked(api.listRuns).mockResolvedValue({ items: [] })

  const panel = await mountPanel('segmentation')
  await pickSelectOption('本地 Workflow 应用', 'LocateAnything + SAM3')
  expect(panel.text()).toContain('locateanything · cuda:0 / nf4-full')
  expect(panel.text()).toContain('sam3 · cuda:0 / fp16')
  expect(panel.text()).not.toContain('检测到部分模型当前运行在 CPU 模式')

  const fillBtn = panel.findAll('button').find(btn => btn.text().includes('从作业类别填充提示与映射'))!
  await fillBtn.trigger('click')
  await flushPromises()
  const promptInput = panel.get('input[aria-label="文本输入 文本提示"]')
  expect((promptInput.element as HTMLInputElement).value).toBe('bolt, nut')

  await pickSelectOption('本地 Workflow 应用', 'LocateAnything CPU 回退')
  expect(panel.text()).toContain('locateanything · cpu / bf16')
  expect(panel.text()).toContain('检测到部分模型当前运行在 CPU 模式')
})
