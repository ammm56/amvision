import { shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it } from 'vitest'

import { i18n, setI18nLocale } from '@/platform/i18n'
import WorkflowApplicationSummaryPanel from './WorkflowApplicationSummaryPanel.vue'
import WorkflowInspectorShell from './WorkflowInspectorShell.vue'
import WorkflowPreviewInputPanel from './WorkflowPreviewInputPanel.vue'

function mountInspector() {
  return shallowMount(WorkflowInspectorShell, {
    global: { plugins: [i18n] },
    props: {
      collapsed: false,
      showNewAppDraftPanel: false,
      newWorkflowAppDraft: {
        displayName: '',
        applicationId: '',
        graphId: '',
        graphVersion: '',
        description: '',
      },
      newWorkflowAppSaveBlocker: null,
      showAppContractPanel: true,
      appInputBindings: [],
      appOutputBindings: [],
      inspectorDetail: {
        kind: 'application' as const,
        applicationId: 'inspection-app',
        templateInputText: 'request_image_ref',
        templateOutputText: 'result',
        previewRunText: null,
      },
      readGraphNodeTitle: () => '',
      bindingDisplayName: () => '',
      bindingKindSelectOptions: () => [],
      getBindingPayloadTypeId: () => '',
      previewInputBindings: [],
      previewInputState: {},
      previewBlockingMessages: [],
      imageRefTransportKindOptions: [],
      lastPreviewRun: null,
    },
  })
}

describe('WorkflowInspectorShell', () => {
  beforeEach(() => setI18nLocale('zh-CN'))

  it('只在首次读取文档时提示加载，刷新不遮挡现有属性和预览输入', async () => {
    const wrapper = mountInspector()
    const detail = wrapper.props('inspectorDetail')
    await wrapper.setProps({ loading: true, inspectorDetail: { kind: 'empty' }, showAppContractPanel: false })
    expect(wrapper.get('[role="status"]').text()).toBe('正在加载…')
    await wrapper.setProps({ inspectorDetail: detail, showAppContractPanel: true })
    expect(wrapper.find('[role="status"]').exists()).toBe(false)
    expect(wrapper.findComponent(WorkflowApplicationSummaryPanel).exists()).toBe(true)
    expect(wrapper.findComponent(WorkflowPreviewInputPanel).exists()).toBe(true)
  })

  it('在同一连续面板中同时显示属性和 Preview 输入', () => {
    const wrapper = mountInspector()

    expect(wrapper.find('.local-tabs').exists()).toBe(false)
    expect(wrapper.findComponent(WorkflowApplicationSummaryPanel).exists()).toBe(true)
    expect(wrapper.findComponent(WorkflowPreviewInputPanel).exists()).toBe(true)
  })
})
