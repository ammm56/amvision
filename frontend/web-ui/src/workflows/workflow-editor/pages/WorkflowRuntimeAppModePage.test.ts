import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { shallowRef, ref, reactive } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useSessionStore } from '@/app/stores/session.store'
import { ApiError } from '@/shared/api/error'
import { i18n } from '@/platform/i18n'
import type { RuntimePreviewSnapshot } from '../preview/useRuntimePreview'
import WorkflowRuntimeAppModePage from './WorkflowRuntimeAppModePage.vue'

const mocks = vi.hoisted(() => ({ admission: vi.fn(), preview: vi.fn(), send: vi.fn(), invoke: vi.fn(), load: vi.fn(), route: { params: { workflowRuntimeId: 'runtime' } }, build: vi.fn() }))
vi.mock('vue-router', () => ({
  useRoute: () => mocks.route,
  useRouter: () => ({ push: vi.fn() }),
}))
vi.mock('../preview/useRuntimePreview', () => ({ useRuntimePreview: mocks.preview }))
vi.mock('../services/workflow-runtime.service', () => ({ getWorkflowRuntimeStatus: mocks.admission, invokeWorkflowAppRuntime: mocks.invoke, sendWorkflowWidgetEvent: mocks.send }))
vi.mock('../app-mode/useWorkflowAppModeInputs', async (importOriginal) => {
  const original = await importOriginal<typeof import('../app-mode/useWorkflowAppModeInputs')>()
  return { useWorkflowAppModeInputs: () => {
    const form = original.useWorkflowAppModeInputs()
    return { ...form, build: (...args: Parameters<typeof form.build>) => mocks.build(...args) ?? form.build(...args) }
  } }
})

// 使用真实输入组件验证零输入仍可执行，以及权限和 Runtime 状态的调用边界。
function setupPage(canInvoke: boolean, withInput = false) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.$patch({ currentUser: {
    principal_id: 'operator', principal_type: 'user', project_ids: ['p'],
    scopes: ['workflows:read', ...(canInvoke ? ['workflows:invoke'] : [])],
    allowed_pages: ['workflow-app-mode'],
  } })
  const snapshot = shallowRef({
    project_id: 'p', workflow_runtime_id: 'runtime', workflow_runtime_revision_id: 'revision', runtime_generation: 1, worker_instance_id: 'worker',
    workflow_app_version_id: 'version', observed_state: 'running', active: true,
    app_mode: { format_id: 'amvision.workflow-app-mode.v2', title: '现场显示', displays: [] },
    application: { bindings: [] },
    contract: { inputs: withInput ? [{
      binding_id: 'text', template_port_id: 'text', payload_type_id: 'text.v1',
      required: false, config: {}, transports: [], allowed_media_types: [],
    }] : [] },
    template: { nodes: [], template_inputs: [] },
  } as unknown as RuntimePreviewSnapshot)
  const status = ref('waiting')
  mocks.preview.mockReturnValue({
    snapshot, status, groupId: ref(''), error: ref(''), loading: ref(false), lastRun: ref(null), load: mocks.load,
    displays: {
      previewNodeDisplays: ref({}), activeImageViewer: ref(null),
      activePreviewTable: ref(null), activePreviewJson: ref(null),
    },
  })
  const wrapper = mount(WorkflowRuntimeAppModePage, {
    global: { plugins: [pinia, i18n], stubs: { WorkflowPreviewViewers: true } },
  })
  return { wrapper, session, snapshot, status }
}

describe('Runtime 应用模式输入和权限布局', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.admission.mockReset().mockResolvedValue({
      workflow_runtime_revision_id: 'revision', runtime_generation: 1, entries: [
        { entry_id: 'invoke', kind: 'invoke', ready: true, can_accept: true },
        { entry_id: 'start', kind: 'sdk', ready: true, can_accept: true },
      ],
    })
    mocks.build.mockReset()
    mocks.invoke.mockReset().mockResolvedValue({ state: 'succeeded', error: null })
    mocks.route = reactive({ params: { workflowRuntimeId: 'runtime' } })
  })

  it('入口暂停、旧代次和状态请求失败都禁止提交，降级入口以自身准入为准', async () => {
    vi.useFakeTimers()
    const entry = { entry_id: 'invoke', kind: 'invoke', ready: true, can_accept: true }
    const current = { workflow_runtime_revision_id: 'revision', runtime_generation: 1, ready: false, entries: [entry] }
    mocks.admission.mockResolvedValueOnce({ ...current, entries: [{ ...entry, busy: true, can_accept: false, reason: 'device_busy' }] })
      .mockResolvedValueOnce({ ...current, runtime_generation: 0 }).mockRejectedValueOnce(Error()).mockResolvedValueOnce(current)
    const { wrapper } = setupPage(true)
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('设备忙')
      for (let i = 0; i < 3; i++) {
        await wrapper.get('form').trigger('submit')
        expect(mocks.invoke).not.toHaveBeenCalled()
        await vi.advanceTimersByTimeAsync(1500)
      }
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      expect(mocks.invoke).toHaveBeenCalledTimes(1)
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('只读页面仍能识别采集中断，入口恢复后等待新帧，忙碌不清空读数', async () => {
    vi.useFakeTimers()
    const entry = { entry_id: 'timer', kind: 'interval', ready: true, can_accept: false, busy: true }
    const current = { workflow_runtime_revision_id: 'revision', runtime_generation: 1, entries: [entry] }
    mocks.admission.mockResolvedValue(current)
    const { wrapper, snapshot } = setupPage(false)
    const stream = mocks.preview.mock.results[0].value
    try {
      snapshot.value = {
        ...snapshot.value,
        template: { nodes: [{ node_id: 'v', node_type_id: 'third.trend', parameters: {}, ui_state: {} }], edges: [] },
        contract: { inputs: [], entry_routes_v2: [{ entry_id: 'timer', kind: 'interval', node_ids: ['v'] }] },
        app_mode: { displays: [{ node_id: 'v', output_port: 'body', title: '采样', size: 'small' }] },
        node_definitions: [{
          node_type_id: 'third.trend', display_name: '采样', capability_tags: ['ui.preview'],
          metadata: { display_v1: { output: 'body', renderer: 'value-preview', widget: 'trend' } },
          output_ports: [{ name: 'body' }],
        }],
      } as unknown as RuntimePreviewSnapshot
      function frame(id: string, value: number) {
        stream.displays.previewNodeDisplays.value = { '["v","body"]': { payload: { value }, workflowRunId: id } }
        stream.lastRun.value = { entry_key: 'interval:timer', workflow_run_id: id, state: 'succeeded', finished_at: '2026-01-01T00:00:00Z' }
      }
      await flushPromises()
      // 断线后才进入采集组，当前连接还没有收到过执行帧。
      expect(wrapper.get('.field-widget').text()).not.toContain('数据中断')
      mocks.admission.mockResolvedValueOnce({ ...current, entries: [{ ...entry, ready: false, busy: false }] })
      await vi.advanceTimersByTimeAsync(1500)
      expect(wrapper.get('.field-widget').text()).toContain('数据中断')
      await vi.advanceTimersByTimeAsync(1500)
      frame('r1', 123)
      await flushPromises()
      expect(wrapper.get('.field-widget').text()).toContain('123')
      mocks.admission.mockResolvedValueOnce({ ...current, entries: [{ ...entry, ready: false, busy: false }] })
      await vi.advanceTimersByTimeAsync(1500)
      expect(wrapper.get('.field-widget').text()).toContain('数据中断')
      await vi.advanceTimersByTimeAsync(1500)
      expect(wrapper.get('.field-widget').text()).toContain('数据中断')
      frame('r2', 234)
      await flushPromises()
      expect(wrapper.get('.field-widget').text()).toContain('234')
      expect(wrapper.find('polyline').exists()).toBe(false)
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('发布图绑定第三方操作入口，保留零值，断线、撤权和等待回执期间禁止提交', async () => {
    const { wrapper, session, status, snapshot } = setupPage(true)
    snapshot.value = {
      ...snapshot.value,
      template: { nodes: [
        { node_id: 'start', node_type_id: 'core.event.sdk', parameters: {}, ui_state: {} },
        { node_id: 'adjust', node_type_id: 'third.adjust', parameters: {}, ui_state: {} },
      ], edges: [{ source_node_id: 'start', source_port: 'value', target_node_id: 'adjust', target_port: 'reading' }] },
      contract: { inputs: [], entry_routes_v2: [{ entry_id: 'start', kind: 'sdk', node_ids: ['start', 'adjust'] }] },
      app_mode: { displays: [{ node_id: 'adjust', output_port: 'body', title: '校正', size: 'small' }] },
      node_definitions: [{
        node_type_id: 'third.adjust', display_name: '校正', capability_tags: ['ui.preview'],
        metadata: { display_v1: { output: 'body', renderer: 'value-preview', widget: 'number', event_input: 'reading' } },
        output_ports: [{ name: 'body' }, { name: 'value' }],
      }],
    } as unknown as RuntimePreviewSnapshot
    await flushPromises()
    const stream = mocks.preview.mock.results[0].value
    stream.lastRun.value = { entry_key: 'sdk:start', workflow_run_id: 'old', state: 'succeeded', finished_at: '2026-01-01T00:00:00Z' }
    mocks.admission.mockResolvedValueOnce({ workflow_runtime_revision_id: 'revision', runtime_generation: 1,
      entries: [{ entry_id: 'start', kind: 'sdk', ready: false, can_accept: false, reason: 'required_group_unavailable' }] })
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    const field = wrapper.getComponent({ name: 'WorkflowAppModeWidget' })
    expect(field.props('currentRun')).toBe('failed')
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(field.props('currentRun')).toBe('failed')
    stream.lastRun.value = { ...stream.lastRun.value, workflow_run_id: 'fresh' }
    await flushPromises()
    expect(field.props('currentRun')).toBe('fresh')
    let finish!: (value: unknown) => void
    mocks.send.mockReturnValue(new Promise(resolve => { finish = resolve }))
    await wrapper.get('input[type="number"]').setValue('0')
    await wrapper.get('.field-widget form').trigger('submit')
    await wrapper.get('.field-widget form').trigger('submit')
    expect(mocks.send).toHaveBeenCalledExactlyOnceWith('runtime', snapshot.value, 'start', 0)
    status.value = 'disconnected'
    await flushPromises()
    finish({ state: 'succeeded' })
    await flushPromises()
    expect(wrapper.get('.field-widget input').attributes('disabled')).toBeDefined()
    expect(wrapper.find('.field-widget [role="status"]').exists()).toBe(false)
    status.value = 'live'
    session.$patch({ currentUser: { ...session.currentUser!, scopes: ['workflows:read'] } })
    await flushPromises()
    expect(wrapper.get('.field-widget input').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('失败回执不依赖预览，工作进程恢复后仍显示明确错误', async () => {
    let finish!: (value: unknown) => void
    mocks.invoke.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const { wrapper, snapshot } = setupPage(true)
    await flushPromises()
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    mocks.admission.mockResolvedValue({ workflow_runtime_revision_id: 'revision', runtime_generation: 2,
      entries: [{ entry_id: 'invoke', kind: 'invoke', ready: true, can_accept: true }] })
    snapshot.value = { ...snapshot.value, runtime_generation: 2, worker_instance_id: 'new-worker' }
    finish({ state: 'failed', error: { message: '等待工作进程回复超时' } })
    await flushPromises()
    expect(wrapper.find('[role="alert"]').text()).toBe('等待工作进程回复超时')
    expect(wrapper.find('button[type="submit"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('仅阻止缺少契约必填项的调用，切组后不保留错误或接收原组迟到的错误', async () => {
    const { wrapper, snapshot } = setupPage(true, true)
    const group = mocks.preview.mock.results[0].value.groupId
    const contract = snapshot.value.contract
    snapshot.value = { ...snapshot.value, contract: { ...contract, inputs: [{ ...contract.inputs[0]!, required: true }] } }
    await flushPromises()
    expect(wrapper.text()).toContain('缺少输入')
    expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await wrapper.get('form').trigger('submit')
    expect(mocks.invoke).not.toHaveBeenCalled()
    await wrapper.get('textarea').setValue('0')
    mocks.invoke.mockRejectedValueOnce(new Error('原组错误'))
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('原组错误')
    group.value = 'other'
    await flushPromises()
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    let reject!: (error: Error) => void
    mocks.invoke.mockReturnValueOnce(new Promise((_, fail) => { reject = fail }))
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    group.value = 'next'
    await flushPromises()
    expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
    reject(new Error('已离开组的错误'))
    await flushPromises()
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it.each(['route', 'version', 'worker', 'permission', 'group', 'unmount'])('输入晚完成时不向已改变的上下文发起调用：%s', async (change) => {
    let finish!: (value: unknown) => void
    mocks.build.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const { wrapper, snapshot, session } = setupPage(true)
    await flushPromises()
    await wrapper.find('form').trigger('submit')
    if (change === 'route') mocks.route.params.workflowRuntimeId = 'other'
    if (change === 'group') mocks.preview.mock.results[0].value.groupId.value = 'other'
    if (change === 'version') snapshot.value = { ...snapshot.value, workflow_app_version_id: 'next-version' }
    if (change === 'worker') snapshot.value = { ...snapshot.value, runtime_generation: 2, worker_instance_id: 'next-worker' }
    if (change === 'permission') session.$patch({ currentUser: { ...session.currentUser!, scopes: ['workflows:read'] } })
    if (change === 'unmount') wrapper.unmount()
    finish({ inputBindings: {}, fileUploads: [] })
    await flushPromises()
    expect(mocks.invoke).not.toHaveBeenCalled()
    if (change !== 'unmount') wrapper.unmount()
  })

  it.each(['failed', 'reject'])('旧调用晚返回不覆盖新 Runtime 的输入或错误：%s', async (result) => {
    let finish!: (value: unknown) => void
    let reject!: (cause: Error) => void
    mocks.invoke.mockReturnValueOnce(new Promise((resolve, fail) => { finish = resolve; reject = fail }))
    const { wrapper, snapshot } = setupPage(true, true)
    await wrapper.find('textarea').setValue('old input')
    await flushPromises()
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    mocks.route.params.workflowRuntimeId = 'other'
    snapshot.value = { ...snapshot.value, workflow_runtime_id: 'other' }
    await flushPromises()
    expect((wrapper.find('textarea').element as HTMLTextAreaElement).value).toBe('')
    await wrapper.find('textarea').setValue('new input')
    if (result === 'failed') finish({ state: 'failed', error: { message: 'old failure' } })
    else reject(new Error('old failure'))
    await flushPromises()
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect((wrapper.find('textarea').element as HTMLTextAreaElement).value).toBe('new input')
    expect(mocks.invoke).toHaveBeenCalledTimes(1)
    expect(mocks.invoke.mock.calls[0]![0]).toBe('runtime')
    wrapper.unmount()
  })

  it('卸载后忽略晚返回的授权错误，不刷新已离开页面的权限', async () => {
    let reject!: (cause: Error) => void
    mocks.invoke.mockReturnValueOnce(new Promise((_resolve, fail) => { reject = fail }))
    const { wrapper, session } = setupPage(true)
    const refresh = vi.spyOn(session, 'refreshPermissions').mockResolvedValue()
    await flushPromises()
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    wrapper.unmount()
    reject(new ApiError(403, { message: 'late failure' }))
    await flushPromises()
    expect(refresh).not.toHaveBeenCalled()
  })

  it.each([false, true])('有执行权限时保留输入区，存在输入：%s', async (withInput) => {
    const { wrapper } = setupPage(true, withInput)
    expect(wrapper.findAll('form.app-mode-inputs')).toHaveLength(1)
    expect(wrapper.find('.runtime-app-mode__actions form.app-mode-inputs').exists()).toBe(!withInput)
    expect(wrapper.find('.runtime-app-mode__body').classes())
      .not.toContain('runtime-app-mode__body--read-only')
    expect(wrapper.find('.runtime-app-mode__body').classes().includes('runtime-app-mode__body--without-inputs'))
      .toBe(!withInput)
    if (!withInput) {
      await flushPromises()
    await wrapper.find('form').trigger('submit')
      await flushPromises()
      expect(mocks.invoke).toHaveBeenCalledWith('runtime', expect.objectContaining({
        executionMetadata: { workflow_run_record_mode: 'none' },
      }))
    }
    wrapper.unmount()
  })

  it.each([false, true])('只读账号使用单个结果区且不执行，存在输入：%s', (withInput) => {
    const { wrapper } = setupPage(false, withInput)
    expect(wrapper.find('form.app-mode-inputs').exists()).toBe(false)
    expect(wrapper.find('.runtime-app-mode__body').classes()).toContain('runtime-app-mode__body--read-only')
    expect(wrapper.find('.runtime-app-mode__body').element.children).toHaveLength(1)
    expect(mocks.invoke).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('撤销执行权限后移除运行面板，不重放流程', async () => {
    const { wrapper, session } = setupPage(true)
    session.$patch({ currentUser: { ...session.currentUser!, scopes: ['workflows:read'] } })
    await flushPromises()
    expect(wrapper.find('form').exists()).toBe(false)
    expect(wrapper.find('.runtime-app-mode__body').classes()).toContain('runtime-app-mode__body--read-only')
    expect(mocks.invoke).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('停止或停用的 Runtime 拒绝执行', async () => {
    const { wrapper, snapshot } = setupPage(true)
    for (const state of [{ observed_state: 'stopped', active: true }, { observed_state: 'running', active: false }]) {
      snapshot.value = { ...snapshot.value, ...state } as RuntimePreviewSnapshot
      await flushPromises()
      expect(wrapper.find('button[type="submit"]').attributes('disabled')).toBeDefined()
      await flushPromises()
    await wrapper.find('form').trigger('submit')
      await flushPromises()
      expect(mocks.invoke).not.toHaveBeenCalled()
    }
    wrapper.unmount()
  })

  it('显示观察断线、停止和认证失败状态，不把旧画面冒充实时结果', async () => {
    const { wrapper, status } = setupPage(true)
    for (const state of ['disconnected', 'stopped', 'authUnavailable', 'capacityExceeded', 'connecting', 'waiting', 'live']) {
      status.value = state
      await flushPromises()
      expect(wrapper.find('[role="status"]').text()).toBe(i18n.global.t(`workflowEditor.runtimePreview.${state}`))
    }
    expect(mocks.invoke).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
