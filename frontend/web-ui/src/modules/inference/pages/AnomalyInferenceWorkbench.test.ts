import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, type Pinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import {
  listTaskDeployments,
  runTaskDeploymentStatusAction,
  type DeploymentRuntimeConfiguration,
  type TaskDeploymentInstance,
  type TaskDeploymentProcessStatus,
} from '@/modules/deployments/services/deployment.service'
import {
  fetchAnomalyInferenceArtifactBlob,
  inferTaskDeployment,
  listDirectInferenceRecords,
  type AnomalyInferencePayload,
} from '../services/inference.service'
import InferenceWorkspacePage from './InferenceWorkspacePage.vue'

vi.mock('@/modules/deployments/services/deployment.service', () => ({
  getTaskDeployment: vi.fn().mockResolvedValue(null),
  listTaskDeployments: vi.fn(),
  runTaskDeploymentStatusAction: vi.fn(),
}))

vi.mock('../services/inference.service', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/inference.service')>()
  return {
    ...actual,
    createTaskInferenceTask: vi.fn(),
    inferTaskDeployment: vi.fn(),
    fetchAnomalyInferenceArtifactBlob: vi.fn(),
    saveDirectInferenceRecord: vi.fn(),
    listDirectInferenceRecords: vi.fn(),
    listTaskInferenceTasks: vi.fn().mockResolvedValue([]),
    listBatchInferenceTasks: vi.fn().mockResolvedValue([]),
    getDirectInferenceRecord: vi.fn(),
    deleteDirectInferenceRecord: vi.fn(),
    listProjectPublicFiles: vi.fn().mockResolvedValue([]),
  }
})

function runtimeConfig(): DeploymentRuntimeConfiguration {
  return {
    execution: {
      instance_count: 1,
      isolation_level: 'session',
      overflow_policy: 'reject',
      performance_goal: 'latency',
    },
    lifecycle: {
      warmup_dummy_inference_count: null,
      warmup_dummy_image_size: null,
      keep_warm_enabled: null,
      keep_warm_interval_seconds: null,
    },
    backend_options: { kind: 'default' },
  }
}

const anomalyDeployment: TaskDeploymentInstance = {
  deployment_instance_id: 'deploy-anom-1',
  project_id: 'project-1',
  display_name: 'PatchCore 金属划痕检测',
  status: 'active',
  model_id: 'model-anom-1',
  model_version_id: 'mv-anom-1',
  model_build_id: 'mb-anom-1',
  model_name: 'patchcore',
  model_scale: 'default',
  task_type: 'anomaly',
  source_kind: 'model-build',
  runtime_backend: 'onnxruntime',
  device_name: 'cpu',
  runtime_precision: 'fp32',
  runtime_execution_mode: 'sync',
  runtime_configuration: runtimeConfig(),
  input_size: { width: 256, height: 256 },
  labels: ['normal', 'anomaly'],
  decision_threshold: 0.62,
  pixel_threshold: 0.48,
  threshold_override_active: false,
  created_at: '2026-12-17T01:00:00Z',
  updated_at: '2026-12-17T01:00:00Z',
  metadata: {},
}

const runningStatus: TaskDeploymentProcessStatus = {
  deployment_instance_id: 'deploy-anom-1',
  display_name: 'PatchCore 金属划痕检测',
  runtime_mode: 'sync',
  desired_state: 'running',
  observed_state: 'running',
  generation: 1,
  process_state: 'running',
  auto_restart: true,
  restart_count: 0,
  restart_count_rollover_count: 0,
  instance_count: 1,
}

function makeAnomalyResult(): AnomalyInferencePayload {
  return {
    request_id: 'req-anom-001',
    deployment_instance_id: 'deploy-anom-1',
    model_version_id: 'mv-anom-1',
    input_uri: 'projects/project-1/inputs/metal_scratch.png',
    input_source_kind: 'input_uri',
    save_result_image: false,
    return_preview_image_base64: false,
    image_width: 640,
    image_height: 480,
    latency_ms: 14.2,
    infer_ms: 9.8,
    labels: ['normal', 'anomaly'],
    anomaly_score: 0.87,
    raw_score: 4.12,
    is_anomalous: true,
    verdict: 'anomaly',
    decision_threshold: 0.62,
    pixel_threshold: 0.48,
    gray_zone: false,
    defect_regions: [
      {
        bbox_xyxy: [120, 80, 340, 260],
        area_pixels: 1248,
        max_score: 0.94,
        mean_score: 0.78,
        polygon: [[120, 80], [340, 250], [325, 260], [115, 95]],
      },
    ],
    heatmap_object_key: 'projects/project-1/anomaly/req-anom-001/heatmap.png',
    mask_object_key: 'projects/project-1/anomaly/req-anom-001/mask.png',
    preview_image_base64: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII=',
    runtime_session_info: {},
  }
}

async function selectInputFieldDropdown(
  wrapper: ReturnType<typeof mount>,
  ariaLabel: string,
  label: string,
): Promise<void> {
  const selectTrigger = wrapper.find(`.inf-input-card button[aria-label="${ariaLabel}"]`)
  await selectTrigger.trigger('click')
  const option = wrapper
    .findAll('.inf-input-card .ui-select__option')
    .find((btn) => btn.text().includes(label))
  await option?.trigger('click')
}

describe('Anomaly Inference Workbench', () => {
  let pinia: Pinia

  beforeEach(() => {
    vi.clearAllMocks()
    pinia = createPinia()
    const projectStore = useProjectStore(pinia)
    const sessionStore = useSessionStore(pinia)
    projectStore.projects = [{ project_id: 'project-1', display_name: 'Project 1', description: '' }]
    projectStore.selectedProjectId = 'project-1'
    sessionStore.currentUser = {
      principal_id: 'user-1',
      principal_type: 'user',
      project_ids: ['project-1'],
      scopes: ['models:read', 'tasks:read', 'tasks:write'],
      username: 'tester',
      display_name: 'Tester',
      auth_provider_kind: 'local',
      auth_credential_kind: 'session',
    }
    vi.mocked(listTaskDeployments).mockImplementation(async (taskType) =>
      taskType === 'anomaly' ? [anomalyDeployment] : [],
    )
    vi.mocked(runTaskDeploymentStatusAction).mockResolvedValue(runningStatus)
    vi.mocked(listDirectInferenceRecords).mockResolvedValue([])
    vi.mocked(fetchAnomalyInferenceArtifactBlob).mockResolvedValue(
      new Blob(['png'], { type: 'image/png' }),
    )
    if (!URL.createObjectURL) {
      Object.defineProperty(URL, 'createObjectURL', {
        writable: true,
        value: vi.fn(() => 'blob:mock-artifact'),
      })
    } else {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-artifact')
    }
    if (!URL.revokeObjectURL) {
      Object.defineProperty(URL, 'revokeObjectURL', {
        writable: true,
        value: vi.fn(),
      })
    } else {
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    }
  })

  async function mountPage(query = '') {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/inference', component: InferenceWorkspacePage }],
    })
    await router.push('/inference' + query)
    await router.isReady()
    const wrapper = mount(InferenceWorkspacePage, {
      global: { plugins: [pinia, router, i18n] },
    })
    await flushPromises()
    return wrapper
  }

  it('restores a deployment link within a visible project after refresh', async () => {
    const projects = useProjectStore(pinia)
    projects.projects.push({ project_id: 'other', display_name: 'Other', description: '' })
    projects.selectedProjectId = 'other'
    const wrapper = await mountPage('?project_id=project-1&deployment_instance_id=deploy-anom-1')
    expect(projects.selectedProjectId).toBe('project-1')
    expect(wrapper.get('.inf-target-bar').text()).toContain('256 × 256')
    wrapper.unmount()
  })

  it('does not switch to an inaccessible project or another model', async () => {
    const wrapper = await mountPage('?project_id=hidden&deployment_instance_id=missing')
    expect(useProjectStore(pinia).selectedProjectId).toBe('project-1')
    expect(wrapper.text()).toContain('当前账号无法访问')
    expect(listTaskDeployments).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('prefers a running channel when the first active deployment is stopped', async () => {
    const live = { ...anomalyDeployment, deployment_instance_id: 'ready', display_name: '运行中的高分辨率模型',
      input_size: { width: 512, height: 512 } }
    vi.mocked(listTaskDeployments).mockImplementation(async task => task === 'anomaly' ? [anomalyDeployment, live] : [])
    vi.mocked(runTaskDeploymentStatusAction).mockImplementation(async (_, id) => ({
      ...runningStatus, deployment_instance_id: id, process_state: id === 'ready' ? 'running' : 'stopped',
    }))
    const wrapper = await mountPage()
    expect(wrapper.get('.inf-target-bar').text()).toContain('512 × 512')
    wrapper.unmount()
  })

  it('explains a local response below the image threshold without rounding it to the boundary', async () => {
    vi.mocked(fetchAnomalyInferenceArtifactBlob).mockRejectedValueOnce(new Error('missing heatmap'))
    vi.mocked(inferTaskDeployment).mockResolvedValue({
      ...makeAnomalyResult(), verdict: 'normal', is_anomalous: false, anomaly_score: 0.4999996, decision_threshold: 0.5,
    })
    const wrapper = await mountPage()
    await selectInputFieldDropdown(wrapper, '输入来源', 'Base64')
    await wrapper.find('textarea').setValue('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII=')
    await wrapper.find('[data-run-inference]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('热图不可用')
    expect(wrapper.find('[data-anomaly-colorbar]').exists()).toBe(false)
    await wrapper.get('[data-toggle-inspector]').trigger('click')
    await flushPromises()
    const details = wrapper.get('[data-inspector-panel]').text()
    expect(details).toContain('判定 正常')
    expect(details).toContain('0.4999996')
    expect(details).toContain('局部响应达到像素阈值')
  })

  it('shows read-only model threshold, renders anomaly controls/colorbar/separated verdict, and keeps inspector closed by default', async () => {
    vi.mocked(inferTaskDeployment).mockResolvedValue(makeAnomalyResult())
    const wrapper = await mountPage()

    // Left panel displays read-only 模型阈值 and NO editable threshold input
    const readonlyThreshold = wrapper.find('[data-anomaly-readonly-threshold]')
    expect(readonlyThreshold.exists()).toBe(true)
    const thresholdInput = readonlyThreshold.find('input[aria-label="模型阈值"]')
    expect(thresholdInput.exists()).toBe(true)
    expect((thresholdInput.element as HTMLInputElement).readOnly).toBe(true)
    expect((thresholdInput.element as HTMLInputElement).value).toBe('0.62')
    expect(wrapper.find('input[aria-label="置信度阈值"]').exists()).toBe(false)

    // Toolbar has custom SelectField layer selector (热图/掩膜/轮廓/原图) & opacity slider defaulting to 40%
    const layerSelect = wrapper.find('[data-anomaly-layer-select]')
    expect(layerSelect.exists()).toBe(true)
    expect(layerSelect.text()).toContain('热图')
    const opacitySlider = wrapper.find('[data-anomaly-opacity-slider]')
    expect(opacitySlider.exists()).toBe(true)
    expect((opacitySlider.element as HTMLInputElement).value).toBe('0.4')
    expect(wrapper.find('.inf-anomaly-opacity__val').text()).toBe('40%')

    await wrapper.get('.inf-advanced__trigger').trigger('click')
    await wrapper.get('input[aria-label="复检灰区半宽"]').setValue('0.05')
    // Execute anomaly inference via Base64 image input (populates canvas imageSrc)
    await selectInputFieldDropdown(wrapper, '输入来源', 'Base64')
    await wrapper.find('textarea').setValue('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII=')
    await wrapper.find('[data-run-inference]').trigger('click')
    await flushPromises()

    expect(inferTaskDeployment).toHaveBeenCalledTimes(1)
    expect(vi.mocked(inferTaskDeployment).mock.calls[0][0]).toMatchObject({ taskType: 'anomaly', grayZoneMargin: 0.05 })

    // Inside-image right colorbar explicitly labeled 异常分数
    const colorbar = wrapper.find('[data-anomaly-colorbar]')
    expect(colorbar.exists()).toBe(true)
    expect(colorbar.text()).toContain('异常分数')
    expect(colorbar.text()).toContain('1.0')
    expect(colorbar.text()).toContain('0.0')

    // Below-canvas footer separates orange 判定 异常 + score/threshold from green 推理成功
    const resultRow = wrapper.find('.inf-canvas-footer__row--result')
    expect(resultRow.exists()).toBe(true)
    expect(resultRow.text()).toContain('判定 异常')
    expect(resultRow.text()).toContain('异常分数 0.87')
    expect(resultRow.text()).toContain('阈值 0.62')
    expect(resultRow.text()).toContain('推理成功')

    // Inspector is closed by default
    expect(wrapper.find('[data-inspector-panel]').exists()).toBe(false)

    // Opening inspector shows non-modal drawer with 异常区域 tab and factual metrics only
    await wrapper.find('[data-toggle-inspector]').trigger('click')
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(wrapper.find('[data-inspector-panel]').exists()).toBe(true)
    expect(wrapper.find('[data-inspector-panel]').text()).toContain('异常分数')
    expect(wrapper.find('[data-inspector-panel]').text()).toContain('模型阈值')

    const regionsTab = wrapper.findAll('.inf-inspector__tab').find((b) => b.text().includes('异常区域'))
    expect(regionsTab).toBeDefined()
    await regionsTab?.trigger('click')
    await flushPromises()
    const drawerText = wrapper.find('[data-inspector-panel]').text()
    expect(drawerText).toContain('面积 (px²)')
    expect(drawerText).toContain('1248')
    expect(drawerText).toContain('0.94')
    expect(drawerText).not.toContain('mm²')
  })
})
