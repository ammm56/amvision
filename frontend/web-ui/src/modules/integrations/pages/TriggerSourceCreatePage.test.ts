import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import { ApiError } from '@/shared/api/error'
import { getWorkflowAppVersion, listWorkflowApplications } from '@/workflows/workflow-editor/services/workflow-application.service'
import { getWorkflowAppRuntime, getWorkflowRuntimeRevision, listWorkflowAppRuntimes } from '@/workflows/workflow-editor/services/workflow-runtime.service'
import { createWorkflowTriggerSource, getWorkflowTriggerCapabilities, listWorkflowTriggerSources, resolveTriggerCreation, type WorkflowTriggerSource } from '../services/trigger-source.service'
import TriggerSourceCreatePage from './TriggerSourceCreatePage.vue'

vi.mock('@/workflows/workflow-editor/services/workflow-application.service', () => ({
  listWorkflowApplications: vi.fn(),
  getWorkflowAppVersion: vi.fn(),
}))
vi.mock('@/workflows/workflow-editor/services/workflow-runtime.service', () => ({
  listWorkflowAppRuntimes: vi.fn(),
  getWorkflowAppRuntime: vi.fn(),
  getWorkflowRuntimeRevision: vi.fn(),
}))
vi.mock('../services/trigger-source.service', () => ({
  createWorkflowTriggerSource: vi.fn(),
  getWorkflowTriggerCapabilities: vi.fn(),
  getWorkflowTriggerSource: vi.fn(),
  listWorkflowTriggerSources: vi.fn(),
  resolveTriggerCreation: vi.fn(),
}))

const pagination = { offset: 0, limit: 100, totalCount: 1, hasMore: false, nextOffset: null }
const runtime = {
  workflow_runtime_id: 'runtime-linked', application_id: 'app-linked', project_id: 'project-1', display_name: '发布版实例 B',
  active_revision_id: 'active-revision', desired_revision_id: 'desired-revision', observed_state: 'stopped', revision_generation: 2,
}

afterEach(() => {
  sessionStorage.clear()
  vi.resetAllMocks()
})

describe('创建触发入口向导', () => {
  it('图内 PLC 入口只引用当前发布版本的读取节点，按异步事件保存', async () => {
    i18n.global.locale.value = 'zh-CN'
    vi.mocked(getWorkflowTriggerCapabilities).mockResolvedValue({ trigger_kinds: ['plc-register'], zeromq_image_ref: false })
    vi.mocked(listWorkflowApplications).mockResolvedValue({ items: [{ application_id: 'app-linked', display_name: '应用 B' } as never], pagination })
    vi.mocked(listWorkflowAppRuntimes).mockResolvedValue({ items: [{ ...runtime, workflow_runtime_id: 'runtime-other' } as never, runtime as never], pagination })
    vi.mocked(getWorkflowAppRuntime).mockResolvedValue(runtime as never)
    vi.mocked(getWorkflowRuntimeRevision).mockResolvedValue({ state: 'staged', generation: 2, workflow_app_version_id: 'published-2' } as never)
    vi.mocked(getWorkflowAppVersion).mockResolvedValue({
      state: 'published', display_version: 'v2', template: { nodes: [{ node_id: 'read' }] },
      contract: { entry_routes_v2: [{ kind: 'trigger', entry_id: 'sensor', display_name: '测点', protocol: 'plc-register', inputs: [], outputs: [] }], inputs: [], outputs: [] },
    } as never)
    vi.mocked(listWorkflowTriggerSources).mockResolvedValue({ items: [], pagination })
    vi.mocked(createWorkflowTriggerSource).mockRejectedValue(new TypeError('connection interrupted'))
    const pinia = createPinia()
    useProjectStore(pinia).selectedProjectId = 'project-1'
    useSessionStore(pinia).currentUser = { principal_id: 'test-user', principal_type: 'user', project_ids: ['project-1'], scopes: ['workflows:write'] }
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div />' } }] })
    await router.push('/')
    const wrapper = mount(TriggerSourceCreatePage, {
      props: { runtimeId: 'runtime-linked', applicationId: 'app-linked',
        boundEntry: { id: 'sensor', protocol: 'plc-register', readers: ['read', 'unpublished'] } },
      global: { plugins: [pinia, router, i18n] },
    })
    const click = async (label: string) => {
      await wrapper.findAll('button').find(button => button.text().trim() === label)!.trigger('click')
      await flushPromises()
    }
    try {
      await flushPromises()
      await click('下一步')
      expect(wrapper.text()).toContain('read')
      expect(wrapper.text()).not.toContain('unpublished')
      await click('下一步')
      await click('下一步')
      await click('下一步')
      await click('保存配置')
      const payload = vi.mocked(createWorkflowTriggerSource).mock.calls[0]?.[0]
      expect(payload).toMatchObject({
        entryId: 'sensor', submitMode: 'async', resultMode: 'event-only', enabled: false,
        matchRule: { operator: 'eq', expected_value: 1 },
      })
      expect(payload.transportConfig).toEqual({ read_node_id: 'read', data_type: 'uint16', poll_interval_ms: 200 })
    } finally {
      wrapper.unmount()
    }
  })

  it.each([false, true, 'bound'] as const)('带入实例的目标发布版本，保留映射，保存后停用并回查同一请求，图入口 %s', async graphEntry => {
    vi.clearAllMocks()
    i18n.global.locale.value = 'zh-CN'
    vi.mocked(getWorkflowTriggerCapabilities).mockRejectedValueOnce(new TypeError('connection interrupted'))
      .mockResolvedValue({ trigger_kinds: ['zeromq-topic', 'directory-watch', 'directory-poll', 'webhook'], zeromq_image_ref: true })
    vi.mocked(listWorkflowApplications).mockResolvedValue({ items: [{ application_id: 'app-linked', display_name: '应用 B' } as never], pagination })
    vi.mocked(listWorkflowAppRuntimes).mockResolvedValue({ items: [{ ...runtime, workflow_runtime_id: 'runtime-other' } as never, runtime as never], pagination })
    vi.mocked(getWorkflowAppRuntime).mockResolvedValue(runtime as never)
    vi.mocked(getWorkflowRuntimeRevision).mockResolvedValue({ state: 'staged', generation: 2, workflow_app_version_id: 'published-2' } as never)
    vi.mocked(getWorkflowAppVersion).mockResolvedValue({
      state: 'published', display_version: 'v2',
      contract: {
        ...(graphEntry ? { entry_routes_v2: [
          { kind: 'trigger', entry_id: 'line-a', display_name: '图像输入', inputs: ['request_json', 'station_label', 'camera_frame'], outputs: ['report'] },
          ...(graphEntry === 'bound' ? [{ kind: 'trigger', entry_id: 'line-b', display_name: '另一条产线', inputs: [], outputs: [] }] : []),
          { kind: 'invoke', entry_id: 'call', inputs: ['manual_only'], outputs: [] },
        ] } : {}),
        inputs: [
          ...(graphEntry ? [{ binding_id: 'manual_only', display_name: '手动调用专用', payload_type_id: 'value.v1', required: true }] : []),
          { binding_id: 'request_json', display_name: '发布输入', payload_type_id: 'value.v1', required: true },
          { binding_id: 'station_label', display_name: '工位名称', payload_type_id: 'text.v1', required: false },
          { binding_id: 'camera_frame', display_name: '工位图像', payload_type_id: 'image-ref.v1', required: false },
        ],
        outputs: [{ binding_id: 'report', display_name: '发布输出', payload_type_id: 'value.v1' }],
      },
    } as never)
    vi.mocked(listWorkflowTriggerSources).mockResolvedValue({ items: [], pagination })
    vi.mocked(createWorkflowTriggerSource)
      .mockRejectedValueOnce(new ApiError(422, { message: 'mapping changed', details: { mapping_issues: [{ binding_id: 'request_json' }] } }))
      .mockRejectedValue(new TypeError('connection interrupted'))
    vi.mocked(resolveTriggerCreation).mockRejectedValueOnce(new ApiError(409, { message: 'in progress' }))
    const pinia = createPinia()
    useProjectStore(pinia).selectedProjectId = 'project-1'
    useSessionStore(pinia).currentUser = { principal_id: 'test-user', principal_type: 'user', project_ids: ['project-1'], scopes: ['workflows:write'] }
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div />' } }] })
    await router.push('/')
    const wrapper = mount(TriggerSourceCreatePage, {
      props: { runtimeId: 'runtime-linked', applicationId: 'app-linked',
        ...(graphEntry === 'bound' ? { boundEntry: { id: 'line-a', protocol: 'zeromq-topic' } } : {}) },
      global: { plugins: [pinia, router, i18n] },
    })
    const click = async (label: string) => {
      await wrapper.findAll('button').find(button => button.text().trim() === label)!.trigger('click')
      await flushPromises()
    }
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('无法读取服务的协议能力')
      expect(wrapper.text()).toContain('发布版实例 B')
      expect(wrapper.text()).not.toContain('没有可用的运行实例')
      expect(wrapper.findAll('button').find(button => button.text() === '下一步')?.attributes('disabled')).toBeDefined()
      await click('刷新')
      expect(getWorkflowRuntimeRevision).toHaveBeenCalledWith('runtime-linked', 'desired-revision')
      expect(getWorkflowAppVersion).toHaveBeenCalledWith('project-1', 'app-linked', 'published-2')
      expect(wrapper.findAll('input[type="radio"]:not(:disabled)').map(input => (input.element as HTMLInputElement).value)).toEqual(graphEntry === 'bound' ? ['zeromq-topic'] : ['zeromq-topic', 'directory-watch', 'directory-poll'])
      if (graphEntry !== 'bound') expect(wrapper.get('input[value="local-shared-memory"]').attributes('disabled')).toBeDefined()
      if (graphEntry) {
        expect(wrapper.get('[aria-label="目标入口"]').text()).toContain('图像输入')
        await wrapper.get('input[placeholder="输入触发入口名称"]').setValue('短屏测试')
      } else {
        const nameInput = wrapper.get<HTMLInputElement>('input[placeholder="输入触发入口名称"]')
        expect(nameInput.element.value).toBe('应用 B trigger')
        await nameInput.setValue('短屏测试')
        await click('刷新')
        expect(nameInput.element.value).toBe('短屏测试')
      }
      await click('下一步')
      expect(wrapper.get('[aria-label="默认图像输入"]').text()).toBe('工位图像')
      await click('下一步')
      expect(wrapper.text()).not.toContain('手动调用专用')
      await wrapper.get('[aria-label="发布输入 的来源字段"]').setValue('payload.station')
      await click('重新推断')
      expect(wrapper.text()).toContain('手动配置')
      expect((wrapper.get('[aria-label="发布输入 的来源字段"]').element as HTMLInputElement).value).toBe('payload.station')
      await click('上一步')
      await click('下一步')
      expect((wrapper.get('[aria-label="发布输入 的来源字段"]').element as HTMLInputElement).value).toBe('payload.station')
      await click('下一步')
      await wrapper.get('input[value="report"]').setValue(true)
      await wrapper.findAll('input[type="checkbox"]').find(input => input.element.parentElement?.textContent?.trim() === '返回诊断信息')!.setValue(true)
      await click('下一步')
      expect(wrapper.text()).toContain('保存后状态')
      await click('保存配置')
      expect(wrapper.get('[aria-label="发布输入 的来源字段"]').attributes('aria-invalid')).toBe('true')
      expect(wrapper.text()).toContain('此字段与当前版本不匹配')
      await wrapper.get('[aria-label="发布输入 的来源字段"]').setValue('payload.station.revised')
      await click('下一步')
      await click('下一步')
      await click('保存配置')
      expect(wrapper.text()).toContain('创建结果待确认')
      const [attempt] = vi.mocked(createWorkflowTriggerSource).mock.calls[1]
      expect(attempt).toMatchObject({
        entryId: graphEntry ? 'line-a' : null, displayName: '短屏测试', enabled: false, expectedRuntimeRevisionId: 'desired-revision', workflowRuntimeId: 'runtime-linked',
        transportConfig: { default_input_binding: 'camera_frame' },
        inputBindingMapping: { request_json: { source: 'payload.station.revised' }, camera_frame: { source: 'payload.camera_frame' } },
        resultMapping: { result_bindings: ['report'] },
        defaultExecutionMetadata: { return_timing_metadata_enabled: true, return_node_timings_enabled: true },
      })
      await click('查询创建结果')
      expect(wrapper.text()).toContain('原请求仍待确认')
      expect(wrapper.findAll('button').some(button => button.text() === '保存配置')).toBe(false)
      const found: WorkflowTriggerSource = {
        format_id: 'amvision.workflow-trigger-source.v1',
        trigger_source_id: attempt.triggerSourceId, project_id: attempt.projectId, workflow_runtime_id: attempt.workflowRuntimeId,
        entry_id: attempt.entryId, trigger_kind: attempt.triggerKind, display_name: attempt.displayName, enabled: false,
        submit_mode: 'sync', result_mode: 'sync-reply', ack_policy: 'ack-after-run-finished',
        desired_state: 'stopped', observed_state: 'stopped',
        transport_config: {}, match_rule: {}, input_binding_mapping: {}, result_mapping: { result_bindings: ['report'] },
        default_execution_metadata: {}, health_summary: {}, created_at: '', updated_at: '',
        metadata: { ...attempt.metadata, validated_workflow_runtime_revision_id: 'desired-revision' },
      }
      vi.mocked(resolveTriggerCreation).mockResolvedValue({ state: 'created', checked_at: '2026-11-28T08:00:00Z', source: found })
      await click('查询创建结果')
      expect(wrapper.text()).toContain('已确认创建成功')
      expect(wrapper.text()).toContain('已停用')
      expect(createWorkflowTriggerSource).toHaveBeenCalledTimes(2)
    } finally {
      wrapper.unmount()
    }
  })
})
