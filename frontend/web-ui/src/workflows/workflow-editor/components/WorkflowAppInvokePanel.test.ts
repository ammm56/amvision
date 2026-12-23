import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import * as runtimeService from '../services/workflow-runtime.service'
import type { WorkflowAppRuntime, WorkflowRun } from '../types'
import WorkflowAppInvokePanel from './WorkflowAppInvokePanel.vue'
import WorkflowRuntimeBodyViewer from './WorkflowRuntimeBodyViewer.vue'

function makeRuntime(recordMode: 'none' | 'minimal' | 'full'): WorkflowAppRuntime {
  return {
    format_id: 'workflow-app-runtime-v1',
    workflow_runtime_id: `runtime-${recordMode}`,
    project_id: 'project-1',
    application_id: 'app-1',
    display_name: '工位 A',
    application_snapshot_object_key: 'app.json',
    template_snapshot_object_key: 'tpl.json',
    revision_generation: 1,
    desired_state: 'running',
    observed_state: 'running',
    request_timeout_seconds: 30,
    heartbeat_interval_seconds: 5,
    heartbeat_timeout_seconds: 20,
    created_at: '2026-11-27T00:00:00Z',
    updated_at: '2026-11-27T00:00:00Z',
    health_summary: {},
    metadata: {
      default_execution_metadata: {
        workflow_run_record_mode: recordMode,
      },
    },
  }
}

describe('WorkflowAppInvokePanel', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    document.body.innerHTML = ''
    document.body.style.overflow = ''
  })

  function mountInputs(required = false) {
    const inputs = [
      { binding_id: 'image', payload_type_id: 'image-ref.v1', required },
      { binding_id: 'alternative', payload_type_id: 'image-base64.v1', required: false },
      { binding_id: 'parameters', payload_type_id: 'value.v1', required: false },
      { binding_id: 'notes', payload_type_id: 'text.v1', required: false },
      { binding_id: 'attachment', payload_type_id: 'file-ref.v1', required: false },
    ]
    const invoke = vi.spyOn(runtimeService, 'invokeWorkflowAppRuntime').mockRejectedValue(new Error('test response'))
    const asyncInvoke = vi.spyOn(runtimeService, 'createWorkflowRun').mockRejectedValue(new Error('test response'))
    const wrapper = mount(WorkflowAppInvokePanel, {
      global: { plugins: [i18n, createPinia()] },
      props: {
        projectId: 'project-1', applicationId: 'app-1', application: null, graph: null,
        runtimes: [makeRuntime('minimal'), makeRuntime('full')], selectedRuntimeId: 'runtime-minimal',
        selectedRuntimeVersionLabel: 'v1', canWrite: true, requestExamples: null,
        contract: { format_id: 'amvision.workflow-app-contract.v1', inputs, outputs: [] },
      },
    })
    async function submit() {
      await wrapper.get('[data-invoke-submit-btn]').trigger('click')
      await flushPromises()
    }
    return { wrapper, invoke, asyncInvoke, submit }
  }

  it('多入口调用面板仅展示调用分支的输入，纯定时应用禁止手动提交', async () => {
    const { wrapper } = mountInputs()
    try {
      const contract = { ...wrapper.props('contract'), entry_routes_v2: [
        { kind: 'invoke', entry_id: 'call', inputs: ['notes'] }, { kind: 'trigger', entry_id: 'source', inputs: ['parameters'] },
      ] }
      await wrapper.setProps({ contract })
      expect(wrapper.find('[aria-label="notes"]').exists()).toBe(true)
      expect(wrapper.find('[aria-label="parameters"]').exists()).toBe(false)
      await wrapper.setProps({ contract: { ...contract, entry_routes_v2: [{ kind: 'interval', entry_id: 'timer', inputs: [] }] } })
      expect(wrapper.find('[data-invoke-submit-btn]').exists()).toBe(false)
    } finally { wrapper.unmount() }
  })

  it('未填写的选填项不发送，保留显式 false、0 和文本，清空后恢复省略', async () => {
    const { wrapper, invoke, submit } = mountInputs()
    try {
      await submit()
      expect(invoke.mock.calls[0][1]).toMatchObject({ fileUploads: [] })
      expect(invoke.mock.calls[0][1]?.inputBindings).toEqual({})
      await wrapper.get('[aria-label="parameters"]').setValue('false')
      await wrapper.get('[aria-label="notes"]').setValue('abc')
      await submit()
      expect(invoke.mock.calls[1][1]?.inputBindings).toEqual({
        parameters: { value: false }, notes: { text: 'abc', charset: 'utf-8', media_type: 'text/plain' },
      })
      await wrapper.get('[aria-label="parameters"]').setValue('0')
      await wrapper.get('[aria-label="notes"]').setValue('')
      await submit()
      expect(invoke.mock.calls[2][1]?.inputBindings).toEqual({ parameters: { value: 0 } })
      await wrapper.get('[data-invoke-reset-btn]').trigger('click')
      await submit()
      expect(invoke.mock.calls[3][1]?.inputBindings).toEqual({})
    } finally { wrapper.unmount() }
  })

  it('按当前版本校验必填图片，磁盘和项目路径互不串用，同步和异步只发送已填内容', async () => {
    const { wrapper, invoke, asyncInvoke, submit } = mountInputs(true)
    try {
      await submit()
      expect(wrapper.text()).toContain('请填写必填项')
      const sources = wrapper.findAll('.invoke-sources button')
      await sources[1].trigger('click')
      await wrapper.get('.invoke-path').setValue('inputs/item.jpg')
      await submit()
      expect(wrapper.text()).toContain('磁盘绝对路径')
      expect(invoke).not.toHaveBeenCalled()
      await wrapper.get('.invoke-path').setValue('D:\\相机\\item.JPG')
      await submit()
      expect(invoke.mock.calls[0][1]?.inputBindings).toEqual({
        image: { transport_kind: 'local-path', local_path: 'D:\\相机\\item.JPG', media_type: 'image/jpeg' },
      })
      await sources[2].trigger('click')
      await wrapper.get('[data-invoke-mode-async]').trigger('click')
      for (const path of ['D:\\bad.png', '../bad.png', 'projects/other/bad.png']) {
        await wrapper.get('.invoke-path').setValue(path)
        await submit()
      }
      expect(asyncInvoke).not.toHaveBeenCalled()
      await wrapper.get('.invoke-path').setValue('inputs/a.png')
      await submit()
      expect(asyncInvoke.mock.calls[0][1]?.inputBindings).toEqual({
        image: { transport_kind: 'storage', object_key: 'projects/project-1/inputs/a.png', media_type: 'image/png' },
      })
      await wrapper.setProps({ selectedRuntimeId: 'runtime-full' })
      await submit()
      expect(asyncInvoke).toHaveBeenCalledTimes(1)
    } finally { wrapper.unmount() }
  })

  it('上传图片不夹带备用输入，清除后不保留文件或示例', async () => {
    const { wrapper, invoke, submit } = mountInputs()
    const file = new File(['image'], 'frame.png', { type: 'image/png' })
    const create = vi.fn(() => 'blob:frame')
    const revoke = vi.fn()
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = create
      static revokeObjectURL = revoke
    })
    try {
      const picker = wrapper.get('#invoke-file-image')
      Object.defineProperty(picker.element, 'files', { value: [file] })
      await picker.trigger('change')
      await submit()
      expect(create).toHaveBeenCalledWith(file)
      expect(invoke.mock.calls[0][1]?.fileUploads).toEqual([{ bindingId: 'image', file }])
      expect(invoke.mock.calls[0][1]?.inputBindings).toEqual({})
      const zone = wrapper.findAll('.file-picker')[0]
      await zone.trigger('dragover')
      expect(zone.classes()).toContain('file-picker--dragging')
      const next = new File(['replacement'], 'next.jpg', { type: 'image/jpeg' })
      await zone.get('.file-picker__dropzone').trigger('drop', { dataTransfer: { files: [next] } })
      expect(zone.classes()).not.toContain('file-picker--dragging')
      expect(zone.text()).toContain('next.jpg')
      await submit()
      expect(invoke.mock.calls[1][1]?.fileUploads).toEqual([{ bindingId: 'image', file: next }])
      await zone.trigger('drop', { dataTransfer: { files: [new File(['x'], 'test.txt', { type: 'text/plain' })] } })
      expect(zone.get('[role="alert"]').text()).toContain('test.txt')
      expect(zone.text()).toContain('next.jpg')
      await zone.get('.file-picker__actions button:last-child').trigger('click')
      await submit()
      expect(revoke).toHaveBeenCalledWith('blob:frame')
      expect(invoke.mock.calls[2][1]?.fileUploads).toEqual([])
      expect(invoke.mock.calls[2][1]?.inputBindings).toEqual({})
    } finally { wrapper.unmount(); vi.unstubAllGlobals() }
  })

  it('表单和 JSON 往返不引入示例，缺失必填项时 JSON 也不提交', async () => {
    const { wrapper, invoke, submit } = mountInputs(true)
    try {
      const tabs = wrapper.findAll('.invoke-input-card [role="tab"]')
      await tabs[1].trigger('click')
      const editor = wrapper.get<HTMLTextAreaElement>('.invoke-code-area--tall')
      expect(editor.element.value).toBe('{}')
      await submit()
      expect(invoke).not.toHaveBeenCalled()
      const image = { transport_kind: 'storage', object_key: 'workflows/projects/project-1/a.tif', media_type: 'image/tiff' }
      await editor.setValue(JSON.stringify({ input_bindings: { image } }))
      await tabs[0].trigger('click')
      expect(wrapper.get<HTMLInputElement>('.invoke-path').element.value).toBe(image.object_key)
      await submit()
      expect(invoke.mock.calls[0][1]?.inputBindings).toEqual({ image })
    } finally { wrapper.unmount() }
  })

  it('直接三维输出进入现有查看器，切换实例不显示前一实例的结果', async () => {
    const outputs = {
      body: { type: 'point-cloud-preview', measurements: { items: [{ item_id: 'thickness', valid: false, value: null }] } },
    }
    vi.spyOn(runtimeService, 'invokeWorkflowAppRuntime').mockResolvedValueOnce({
      format_id: 'workflow-run-v1', workflow_run_id: 'run-cloud',
      workflow_runtime_id: 'runtime-minimal', project_id: 'project-1', application_id: 'app-1',
      state: 'succeeded', created_at: '2026-11-27T01:00:00Z', requested_timeout_seconds: 30,
      input_payload: {}, outputs, template_outputs: {}, node_records: [], error: null, metadata: {},
    } as WorkflowRun)
    const wrapper = mount(WorkflowAppInvokePanel, {
      global: { plugins: [i18n, createPinia()], stubs: { WorkflowRuntimeBodyViewer: true } },
      props: {
        projectId: 'project-1', applicationId: 'app-1', application: null, graph: null,
        runtimes: [makeRuntime('minimal'), makeRuntime('full')], selectedRuntimeId: 'runtime-minimal',
        selectedRuntimeVersionLabel: 'v1', canWrite: true, requestExamples: null,
        contract: { format_id: 'amvision.workflow-app-contract.v1', inputs: [], outputs: [] },
      },
    })
    try {
      await wrapper.get('[data-invoke-submit-btn]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('执行成功')
      expect(wrapper.text()).not.toContain('业务结果')
      expect(wrapper.getComponent(WorkflowRuntimeBodyViewer).props('body')).toEqual(outputs)
      expect(wrapper.getComponent(WorkflowRuntimeBodyViewer).props('statusCode')).toBeNull()
      await wrapper.setProps({ selectedRuntimeId: 'runtime-full' })
      expect(wrapper.findComponent(WorkflowRuntimeBodyViewer).exists()).toBe(false)
      await wrapper.setProps({ selectedRuntimeId: 'runtime-minimal' })
      expect(wrapper.getComponent(WorkflowRuntimeBodyViewer).props('body')).toEqual(outputs)
    } finally {
      wrapper.unmount()
    }
  })

  it('不保存记录策略时禁用异步模式并显示提示横幅', async () => {
    const wrapper = mount(WorkflowAppInvokePanel, {
      global: { plugins: [i18n, createPinia()] },
      props: {
        projectId: 'project-1',
        applicationId: 'app-1',
        application: null,
        graph: null,
        runtimes: [makeRuntime('none')],
        selectedRuntimeId: 'runtime-none',
        selectedRuntimeVersionLabel: 'v1',
        contract: { format_id: 'amvision.workflow-app-contract.v1', inputs: [], outputs: [] },
        canWrite: true,
        requestExamples: null,
      },
    })

    await flushPromises()
    const asyncBtn = wrapper.get('[data-invoke-mode-async]')
    expect((asyncBtn.element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.find('[data-invoke-async-none-banner]').text()).toContain('异步调用需要保存执行记录')
    wrapper.unmount()
  })

  it('不保存策略下同步调用断线显示结果待确认，确认准备新调用只解锁输入而不自动重发', async () => {
    const invokeSpy = vi
      .spyOn(runtimeService, 'invokeWorkflowAppRuntime')
      .mockRejectedValueOnce(new Error('Network failed to fetch'))

    const wrapper = mount(WorkflowAppInvokePanel, {
      attachTo: document.body,
      global: { plugins: [i18n, createPinia()] },
      props: {
        projectId: 'project-1',
        applicationId: 'app-1',
        application: null,
        graph: null,
        runtimes: [makeRuntime('none')],
        selectedRuntimeId: 'runtime-none',
        selectedRuntimeVersionLabel: 'v1',
        contract: { format_id: 'amvision.workflow-app-contract.v1', inputs: [], outputs: [] },
        canWrite: true,
        requestExamples: null,
      },
    })

    await flushPromises()
    await wrapper.get('[data-invoke-submit-btn]').trigger('click')
    await flushPromises()

    expect(invokeSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-invoke-unknown-result]').text()).toContain('结果待确认')
    expect((wrapper.get('[data-invoke-submit-btn]').element as HTMLButtonElement).disabled).toBe(true)

    await wrapper.get('[data-invoke-prepare-new-btn]').trigger('click')
    await flushPromises()

    const dialog = document.querySelector('[role="dialog"]') as HTMLElement
    expect(dialog.textContent).toContain('准备新的调用？')
    expect(dialog.textContent).toContain('上次调用可能已执行，再次调用可能重复保存或计数')

    const confirmBtn = Array.from(dialog.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('准备新调用'),
    ) as HTMLButtonElement
    confirmBtn.click()
    await flushPromises()

    expect(invokeSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-invoke-unknown-result]').exists()).toBe(true)
    expect((wrapper.get('[data-invoke-submit-btn]').element as HTMLButtonElement).disabled).toBe(false)
    wrapper.unmount()
  })

  it('命名端口只显示原始输出，不从返回字段推断判定或计数', async () => {
    const { wrapper, invoke, submit } = mountInputs()
    const outputs = {
      result_port: { value: { passed: false, total: 12, ok: 10, ng: 2 } },
      other_port: { value: { status: 'OK', data: { count: 9 } } },
    }
    invoke.mockResolvedValueOnce({
      format_id: 'workflow-run-v1', workflow_run_id: 'test-outputs', workflow_runtime_id: 'runtime-minimal',
      project_id: 'project-1', application_id: 'app-1', state: 'succeeded',
      created_at: '2026-11-27T01:00:00Z', started_at: '2026-11-27T01:00:00Z', finished_at: '2026-11-27T01:00:01Z',
      requested_timeout_seconds: 30, input_payload: {}, template_outputs: {}, node_records: [], error: null,
      outputs, metadata: { workflow_run_record_mode: 'none' },
    })
    try {
      await submit()
      expect(wrapper.text()).toContain('执行成功')
      expect(wrapper.text()).not.toContain('业务结果')
      expect(wrapper.text()).not.toContain('总数')
      expect(wrapper.find('.runtime-body-viewer__summary').exists()).toBe(false)
      expect(JSON.parse(wrapper.get('.runtime-body-viewer__json').text())).toEqual(outputs)
      expect(wrapper.get('.invoke-result-footer').text()).not.toContain('查看记录')
    } finally { wrapper.unmount() }
  })

  it('HTTP 响应内容原样保留，不将业务字段解释为执行状态', async () => {
    const ngRun: WorkflowRun = {
      format_id: 'workflow-run-v1',
      workflow_run_id: 'run-ng-1',
      workflow_runtime_id: 'runtime-minimal',
      project_id: 'project-1',
      application_id: 'app-1',
      state: 'succeeded',
      created_at: '2026-11-27T01:00:00Z',
      started_at: '2026-11-27T01:00:00Z',
      finished_at: '2026-11-27T01:00:01Z',
      requested_timeout_seconds: 30,
      input_payload: {},
      outputs: {
        http_response: {
          status_code: 200,
          body: { status: 'NG', total: 80, ok: 78, ng: 2 },
        },
      },
      template_outputs: {},
      node_records: [],
      error: null,
      metadata: { workflow_run_record_mode: 'minimal' },
    }
    vi.spyOn(runtimeService, 'invokeWorkflowAppRuntime').mockResolvedValueOnce(ngRun)

    const wrapper = mount(WorkflowAppInvokePanel, {
      global: { plugins: [i18n, createPinia()] },
      props: {
        projectId: 'project-1',
        applicationId: 'app-1',
        application: null,
        graph: null,
        runtimes: [makeRuntime('minimal')],
        selectedRuntimeId: 'runtime-minimal',
        selectedRuntimeVersionLabel: 'v1',
        contract: { format_id: 'amvision.workflow-app-contract.v1', inputs: [], outputs: [] },
        canWrite: true,
        requestExamples: null,
      },
    })

    await flushPromises()
    await wrapper.get('[data-invoke-submit-btn]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('执行成功')
    expect(wrapper.text()).not.toContain('执行失败')
    expect(wrapper.text()).not.toContain('业务结果')
    expect(wrapper.getComponent(WorkflowRuntimeBodyViewer).props('statusCode')).toBe(200)
    expect(JSON.parse(wrapper.get('.runtime-body-viewer__json').text())).toEqual({ status: 'NG', total: 80, ok: 78, ng: 2 })
    expect(wrapper.get('.invoke-result-footer').text()).toContain('查看记录')
    wrapper.unmount()
  })
})
