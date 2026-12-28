import { enableAutoUnmount, flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, type Pinia } from 'pinia'
import { nextTick } from 'vue'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n, setI18nLocale } from '@/platform/i18n'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import {
  getDeploymentSourceModelDetail,
  listDeploymentSourceModels,
  type DeploymentSourceModelDetail,
  type DeploymentSourceModelSummary,
} from '@/modules/models/services/model.service'
import DeploymentOperationsPage from './DeploymentOperationsPage.vue'
import {
  createTaskDeployment,
  getDeploymentRuntimeCapabilities,
  listTaskDeploymentEvents,
  listTaskDeployments,
  type DeploymentRuntimeCapabilities,
  type DeploymentRuntimeConfiguration,
  runTaskDeploymentHealthAction,
  runTaskDeploymentStatusAction,
  type DeploymentHealthAction,
  type DeploymentStatusAction,
  type ModelTaskType,
  type TaskDeploymentInstance,
  type TaskDeploymentProcessEvent,
  type TaskDeploymentProcessStatus,
  type TaskDeploymentRuntimeHealth,
} from '../services/deployment.service'

enableAutoUnmount(afterEach)

vi.mock('@/shared/api/resource-deletion', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/shared/api/resource-deletion')>(),
  listResourceDeletions: vi.fn().mockResolvedValue([]),
}))

vi.mock('../services/deployment.service', () => ({
  createTaskDeployment: vi.fn(),
  deleteTaskDeployment: vi.fn(),
  getDeploymentInstanceCount: (item: TaskDeploymentInstance) => item.runtime_configuration.execution.instance_count,
  getDeploymentRuntimeCapabilities: vi.fn(),
  listTaskDeploymentEvents: vi.fn(),
  listTaskDeployments: vi.fn(),
  runTaskDeploymentHealthAction: vi.fn(),
  runTaskDeploymentStatusAction: vi.fn(),
}))

vi.mock('@/modules/models/services/model.service', () => ({
  getDeploymentSourceModelDetail: vi.fn(),
  getProjectModelCatalogDetail: vi.fn().mockResolvedValue(null),
  listDeploymentSourceModels: vi.fn(),
}))

function runtimeConfiguration(
  instanceCount: number,
  lifecycleOverrides: Partial<DeploymentRuntimeConfiguration['lifecycle']> = {},
): DeploymentRuntimeConfiguration {
  return {
    execution: {
      instance_count: instanceCount,
      isolation_level: 'session',
      overflow_policy: 'reject',
      performance_goal: 'latency',
    },
    lifecycle: {
      warmup_dummy_inference_count: null,
      warmup_dummy_image_size: null,
      keep_warm_enabled: null,
      keep_warm_interval_seconds: null,
      ...lifecycleOverrides,
    },
    backend_options: { kind: 'default' },
  }
}

const deployment: TaskDeploymentInstance = {
  deployment_instance_id: 'deployment-1',
  project_id: 'project-1',
  display_name: 'Barcode sync deployment',
  status: 'created',
  model_id: 'model-1',
  model_version_id: 'model-version-1',
  model_build_id: 'model-build-1',
  model_name: 'barcode-detector',
  model_scale: 'n',
  task_type: 'detection',
  source_kind: 'model-build',
  runtime_profile_id: 'runtime-profile-1',
  runtime_backend: 'tensorrt',
  device_name: 'cuda',
  runtime_precision: 'fp16',
  runtime_execution_mode: 'sync',
  runtime_configuration: runtimeConfiguration(2),
  input_size: { width: 640, height: 640 },
  labels: ['barcode'],
  created_at: '2026-07-10T01:00:00Z',
  updated_at: '2026-07-10T01:00:00Z',
  metadata: {},
}

const secondDeployment: TaskDeploymentInstance = {
  ...deployment,
  deployment_instance_id: 'deployment-2',
  display_name: 'Barcode cpu deployment',
  model_build_id: 'model-build-2',
  runtime_profile_id: 'runtime-profile-2',
  runtime_backend: 'openvino',
  device_name: 'cpu',
  runtime_precision: 'fp32',
  runtime_configuration: runtimeConfiguration(1, {
    keep_warm_enabled: true,
    keep_warm_interval_seconds: null,
  }),
  created_at: '2026-07-10T02:00:00Z',
  updated_at: '2026-07-10T02:00:00Z',
}

const status: TaskDeploymentProcessStatus = {
  deployment_instance_id: 'deployment-1',
  display_name: 'Barcode sync deployment',
  runtime_mode: 'sync',
  desired_state: 'running',
  observed_state: 'running',
  generation: 1,
  process_state: 'running',
  process_id: 8123,
  auto_restart: true,
  restart_count: 1,
  restart_count_rollover_count: 0,
  last_exit_code: null,
  last_error: null,
  instance_count: 2,
}

const coldHealth: TaskDeploymentRuntimeHealth = {
  ...status,
  healthy_instance_count: 2,
  warmed_instance_count: 0,
  pinned_output_total_bytes: 2048,
  instances: [
    { instance_id: 'worker-0', healthy: true, warmed: false, busy: false },
    { instance_id: 'worker-1', healthy: true, warmed: false, busy: false },
  ],
  keep_warm: { enabled: true },
  local_buffer_broker: { arena_id: 'local-buffer-main' },
  requested_runtime_configuration: {},
  effective_runtime_configuration: {
    cpu_device_resource_manager: {
      scheduling_policy: 'per_deployment_shared',
      cpu_physical_core_count: 8,
      reservations: [
        {
          deployment_instance_id: 'deployment-2',
          allocated_threads_per_instance: 3,
          allocated_thread_count: 6,
        },
      ],
    },
  },
  configuration_warnings: [],
}

const warmHealth: TaskDeploymentRuntimeHealth = {
  ...coldHealth,
  warmed_instance_count: 2,
  instances: coldHealth.instances.map((item) => ({ ...item, warmed: true })),
  keep_warm: { enabled: true, activated: true },
}

const loadedButIdleHealth: TaskDeploymentRuntimeHealth = {
  ...warmHealth,
  keep_warm: { enabled: true, activated: false },
}

const event: TaskDeploymentProcessEvent = {
  deployment_instance_id: 'deployment-1',
  runtime_mode: 'sync',
  sequence: 1,
  event_type: 'runtime.started',
  created_at: '2026-07-10T01:01:00Z',
  message: 'runtime process started',
  payload: {},
}

const runtimeCapabilities: DeploymentRuntimeCapabilities = {
  runtime_backend: 'openvino',
  device_name: 'cpu',
  available: true,
  hardware: {
    cpu_physical_core_count: 8,
    cpu_logical_processor_count: 16,
  },
  supported_backend_fields: [
    'performance_hint',
    'inference_num_threads',
    'num_streams',
  ],
  read_only_properties: {},
  default_runtime_configuration: {
    ...runtimeConfiguration(1),
    backend_options: {
      kind: 'openvino-cpu',
      performance_hint: 'latency',
      inference_num_threads: 8,
      num_streams: 1,
      scheduling_core_type: 'auto',
      enable_hyper_threading: 'auto',
      enable_cpu_pinning: 'auto',
    },
  },
  warnings: [],
}

const autoRuntimeCapabilities: DeploymentRuntimeCapabilities = {
  runtime_backend: 'openvino',
  device_name: 'auto',
  available: true,
  hardware: {
    cpu_physical_core_count: 8,
    cpu_logical_processor_count: 16,
  },
  supported_backend_fields: [
    'performance_hint',
    'num_requests',
  ],
  read_only_properties: {},
  default_runtime_configuration: {
    ...runtimeConfiguration(1),
    backend_options: {
      kind: 'openvino-auto',
      performance_hint: 'latency',
      num_requests: 'auto',
    },
  },
  warnings: [],
}

const gpuRuntimeCapabilities: DeploymentRuntimeCapabilities = {
  runtime_backend: 'openvino',
  device_name: 'gpu',
  available: true,
  hardware: {
    cpu_physical_core_count: 8,
    cpu_logical_processor_count: 16,
  },
  supported_backend_fields: [
    'performance_hint',
    'num_streams',
    'num_requests',
    'inference_precision',
  ],
  read_only_properties: {},
  default_runtime_configuration: {
    ...runtimeConfiguration(1),
    backend_options: {
      kind: 'openvino-gpu',
      performance_hint: 'latency',
      num_streams: 1,
      num_requests: 'auto',
      inference_precision: 'auto',
      queue_priority: 'auto',
      queue_throttle: 'auto',
    },
  },
  warnings: [],
}

const npuRuntimeCapabilities: DeploymentRuntimeCapabilities = {
  runtime_backend: 'openvino',
  device_name: 'npu',
  available: true,
  hardware: {
    cpu_physical_core_count: 8,
    cpu_logical_processor_count: 16,
  },
  supported_backend_fields: [
    'performance_hint',
    'num_requests',
    'inference_precision',
    'turbo',
    'tiles',
    'compilation_mode_params',
  ],
  read_only_properties: {
    npu_max_tiles: 2,
  },
  default_runtime_configuration: {
    ...runtimeConfiguration(1),
    backend_options: {
      kind: 'openvino-npu',
      performance_hint: 'latency',
      num_requests: 'auto',
      inference_precision: 'auto',
      turbo: 'auto',
      tiles: 'auto',
      compilation_mode_params: null,
    },
  },
  warnings: [],
}

const tensorrtRuntimeCapabilities: DeploymentRuntimeCapabilities = {
  runtime_backend: 'tensorrt',
  device_name: 'cuda:0',
  available: true,
  hardware: {},
  supported_backend_fields: [
    'optimization_profile_index',
    'pinned_output_buffer_enabled',
  ],
  read_only_properties: {},
  default_runtime_configuration: {
    ...runtimeConfiguration(1),
    backend_options: {
      kind: 'tensorrt',
      optimization_profile_index: 0,
      pinned_output_buffer_enabled: null,
      pinned_output_buffer_max_bytes: null,
    },
  },
  warnings: [],
}

const latestEvent: TaskDeploymentProcessEvent = {
  ...event,
  sequence: 2,
  event_type: 'runtime.warmup.completed',
  created_at: '2026-07-10T01:02:00Z',
  message: 'runtime warmup completed',
}

const detectionSourceModel: DeploymentSourceModelSummary = {
  model_id: 'detection-model',
  scope_kind: 'project',
  model_name: 'Detection model',
  model_type: 'yolo11',
  task_type: 'detection',
  model_scale: 's',
  metadata: {},
  version_count: 1,
  build_count: 0,
  available_versions: [],
}

const classificationSourceModel: DeploymentSourceModelSummary = {
  ...detectionSourceModel,
  model_id: 'classification-model',
  model_name: 'Classification model',
  task_type: 'classification',
}

const openvinoSourceModelDetail: DeploymentSourceModelDetail = {
  ...detectionSourceModel,
  build_count: 1,
  builds: [
    {
      model_build_id: 'openvino-build-1',
      source_model_version_id: 'model-version-1',
      build_format: 'openvino-ir',
      runtime_backend: 'openvino',
      runtime_precision: 'fp32',
      runtime_profile_id: null,
      conversion_task_id: 'conversion-task-1',
      file_ids: [],
      metadata: {},
      files: [],
    },
  ],
  versions: [],
}

function tensorrtSourceModelDetail(
  metadata: Record<string, unknown>,
): DeploymentSourceModelDetail {
  return {
    ...detectionSourceModel,
    build_count: 1,
    builds: [
      {
        model_build_id: 'tensorrt-build-1',
        source_model_version_id: 'model-version-1',
        build_format: 'tensorrt-engine',
        runtime_backend: 'tensorrt',
        runtime_precision: 'fp16',
        runtime_profile_id: null,
        conversion_task_id: 'conversion-task-1',
        file_ids: [],
        metadata,
        files: [],
      },
    ],
    versions: [],
  }
}

function sourceModelDetail(model: DeploymentSourceModelSummary): DeploymentSourceModelDetail {
  return { ...model, versions: [], builds: [] }
}

describe('DeploymentOperationsPage', () => {
  let pinia: Pinia
  let router: Router

  it('shows a cached empty list while revalidating, but not for another project', async () => {
    vi.mocked(listTaskDeployments).mockResolvedValue([])
    const first = mount(DeploymentOperationsPage, { global: { plugins: [pinia, i18n, router] } })
    await flushPromises()
    first.unmount()
    let finish!: (items: TaskDeploymentInstance[]) => void
    const pending = new Promise<TaskDeploymentInstance[]>(resolve => { finish = resolve })
    vi.mocked(listTaskDeployments).mockReturnValue(pending)
    const wrapper = mount(DeploymentOperationsPage, { global: { plugins: [pinia, i18n, router] } })
    await flushPromises()
    expect(wrapper.find('.deployment-empty-card').exists()).toBe(true)
    expect(wrapper.findComponent({ name: 'PageLoading' }).exists()).toBe(false)
    finish([])
    await flushPromises()
    let finishOther!: (items: TaskDeploymentInstance[]) => void
    vi.mocked(listTaskDeployments).mockReturnValue(new Promise(resolve => { finishOther = resolve }))
    useProjectStore(pinia).selectedProjectId = 'project-2'
    await flushPromises()
    expect(wrapper.find('.deployment-empty-card').exists()).toBe(false)
    expect(wrapper.findComponent({ name: 'PageLoading' }).exists()).toBe(true)
    finishOther([])
    await flushPromises()
  })

  it('probes the first page only until a status filter needs the remaining deployments', async () => {
    const rows = Array.from({ length: 25 }, (_, index) => ({
      ...deployment,
      deployment_instance_id: `deployment-${index + 1}`,
      display_name: `Deployment ${index + 1}`,
      updated_at: new Date(Date.UTC(2026, 0, 25 - index)).toISOString(),
      model_display_name: 'Barcode detector',
      model_version_number: 1,
    }))
    vi.mocked(listTaskDeployments).mockImplementation(async type => type === 'detection' ? rows : [])
    vi.mocked(runTaskDeploymentStatusAction).mockImplementation(async (_, id) => ({
      ...status, deployment_instance_id: id, process_state: 'stopped', observed_state: 'stopped',
    }))
    vi.mocked(runTaskDeploymentStatusAction).mockClear()
    vi.mocked(listTaskDeploymentEvents).mockClear()
    const devices = vi.spyOn(useSessionStore(pinia), 'ensureDeviceBootstrap')
    const wrapper = mount(DeploymentOperationsPage, { global: { plugins: [pinia, i18n, router] } })
    await flushPromises()

    expect(runTaskDeploymentStatusAction).toHaveBeenCalledTimes(20)
    expect(runTaskDeploymentStatusAction).not.toHaveBeenCalledWith('detection', 'deployment-25', 'sync', 'status')
    expect(listTaskDeploymentEvents).not.toHaveBeenCalled()
    expect(devices).not.toHaveBeenCalled()

    const filter = wrapper.findAllComponents(SelectField).find(field => field.props('modelValue') === 'all')!
    filter.vm.$emit('update:modelValue', 'stopped')
    await flushPromises()
    expect(runTaskDeploymentStatusAction).toHaveBeenCalledTimes(25)
    expect(runTaskDeploymentStatusAction).toHaveBeenCalledWith('detection', 'deployment-25', 'sync', 'status')

    await wrapper.get('.deployment-ops-navigation [data-deployment-action="capabilities"]').trigger('click')
    expect(devices).toHaveBeenCalledTimes(1)
  })

  it('shows a missing target without opening the first instance', async () => {
    await router.push({ path: '/deployments', query: { deployment: 'unknown' } })
    const wrapper = mount(DeploymentOperationsPage, { global: { plugins: [pinia, i18n, router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('当前项目中找不到指定部署实例')
    expect(document.body.querySelector('[data-deployment-action="copy-id"]')).toBeNull()
    expect(listTaskDeploymentEvents).not.toHaveBeenCalled()
  })

  it('opens the requested deployment details and reads its runtime state', async () => {
    await router.push({ path: '/deployments', query: { deployment: deployment.deployment_instance_id } })
    mount(DeploymentOperationsPage, { global: { plugins: [pinia, i18n, router] } })
    await flushPromises()
    expect(document.body.textContent).toContain('实例信息')
    expect(document.body.querySelector('button.drawer-inline-toggle')).toBeNull()
    const copyIdButton = document.body.querySelector('button[data-deployment-action="copy-id"]') as HTMLButtonElement | null
    expect(copyIdButton).toBeTruthy()
    expect(document.body.querySelector('.drawer-id-copy__tooltip')?.textContent).toContain(deployment.deployment_instance_id)
    expect(runTaskDeploymentStatusAction).toHaveBeenCalledWith('detection', deployment.deployment_instance_id, 'sync', 'status')
    expect(vi.mocked(runTaskDeploymentStatusAction).mock.calls.every(call => call[3] === 'status')).toBe(true)
  })

  it('只读用户不启动需要写权限的部署导入面板，权限收回后卸载面板', async () => {
    const session = useSessionStore(pinia)
    session.currentUser!.scopes = ['models:read']
    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router], stubs: { DeploymentTransferPanel: { name: 'DeploymentTransferPanel', template: '<div />', methods: { exportFor: () => undefined } } } },
    })
    await flushPromises()
    expect(wrapper.findComponent({ name: 'DeploymentTransferPanel' }).exists()).toBe(false)
    session.currentUser!.scopes.push('models:write')
    await nextTick()
    expect(wrapper.findComponent({ name: 'DeploymentTransferPanel' }).exists()).toBe(true)
    session.currentUser!.scopes = ['models:read']
    await nextTick()
    expect(wrapper.findComponent({ name: 'DeploymentTransferPanel' }).exists()).toBe(false)
    session.currentUser!.scopes = ['models:write']
    await nextTick()
    expect(wrapper.findComponent({ name: 'DeploymentTransferPanel' }).exists()).toBe(false)
  })

  beforeEach(async () => {
    document.body.innerHTML = ''
    document.body.style.overflow = ''
    router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/deployments', component: DeploymentOperationsPage },
        { path: '/inference', component: { template: '<div />' } },
        { path: '/models', component: { template: '<div />' } },
        { path: '/applications', component: { template: '<div />' } },
      ],
    })
    await router.push('/deployments')
    setI18nLocale('zh-CN')
    pinia = createPinia()
    const projectStore = useProjectStore(pinia)
    const sessionStore = useSessionStore(pinia)

    projectStore.projects = [{ project_id: 'project-1', display_name: 'Project 1', description: '' }]
    projectStore.selectedProjectId = 'project-1'
    sessionStore.currentUser = {
      principal_id: 'user-1',
      principal_type: 'user',
      project_ids: ['project-1'],
      scopes: ['models:write', 'models:read'],
      username: 'tester',
      display_name: 'Tester',
      auth_provider_kind: 'local',
      auth_credential_kind: 'session',
    }
    sessionStore.accessToken = 'test-token'
    sessionStore.bootstrap = {
      auth_mode: 'local',
      bearer_auth_enabled: true,
      websocket_query_token_enabled: true,
      default_project_id: 'project-1',
      projects: [],
      capabilities: { anomaly_runtime_precisions: { patchcore: { default: { openvino: ['fp32'] } } } },
      features: {},
      limits: {},
      devices: {
        cuda: { available: true, device_count: 1 },
        gpu: { available: true, devices: [{ name: 'GPU 0' }] },
        openvino: {
          installed: true,
          available_devices: ['CPU', 'GPU.0', 'NPU'],
        },
        tensorrt: {
          installed: true,
        },
      },
    } as never

    vi.mocked(listTaskDeployments).mockImplementation(async (taskType: ModelTaskType) => (
      taskType === 'detection' ? [deployment] : []
    ))
    vi.mocked(runTaskDeploymentStatusAction).mockImplementation(
      async (_taskType: ModelTaskType, _deploymentId: string, mode: string, action: DeploymentStatusAction) => ({
        ...status,
        deployment_instance_id: _deploymentId,
        display_name: _deploymentId,
        runtime_mode: mode,
        process_state: action === 'stop' ? 'stopped' : 'running',
      }),
    )
    vi.mocked(runTaskDeploymentHealthAction).mockImplementation(
      async (_taskType: ModelTaskType, _deploymentId: string, mode: string, action: DeploymentHealthAction) => ({
        ...(action === 'warmup' ? warmHealth : coldHealth),
        deployment_instance_id: _deploymentId,
        display_name: _deploymentId,
        runtime_mode: mode,
      }),
    )
    vi.mocked(listTaskDeploymentEvents).mockResolvedValue([event])
    vi.mocked(getDeploymentRuntimeCapabilities).mockImplementation(async (backend, device) => {
      if (backend === 'tensorrt') return tensorrtRuntimeCapabilities
      if (device === 'cpu') return runtimeCapabilities
      if (device.startsWith('gpu')) return gpuRuntimeCapabilities
      if (device === 'npu') return npuRuntimeCapabilities
      return autoRuntimeCapabilities
    })
    vi.mocked(createTaskDeployment).mockImplementation(async (input) => ({
      ...secondDeployment,
      deployment_instance_id: 'created-deployment',
      task_type: input.taskType,
      runtime_backend: input.runtimeBackend ?? 'openvino',
      runtime_precision: input.runtimePrecision ?? 'fp32',
      device_name: input.deviceName ?? '',
      runtime_configuration: input.runtimeConfiguration,
      display_name: input.displayName ?? '',
    }))
  })

  afterEach(() => {
    vi.clearAllMocks()
  })

  it('omits redundant section kicker labels from the deployment page', async () => {
    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    expect(wrapper.find('.page-kicker').exists()).toBe(false)
    await wrapper.get('[data-deployment-action="create-wizard"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.deployment-create-panel .page-kicker').exists()).toBe(false)
  })

  it('localizes runtime mode choices without changing their protocol values', async () => {
    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    const runtimeModeSelect = wrapper.find('[data-deployment-filter="runtime-mode"] .ui-select')
    expect(runtimeModeSelect.find('.ui-select__button').text()).toContain('同步')

    await runtimeModeSelect.find('.ui-select__button').trigger('click')
    await nextTick()
    expect(runtimeModeSelect.findAll('.ui-select__option').map((item) => item.text())).toEqual([
      '同步',
      '异步',
    ])

    await runtimeModeSelect.findAll('.ui-select__option')[1]!.trigger('click')
    await flushPromises()
    expect(runTaskDeploymentStatusAction).toHaveBeenLastCalledWith('detection', 'deployment-1', 'async', 'status')

    setI18nLocale('en-US')
    await nextTick()
    expect(runtimeModeSelect.find('.ui-select__button').text()).toContain('Asynchronous')
    await runtimeModeSelect.find('.ui-select__button').trigger('click')
    await nextTick()
    expect(runtimeModeSelect.findAll('.ui-select__option').map((item) => item.text())).toEqual([
      'Synchronous',
      'Asynchronous',
    ])

    setI18nLocale('ja-JP')
    await nextTick()
    await runtimeModeSelect.find('.ui-select__button').trigger('click')
    await nextTick()
    expect(runtimeModeSelect.findAll('.ui-select__option').map((item) => item.text())).toEqual([
      '同期',
      '非同期',
    ])

    setI18nLocale('ko-KR')
    await nextTick()
    await runtimeModeSelect.find('.ui-select__button').trigger('click')
    await nextTick()
    expect(runtimeModeSelect.findAll('.ui-select__option').map((item) => item.text())).toEqual([
      '동기',
      '비동기',
    ])
  })

  it('renders four deterministic deployment status indicators with localized accessible details', async () => {
    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    const statusGroup = () => wrapper.find('[data-deployment-id="deployment-1"] .deployment-instance-card__states')
    const indicators = statusGroup().findAll('.deployment-status-indicator__block')
    expect(indicators).toHaveLength(4)
    expect(indicators.map((item) => item.attributes('data-status-channel'))).toEqual([
      'deployment',
      'process',
      'desired',
      'observed',
    ])
    expect(indicators.map((item) => item.attributes('data-status-value'))).toEqual([
      'created',
      'running',
      'running',
      'running',
    ])
    expect(indicators.map((item) => item.attributes('data-status-tone'))).toEqual([
      'warning',
      'success',
      'success',
      'success',
    ])

    for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ko-KR'] as const) {
      setI18nLocale(locale)
      await nextTick()
      expect(statusGroup().attributes('aria-label')).toBe([
        `${i18n.global.t('deploymentOps.columns.status')}：created`,
        `${i18n.global.t('deploymentOps.fields.processState')}：running`,
        `${i18n.global.t('deploymentOps.fields.desiredState')}：running`,
        `${i18n.global.t('deploymentOps.fields.observedState')}：running`,
      ].join(' · '))
    }
  })

  it('uses operational override colors for failed and stopped runtime states', async () => {
    vi.mocked(runTaskDeploymentStatusAction).mockResolvedValue({
      ...status,
      process_state: 'crashed',
      desired_state: 'stopped',
      observed_state: 'failed',
    })
    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    const indicators = wrapper.findAll('[data-deployment-id="deployment-1"] .deployment-status-indicator__block')
    expect(indicators.map((item) => item.attributes('data-status-tone'))).toEqual([
      'warning',
      'danger',
      'neutral',
      'danger',
    ])
  })

  it('renders deployment runtime health and dispatches runtime actions', async () => {
    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('Barcode sync deployment')
    expect(wrapper.text()).not.toContain('运行中')
    expect(wrapper.text()).not.toContain('running / running / running')
    expect(wrapper.text()).not.toContain('2048')
    expect(wrapper.text()).not.toContain('runtime.started')
    const deploymentCard = wrapper.find('[data-deployment-id="deployment-1"]')
    expect(wrapper.text()).not.toContain('项目：')
    const navActions = wrapper.get('.deployment-ops-navigation__actions')
    expect(navActions.text()).toContain('设备能力')
    expect(navActions.text()).toContain('导入部署实例')
    expect(navActions.text()).toContain('新建部署')
    expect(deploymentCard.text()).not.toContain('deployment-1')
    expect(deploymentCard.text()).not.toContain('model-version-1')
    expect(deploymentCard.text()).not.toContain('model-build-1')
    const modelCell = deploymentCard.get('.deployment-model-cell')
    expect(modelCell.text()).toContain('barcode-detector')
    expect(modelCell.text()).not.toContain('目标检测')
    expect(modelCell.element.closest('td')?.getAttribute('title')).toBe('目标检测 · barcode-detector')
    expect(deploymentCard.text()).not.toContain('· n')
    const runtimeBadge = deploymentCard.get('.deployment-runtime-badge[role="img"]')
    expect(runtimeBadge.attributes('aria-label')).toBe('TensorRT FP16 · CUDA')
    expect(runtimeBadge.attributes('title')).toBe('TensorRT FP16 · CUDA')
    expect(runtimeBadge.text()).toBe('')
    expect(deploymentCard.findAll('[data-deployment-action]').map((item) => item.attributes('data-deployment-action'))).toEqual([
      'status-details',
    ])
    expect(getRowMenuItem(wrapper, 'deployment-1', 'stop')).toBeTruthy()
    expect(runTaskDeploymentStatusAction).toHaveBeenCalledWith('detection', 'deployment-1', 'sync', 'status')
    expect(runTaskDeploymentHealthAction).toHaveBeenCalledWith('detection', 'deployment-1', 'sync', 'health')

    await findDeploymentActionButton(wrapper, 'deployment-1', 'status-details').trigger('click')
    await flushPromises()
    expect(document.body.textContent).toContain('实例信息')
    expect(document.body.querySelector('button.drawer-inline-toggle')).toBeNull()
    const copyIdButton = document.body.querySelector('button[data-deployment-action="copy-id"]') as HTMLButtonElement | null
    expect(copyIdButton).toBeTruthy()
    const idTooltipText = document.body.querySelector('.drawer-id-copy__tooltip')?.textContent ?? ''
    expect(idTooltipText).toContain('deployment-1')
    expect(idTooltipText).not.toContain('model-version-1')
    expect(idTooltipText).toContain('model-build-1')

    await clickDrawerTab('接口')
    expect(document.body.textContent).toContain('640 × 640')

    await clickDrawerTab('诊断')
    const diagText = document.body.textContent ?? ''
    expect(diagText).toContain('2048')
    expect(diagText).toContain('runtime.started')

    await clickDocumentButton('预热')
    await flushPromises()
    expect(runTaskDeploymentHealthAction).toHaveBeenCalledWith('detection', 'deployment-1', 'sync', 'warmup')

    await clickDocumentButton('重置')
    await flushPromises()
    await clickButtonByText(wrapper, '确认重置')
    await flushPromises()
    expect(runTaskDeploymentHealthAction).toHaveBeenCalledWith('detection', 'deployment-1', 'sync', 'reset')

    await triggerRowMenuAction(wrapper, 'deployment-1', 'stop')
    await clickButtonByText(wrapper, '确认停止')
    await flushPromises()
    expect(runTaskDeploymentStatusAction).toHaveBeenCalledWith('detection', 'deployment-1', 'sync', 'stop')
  })

  it('renders the OpenVINO CPU shared configuration as a readable summary', async () => {
    vi.mocked(listTaskDeployments).mockImplementation(async (taskType: ModelTaskType) => (
      taskType === 'detection' ? [deployment, secondDeployment] : []
    ))
    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    await findDeploymentActionButton(wrapper, 'deployment-2', 'status-details').trigger('click')
    await flushPromises()
    await clickDrawerTab('运行配置')

    const drawerText = document.body.textContent ?? ''
    expect(drawerText).toContain('当前部署线程容量 / 物理核心')
    expect(drawerText).toContain('6 / 8')
    expect(drawerText).toContain('每实例有效线程')
    expect(drawerText).toContain('按部署共享 CPU')
  })

  it('moves keep-warm details out of deployment cards and into the status drawer', async () => {
    const explicitIntervalDeployment: TaskDeploymentInstance = {
      ...secondDeployment,
      deployment_instance_id: 'deployment-3',
      runtime_configuration: runtimeConfiguration(1, {
        keep_warm_enabled: true,
        keep_warm_interval_seconds: 0.02,
      }),
    }
    vi.mocked(listTaskDeployments).mockImplementation(async (taskType: ModelTaskType) => (
      taskType === 'detection' ? [deployment, secondDeployment, explicitIntervalDeployment] : []
    ))
    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    const enabledCard = wrapper.find('[data-deployment-id="deployment-2"]')
    const explicitIntervalCard = wrapper.find('[data-deployment-id="deployment-3"]')
    const disabledCard = wrapper.find('[data-deployment-id="deployment-1"]')
    expect(enabledCard.text()).not.toContain('保持设备活跃')
    expect(explicitIntervalCard.text()).not.toContain('保持设备活跃')
    expect(disabledCard.find('.deployment-instance-card__keep-warm').exists()).toBe(false)

    await findDeploymentActionButton(wrapper, 'deployment-2', 'status-details').trigger('click')
    await flushPromises()
    expect(document.body.textContent).toContain('启用 · 0.1 s')
  })

  it('keeps warmup available when sessions are loaded but device keep-warm is inactive', async () => {
    vi.mocked(runTaskDeploymentHealthAction).mockImplementation(
      async (_taskType: ModelTaskType, _deploymentId: string, mode: string, action: DeploymentHealthAction) => ({
        ...(action === 'warmup' ? warmHealth : loadedButIdleHealth),
        deployment_instance_id: _deploymentId,
        display_name: _deploymentId,
        runtime_mode: mode,
      }),
    )
    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    await findDeploymentActionButton(wrapper, 'deployment-1', 'status-details').trigger('click')
    await flushPromises()
    await clickDrawerTab('诊断')
    await clickDocumentButton('预热')
    await flushPromises()

    expect(runTaskDeploymentHealthAction).toHaveBeenCalledWith(
      'detection',
      'deployment-1',
      'sync',
      'warmup',
    )
  })

  it('renders deployment events newest first without depending on API order', async () => {
    vi.mocked(listTaskDeploymentEvents).mockResolvedValue([event, latestEvent])

    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    await findDeploymentActionButton(wrapper, 'deployment-1', 'status-details').trigger('click')
    await flushPromises()
    await clickDrawerTab('诊断')
    const renderedEvents = [...document.querySelectorAll('.drawer-table-card tbody tr')]
    expect(renderedEvents).toHaveLength(2)
    expect(renderedEvents[0]?.textContent).toContain('runtime.warmup.completed')
    expect(renderedEvents[1]?.textContent).toContain('runtime.started')
  })

  it('refreshes all runtime states and scopes busy buttons to the operated deployment', async () => {
    vi.mocked(listTaskDeployments).mockImplementation(async (taskType: ModelTaskType) => (
      taskType === 'detection' ? [deployment, secondDeployment] : []
    ))

    let resolveStop!: (value: TaskDeploymentProcessStatus) => void
    const stopPromise = new Promise<TaskDeploymentProcessStatus>((resolve) => {
      resolveStop = resolve
    })

    vi.mocked(runTaskDeploymentStatusAction).mockImplementation(
      async (_taskType: ModelTaskType, deploymentId: string, mode: string, action: DeploymentStatusAction) => {
        if (deploymentId === 'deployment-1' && action === 'stop') {
          return stopPromise
        }
        return {
          ...status,
          deployment_instance_id: deploymentId,
          display_name: deploymentId,
          runtime_mode: mode,
          process_state: action === 'stop' ? 'stopped' : 'running',
        }
      },
    )

    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    expect(runTaskDeploymentStatusAction).toHaveBeenCalledWith('detection', 'deployment-1', 'sync', 'status')
    expect(runTaskDeploymentStatusAction).toHaveBeenCalledWith('detection', 'deployment-2', 'sync', 'status')
    expect(getRowMenuItem(wrapper, 'deployment-1', 'stop')?.disabled).toBe(false)
    expect(getRowMenuItem(wrapper, 'deployment-2', 'stop')?.disabled).toBe(false)

    await triggerRowMenuAction(wrapper, 'deployment-1', 'stop')
    await clickButtonByText(wrapper, '确认停止')
    await nextTick()

    expect(getRowMenuItem(wrapper, 'deployment-1', 'stop')?.disabled).toBe(true)
    expect(getRowMenuItem(wrapper, 'deployment-2', 'stop')?.disabled).toBe(false)

    resolveStop({
      ...status,
      deployment_instance_id: 'deployment-1',
      display_name: 'deployment-1',
      runtime_mode: 'sync',
      desired_state: 'stopped',
      observed_state: 'stopped',
      process_state: 'stopped',
    })
    await flushPromises()

    expect(getRowMenuItem(wrapper, 'deployment-2', 'stop')?.disabled).toBe(false)
  })

  it('refreshes selected deployment runtime without flashing card state or disabling actions', async () => {
    vi.mocked(listTaskDeployments).mockImplementation(async (taskType: ModelTaskType) => (
      taskType === 'detection' ? [deployment, secondDeployment] : []
    ))

    const wrapper = mount(DeploymentOperationsPage, {
      global: {
        plugins: [pinia, i18n, router],
      },
    })
    await flushPromises()

    let resolveSelectedStatus!: (value: TaskDeploymentProcessStatus) => void
    const selectedStatusPromise = new Promise<TaskDeploymentProcessStatus>((resolve) => {
      resolveSelectedStatus = resolve
    })

    vi.mocked(runTaskDeploymentStatusAction).mockClear()
    vi.mocked(runTaskDeploymentHealthAction).mockClear()
    vi.mocked(runTaskDeploymentStatusAction).mockImplementation(
      async (_taskType: ModelTaskType, deploymentId: string, mode: string, action: DeploymentStatusAction) => {
        if (deploymentId === 'deployment-2' && action === 'status') {
          return selectedStatusPromise
        }
        return {
          ...status,
          deployment_instance_id: deploymentId,
          display_name: deploymentId,
          runtime_mode: mode,
          process_state: action === 'stop' ? 'stopped' : 'running',
        }
      },
    )

    await findDeploymentActionButton(wrapper, 'deployment-2', 'status-details').trigger('click')
    await nextTick()

    expect(runTaskDeploymentStatusAction).toHaveBeenCalledWith('detection', 'deployment-2', 'sync', 'status')
    expect(wrapper.text()).not.toContain('刷新中')
    expect(getRowMenuItem(wrapper, 'deployment-2', 'stop')?.disabled).toBe(false)
    expect(getRowMenuItem(wrapper, 'deployment-1', 'stop')?.disabled).toBe(false)

    resolveSelectedStatus({
      ...status,
      deployment_instance_id: 'deployment-2',
      display_name: 'deployment-2',
      runtime_mode: 'sync',
      desired_state: 'running',
      process_state: 'running',
    })
    await flushPromises()

    expect(runTaskDeploymentHealthAction).toHaveBeenCalledWith('detection', 'deployment-2', 'sync', 'health')
    expect(getRowMenuItem(wrapper, 'deployment-2', 'stop')?.disabled).toBe(false)
  })

  it('keeps picker content stable while a new task type loads and replaces it atomically', async () => {
    let resolveClassificationModels!: (models: DeploymentSourceModelSummary[]) => void
    const classificationModelsPromise = new Promise<DeploymentSourceModelSummary[]>((resolve) => {
      resolveClassificationModels = resolve
    })
    vi.mocked(listDeploymentSourceModels).mockImplementation(async (_projectId, taskType) => (
      taskType === 'classification'
        ? classificationModelsPromise
        : [detectionSourceModel]
    ))
    vi.mocked(getDeploymentSourceModelDetail).mockImplementation(async (_projectId, modelId) => (
      sourceModelDetail(modelId === classificationSourceModel.model_id ? classificationSourceModel : detectionSourceModel)
    ))

    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router] },
    })
    await flushPromises()
    await openSourcePickerFromWizard(wrapper)

    const pickerShell = wrapper.get('.model-picker-shell')
    expect(pickerShell.text()).toContain('Detection model')
    await clickButtonByText(wrapper, '图像分类')
    await nextTick()

    const pickerBody = wrapper.find('.model-picker-shell__body')
    expect(pickerBody.attributes('aria-busy')).toBe('true')
    expect(pickerBody.text()).toContain('Detection model')

    resolveClassificationModels([classificationSourceModel])
    await flushPromises()

    expect(pickerBody.attributes('aria-busy')).toBe('false')
    expect(pickerBody.text()).not.toContain('Detection model')
    expect(pickerBody.text()).toContain('Classification model')
  })

  it('keeps nested anomaly thresholds and prevents blank or invalid overrides', async () => {
    const source: DeploymentSourceModelSummary = { ...detectionSourceModel, model_id: 'patchcore-id', model_name: 'PatchCore', task_type: 'anomaly', model_type: 'patchcore', model_scale: 'default' }
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([source])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue({
      ...openvinoSourceModelDetail,
      ...source,
      builds: [
        { ...openvinoSourceModelDetail.builds[0], runtime_precision: 'fp32' },
        { ...openvinoSourceModelDetail.builds[0], model_build_id: 'old-build', runtime_precision: 'int8' },
      ],
      versions: [{
        model_version_id: 'model-version-1',
        version_number: 1, source_kind: 'training', file_ids: [], files: [],
        metadata: { anomaly_artifact: { active_thresholds: { image_threshold: 0.000742, pixel_threshold: 0 } } },
      }],
    })
    const wrapper = mount(DeploymentOperationsPage, { global: { plugins: [pinia, i18n, router] } })
    await flushPromises()
    await openSourcePickerFromWizard(wrapper)
    const picker = wrapper.get('.model-picker-shell')
    await picker.findAll('button').find(b => b.text().includes('异常检测'))!.trigger('click')
    await flushPromises()
    expect(vi.mocked(listDeploymentSourceModels).mock.calls.at(-1)?.[1]).toBe('anomaly')
    expect(picker.get('button[title*="未通过验收"]').attributes('disabled')).toBeDefined()
    await picker.findAll('button').find(b => b.text().includes('用于部署'))!.trigger('click')
    await flushPromises()
    await clickButtonByText(wrapper, '下一步')
    await flushPromises()
    const section = wrapper.get('[data-anomaly-threshold-section]')
    expect(section.text()).toContain('整图 0.000742 / 像素 0.00')
    await section.get('input[type="checkbox"]').setValue(true)
    const [image, pixel] = section.findAll<HTMLInputElement>('input[type="number"]')
    expect(image.element.value).toBe('0.000742')
    expect(pixel.element.value).toBe('0')
    const review = wrapper.findAll('button').find(button => button.text().includes('检查配置'))!
    await image.setValue('')
    expect(image.element.value).toBe('')
    expect(review.attributes('disabled')).toBeDefined()
    await image.setValue('1.01')
    expect(review.attributes('disabled')).toBeDefined()
    await image.setValue('0.000017')
    expect(review.attributes('disabled')).toBeUndefined()
    await submitWizardFromConfig(wrapper)
    expect(vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0].anomalyThresholdsOverride)
      .toEqual({ image_threshold: 0.000017, pixel_threshold: 0 })
  })

  it('renders guarded OpenVINO CPU controls with shared select components', async () => {
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue(openvinoSourceModelDetail)

    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router] },
    })
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)

    const initialDeviceField = findFieldByText(wrapper, '设备')
    expect(initialDeviceField.find('.ui-select__button').text()).toContain('OpenVINO AUTO（默认）')
    expect(wrapper.text()).not.toContain('并行推理流数')

    const requestsField = findFieldByText(wrapper, 'OpenVINO 并发推理请求数')
    expect(requestsField.find('.ui-select__button').text()).toContain('自动（推荐）')
    await requestsField.find('.ui-select__button').trigger('click')
    await nextTick()
    const manualOption = requestsField.findAll('.ui-select__option').find((item) => item.text().includes('手动指定'))
    expect(manualOption, 'manual infer request option exists').toBeTruthy()
    await manualOption!.trigger('click')
    await nextTick()
    expect(requestsField.find('.field-control-row').exists()).toBe(true)
    expect(requestsField.find('input').attributes('type')).toBe('number')
    expect(requestsField.find('input').attributes('min')).toBe('1')

    const deviceField = findFieldByText(wrapper, '设备')
    await deviceField.find('.ui-select__button').trigger('click')
    await nextTick()
    const cpuOption = deviceField.findAll('.ui-select__option').find((item) => item.text().includes('OpenVINO CPU'))
    expect(cpuOption, 'OpenVINO CPU option exists').toBeTruthy()
    await cpuOption!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).not.toContain('平台性能目标')
    expect(wrapper.text()).toContain('OpenVINO 性能策略')
    expect(wrapper.text()).toContain('OpenVINO 推理线程数')
    expect(wrapper.text()).toContain('保持设备活跃')
    expect(wrapper.text()).not.toContain('设备保活间隔（秒）')
    expect(wrapper.findAll('select')).toHaveLength(0)
    expect(wrapper.find('.deployment-create-grid').findAll('small')).toHaveLength(0)

    const threadsField = findFieldByText(wrapper, 'OpenVINO 推理线程数')
    expect(threadsField.find('.ui-select__button').text()).toContain('8')
    await threadsField.find('.ui-select__button').trigger('click')
    await nextTick()
    expect(threadsField.findAll('.ui-select__option')).toHaveLength(8)

    const streamsInput = findFieldByText(wrapper, '并行推理流数').find('input')
    expect(streamsInput.attributes('type')).toBe('number')
    expect(streamsInput.attributes('min')).toBe('1')
    expect((streamsInput.element as HTMLInputElement).value).toBe('1')
    await streamsInput.setValue('0')
    await streamsInput.trigger('blur')
    expect((streamsInput.element as HTMLInputElement).value).toBe('1')

    setI18nLocale('en-US')
    await nextTick()
    expect(wrapper.text()).toContain('OpenVINO Performance Hint')
    expect(wrapper.text()).toContain('OpenVINO Inference Threads')
    expect(wrapper.text()).toContain('Keep Device Active')
    expect(wrapper.text()).not.toContain('Keep-Warm Interval (Seconds)')
    expect(wrapper.text()).not.toContain('OpenVINO 性能策略')

    setI18nLocale('ja-JP')
    await nextTick()
    expect(wrapper.text()).toContain('OpenVINO パフォーマンス戦略')
    expect(wrapper.text()).toContain('デバイスをアクティブに維持')
    expect(wrapper.text()).not.toContain('デバイス維持間隔（秒）')

    setI18nLocale('ko-KR')
    await nextTick()
    expect(wrapper.text()).toContain('OpenVINO 성능 전략')
    expect(wrapper.text()).toContain('장치 활성 상태 유지')
    expect(wrapper.text()).not.toContain('장치 활성 유지 간격(초)')
  })

  it('distinguishes duplicate formats and submits the exact selected build', async () => {
    const first = openvinoSourceModelDetail.builds[0]!
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue({
      ...openvinoSourceModelDetail, build_count: 2,
      builds: [first, { ...first, model_build_id: 'openvino-build-2', conversion_task_id: 'conversion-task-2' }],
    })
    const wrapper = mount(DeploymentOperationsPage, { global: { plugins: [pinia, i18n, router] } })
    await flushPromises()
    await wrapper.get('[data-deployment-action="create-wizard"]').trigger('click')
    await flushPromises()
    const second = wrapper.get('[role="radio"][aria-label*="conversion-task-2"]')
    await second.trigger('click')
    await flushPromises()
    await clickButtonByText(wrapper, '下一步')
    await flushPromises()
    await submitWizardFromConfig(wrapper)
    expect(vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0].modelBuildId).toBe('openvino-build-2')
    wrapper.unmount()
  })

  it('requires a successful environment check before proceeding and allows retry', async () => {
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue(openvinoSourceModelDetail)
    vi.mocked(getDeploymentRuntimeCapabilities).mockResolvedValueOnce({ ...autoRuntimeCapabilities, available: false })
    const wrapper = mount(DeploymentOperationsPage, { global: { plugins: [pinia, i18n, router] } })
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)
    const review = () => wrapper.findAll('button').find(button => button.text().includes('检查配置'))!
    expect(wrapper.text()).toContain('当前环境不可用')
    expect(review().attributes('disabled')).toBeDefined()
    await clickButtonByText(wrapper, '重试')
    await flushPromises()
    expect(review().attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('disables device keep-warm by default and submits an explicit per-deployment override', async () => {
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue(openvinoSourceModelDetail)

    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router] },
    })
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)

    const keepWarmField = findFieldByText(wrapper, '保持设备活跃')
    expect(keepWarmField.find('.ui-select__button').text()).toContain('禁用')
    expect(wrapper.text()).not.toContain('设备保活间隔（秒）')

    await submitWizardFromConfig(wrapper)
    expect(vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0]
      .runtimeConfiguration.lifecycle.keep_warm_enabled).toBe(false)
    expect(vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0]
      .runtimeConfiguration.lifecycle.keep_warm_interval_seconds).toBe(0.1)

    await clickButtonByText(wrapper, '完成')
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)
    const keepWarmField2 = findFieldByText(wrapper, '保持设备活跃')
    await keepWarmField2.find('.ui-select__button').trigger('click')
    await nextTick()
    const enabledOption = keepWarmField2.findAll('.ui-select__option')
      .find((item) => item.text().includes('启用'))
    expect(enabledOption, 'keep-warm enabled option exists').toBeTruthy()
    await enabledOption!.trigger('click')
    await nextTick()

    const keepWarmIntervalInput = findFieldByText(wrapper, '设备保活间隔（秒）').find('input')
    expect(keepWarmIntervalInput.attributes('type')).toBe('number')
    expect(keepWarmIntervalInput.attributes('min')).toBe('0.01')
    expect(keepWarmIntervalInput.attributes('step')).toBe('0.01')
    expect((keepWarmIntervalInput.element as HTMLInputElement).value).toBe('0.1')
    await keepWarmIntervalInput.setValue('0')
    await keepWarmIntervalInput.trigger('blur')
    expect((keepWarmIntervalInput.element as HTMLInputElement).value).toBe('0.1')
    await keepWarmIntervalInput.setValue('0.25')

    await submitWizardFromConfig(wrapper)

    expect(vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0]
      .runtimeConfiguration.lifecycle.keep_warm_enabled).toBe(true)
    expect(vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0]
      .runtimeConfiguration.lifecycle.keep_warm_interval_seconds).toBe(0.25)
  })

  it('distinguishes FP32 model artifact precision from the OpenVINO GPU execution precision hint', async () => {
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue(openvinoSourceModelDetail)

    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router] },
    })
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)
    await clickButtonByText(wrapper, '上一步')
    await nextTick()

    const sourcePrecision = wrapper.findAll('.wizard-summary-strip > div')
      .find((item) => item.text().includes('模型文件精度'))
    expect(sourcePrecision, 'model artifact precision exists').toBeTruthy()
    expect(sourcePrecision!.text()).toContain('FP32')

    setI18nLocale('en-US')
    await nextTick()
    expect(wrapper.text()).toContain('Model Artifact Precision')
    setI18nLocale('ja-JP')
    await nextTick()
    expect(wrapper.text()).toContain('モデルファイル精度')
    setI18nLocale('ko-KR')
    await nextTick()
    expect(wrapper.text()).toContain('모델 파일 정밀도')
    setI18nLocale('zh-CN')
    await nextTick()

    await clickButtonByText(wrapper, '下一步')
    await nextTick()

    const deviceField = findFieldByText(wrapper, '设备')
    await deviceField.find('.ui-select__button').trigger('click')
    await nextTick()
    const gpuOption = deviceField.findAll('.ui-select__option')
      .find((item) => item.text().includes('OpenVINO GPU'))
    expect(gpuOption, 'OpenVINO GPU option exists').toBeTruthy()
    await gpuOption!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('并行推理流数')
    const precisionField = findFieldByText(wrapper, 'OpenVINO 执行精度')
    expect(precisionField.find('.ui-select__button').text()).toContain('自动（推荐）')
    await precisionField.find('.ui-select__button').trigger('click')
    await nextTick()
    const precisionOptions = precisionField.findAll('.ui-select__option')
    expect(precisionOptions.map((item) => item.text())).toEqual([
      '自动（推荐）',
      'FP16',
      'FP32',
    ])
    await precisionOptions[1]!.trigger('click')

    setI18nLocale('en-US')
    await nextTick()
    expect(wrapper.text()).toContain('OpenVINO Inference Precision')
    setI18nLocale('ja-JP')
    await nextTick()
    expect(wrapper.text()).toContain('OpenVINO 実行精度')
    setI18nLocale('ko-KR')
    await nextTick()
    expect(wrapper.text()).toContain('OpenVINO 실행 정밀도')

    await submitWizardFromConfig(wrapper)

    expect(createTaskDeployment).toHaveBeenCalledTimes(1)
    const createInput = vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0]
    expect(createInput?.runtimePrecision).toBe('fp32')
    expect(createInput?.runtimeConfiguration.backend_options).toMatchObject({
      kind: 'openvino-gpu',
      inference_precision: 'f16',
    })
  })

  it('renders and submits the complete capability-driven OpenVINO NPU configuration', async () => {
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue(openvinoSourceModelDetail)

    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router] },
    })
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)

    const deviceField = findFieldByText(wrapper, '设备')
    await deviceField.find('.ui-select__button').trigger('click')
    await nextTick()
    const npuOption = deviceField.findAll('.ui-select__option').find((item) => item.text().includes('OpenVINO NPU'))
    expect(npuOption, 'OpenVINO NPU option exists').toBeTruthy()
    await npuOption!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).not.toContain('并行推理流数')
    expect(wrapper.text()).not.toContain('OpenVINO 推理线程数')
    expect(wrapper.text()).toContain('OpenVINO 执行精度')
    expect(wrapper.text()).toContain('NPU 加速模式')
    expect(wrapper.text()).toContain('NPU 计算单元数')
    expect(wrapper.text()).toContain('NPU 编译参数')

    const precisionField = findFieldByText(wrapper, 'OpenVINO 执行精度')
    await precisionField.find('.ui-select__button').trigger('click')
    await nextTick()
    expect(precisionField.findAll('.ui-select__option')).toHaveLength(2)
    expect(precisionField.text()).not.toContain('FP32')

    const tilesField = findFieldByText(wrapper, 'NPU 计算单元数')
    await tilesField.find('.ui-select__button').trigger('click')
    await nextTick()
    const manualTilesOption = tilesField.findAll('.ui-select__option').find((item) => item.text().includes('手动指定'))
    expect(manualTilesOption, 'manual NPU 计算单元数 option exists').toBeTruthy()
    await manualTilesOption!.trigger('click')
    await nextTick()
    const tilesInput = tilesField.find('input')
    expect(tilesInput.attributes('max')).toBe('2')
    await tilesInput.setValue('3')
    await tilesInput.trigger('blur')
    expect((tilesInput.element as HTMLInputElement).value).toBe('2')

    await findFieldByText(wrapper, 'NPU 编译参数').find('input').setValue('optimization-level=1')
    await submitWizardFromConfig(wrapper)

    expect(createTaskDeployment).toHaveBeenCalledTimes(1)
    const createInput = vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0]
    expect(createInput?.deviceName).toBe('npu')
    expect(createInput?.runtimeConfiguration.backend_options).toEqual({
      kind: 'openvino-npu',
      performance_hint: 'latency',
      num_requests: 'auto',
      inference_precision: 'auto',
      turbo: 'auto',
      tiles: 2,
      compilation_mode_params: 'optimization-level=1',
    })
  })

  it.each([
    { choice: '跟随服务设置（推荐）', enabled: null },
    { choice: '启用', enabled: true },
    { choice: '禁用', enabled: false },
  ])('静态 TensorRT 引擎提交默认输入方案，GPU 结果回传加速选择 $choice', async ({ choice, enabled }) => {
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue(tensorrtSourceModelDetail({
      input_shape_mode: 'static',
      optimization_profile_count: 1,
      optimization_profiles: [
        {
          index: 0,
          inputs: [
            {
              input_name: 'images',
              min_shape: [1, 3, 640, 640],
              opt_shape: [1, 3, 640, 640],
              max_shape: [1, 3, 640, 640],
            },
          ],
        },
      ],
    }))

    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router], stubs: { Teleport: true } },
    })
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)

    expect(wrapper.text()).not.toContain('输入尺寸方案')
    expect(wrapper.text()).not.toContain('TensorRT 输入范围')
    const field = findFieldByText(wrapper, 'GPU 结果回传加速')
    const selector = field.get('button[aria-label="GPU 结果回传加速"]')
    expect(selector.text()).toContain('跟随服务设置（推荐）')
    if (enabled !== null) {
      await selector.trigger('click')
      expect(field.text()).toContain('普通内存')
      await field.findAll('[role="option"]').find(item => item.get('span').text() === choice)!.trigger('click')
    }
    await clickButtonByText(wrapper, '检查配置')
    expect(wrapper.get('.wizard-summary-strip--review > div:last-child').text()).toContain(choice)

    await submitWizardFromConfig(wrapper)
    expect(vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0]
      .runtimeConfiguration.backend_options).toMatchObject({
        kind: 'tensorrt',
        optimization_profile_index: 0,
        pinned_output_buffer_enabled: enabled,
      })
  })

  it('shows one dynamic TensorRT profile range as read-only information', async () => {
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue(tensorrtSourceModelDetail({
      input_shape_mode: 'dynamic',
      optimization_profile_count: 1,
      optimization_profiles: [
        {
          index: 0,
          inputs: [
            {
              input_name: 'images',
              min_shape: [1, 3, 320, 320],
              opt_shape: [1, 3, 640, 640],
              max_shape: [4, 3, 1280, 1280],
            },
          ],
        },
      ],
    }))

    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router] },
    })
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)

    const rangeField = findFieldByText(wrapper, 'TensorRT 输入范围')
    expect(rangeField.text()).toContain('images')
    expect(rangeField.text()).toContain('1 × 3 × 320 × 320')
    expect(rangeField.text()).toContain('4 × 3 × 1280 × 1280')
    expect(rangeField.find('input').exists()).toBe(false)
    expect(rangeField.find('.ui-select').exists()).toBe(false)
  })

  it('selects a declared TensorRT profile from a capability-driven Vue select', async () => {
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([detectionSourceModel])
    vi.mocked(getDeploymentSourceModelDetail).mockResolvedValue(tensorrtSourceModelDetail({
      input_shape_mode: 'dynamic',
      optimization_profile_count: 2,
      optimization_profiles: [
        {
          index: 0,
          inputs: [
            {
              input_name: 'images',
              min_shape: [1, 3, 320, 320],
              opt_shape: [1, 3, 640, 640],
              max_shape: [4, 3, 640, 640],
            },
          ],
        },
        {
          index: 1,
          inputs: [
            {
              input_name: 'images',
              min_shape: [1, 3, 640, 640],
              opt_shape: [2, 3, 960, 960],
              max_shape: [8, 3, 1280, 1280],
            },
          ],
        },
      ],
    }))

    const wrapper = mount(DeploymentOperationsPage, {
      global: { plugins: [pinia, i18n, router] },
    })
    await flushPromises()
    await openWizardWithFirstBuild(wrapper)

    const profileField = findFieldByText(wrapper, '输入尺寸方案')
    expect(profileField.find('input').exists()).toBe(false)
    expect(profileField.find('.ui-select__button').text()).toContain('方案 0')
    await profileField.find('.ui-select__button').trigger('click')
    await nextTick()
    const profileOne = profileField.findAll('.ui-select__option')
      .find((item) => item.text().includes('方案 1'))
    expect(profileOne, 'TensorRT profile 1 option exists').toBeTruthy()
    expect(profileOne!.text()).toContain('8 × 3 × 1280 × 1280')
    await profileOne!.trigger('click')
    await submitWizardFromConfig(wrapper)

    expect(vi.mocked(createTaskDeployment).mock.calls.at(-1)?.[0]
      .runtimeConfiguration.backend_options).toMatchObject({
        kind: 'tensorrt',
        optimization_profile_index: 1,
      })
  })
})

async function openSourcePickerFromWizard(wrapper: VueWrapper): Promise<void> {
  await wrapper.get('[data-deployment-action="create-wizard"]').trigger('click')
  await flushPromises()
  await wrapper.get('[data-deployment-action="browse-source-picker"]').trigger('click')
  await flushPromises()
}

async function openWizardWithFirstBuild(wrapper: VueWrapper): Promise<void> {
  await openSourcePickerFromWizard(wrapper)
  await clickButtonByText(wrapper, '用于部署')
  await flushPromises()
  await clickButtonByText(wrapper, '下一步')
  await flushPromises()
}

async function submitWizardFromConfig(wrapper: VueWrapper): Promise<void> {
  const continueButton = wrapper.findAll('button').find((item) => /检查配置|Check config|設定を確認|설정 확인|继续检查|Continue to review|確認へ進む|검토로 이동/i.test(item.text()))
  if (continueButton) {
    await continueButton.trigger('click')
    await nextTick()
  }
  await wrapper.get('form.deployment-create-panel').trigger('submit')
  await flushPromises()
}

function getRowMenuItem(wrapper: VueWrapper, deploymentId: string, actionId: string): { id: string; disabled?: boolean } | undefined {
  const menu = wrapper.get(`[data-deployment-id="${deploymentId}"]`).findComponent(ResourceMenu)
  const items = (menu.props('items') ?? []) as Array<{ id: string; disabled?: boolean }>
  return items.find((item) => item.id === actionId)
}

async function triggerRowMenuAction(wrapper: VueWrapper, deploymentId: string, actionId: string): Promise<void> {
  const menu = wrapper.get(`[data-deployment-id="${deploymentId}"]`).findComponent(ResourceMenu)
  menu.vm.$emit('action', actionId)
  await flushPromises()
}

async function clickDrawerTab(label: string): Promise<void> {
  const tab = [...document.body.querySelectorAll('.local-tabs__tab')].find((item) => item.textContent?.includes(label)) as HTMLElement | undefined
  expect(tab, `drawer tab ${label} exists`).toBeTruthy()
  tab!.click()
  await flushPromises()
}

async function clickDocumentButton(text: string): Promise<void> {
  const button = [...document.body.querySelectorAll('button')].find((item) => item.textContent?.includes(text)) as HTMLElement | undefined
  expect(button, `document button ${text} exists`).toBeTruthy()
  button!.click()
  await flushPromises()
}

async function clickButtonByText(wrapper: VueWrapper, text: string): Promise<void> {
  const button = wrapper.findAll('button').find((item) => item.text().includes(text))
  expect(button, `button ${text} exists`).toBeTruthy()
  await button!.trigger('click')
}

function findDeploymentActionButton(wrapper: VueWrapper, deploymentId: string, action: string) {
  const button = wrapper.find(`[data-deployment-id="${deploymentId}"] [data-deployment-action="${action}"]`)
  expect(button.exists(), `${deploymentId} ${action} button exists`).toBe(true)
  return button
}

function findFieldByText(wrapper: VueWrapper, text: string) {
  const field = wrapper.findAll('.field').find((item) => item.text().includes(text))
  expect(field, `field ${text} exists`).toBeTruthy()
  return field!
}
