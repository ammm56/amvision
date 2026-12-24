import { mount } from '@vue/test-utils'
import { toRaw } from 'vue'
import { describe, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import type { PreviewNodeDisplay } from '../preview/useWorkflowPreviewDisplays'
import ExtensionOutlet from '@/platform/extensions/ExtensionOutlet.vue'
import WorkflowAppModeDisplayGrid from './WorkflowAppModeDisplayGrid.vue'

function display(kind: 'image' | 'value'): PreviewNodeDisplay {
  return {
    nodeId: kind,
    nodeTypeId: `core.io.${kind}-preview`,
    outputName: 'body',
    title: kind,
    kind,
    payload: {},
    statusText: '',
    formattedValue: kind === 'value' ? '{\n  "state": "ok"\n}' : '',
    image: kind === 'image'
      ? {
          nodeId: kind,
          title: 'image',
          src: 'data:image/png;base64,AA==',
          displaySrc: null,
          sourceSrc: null,
          statusText: '',
          transportKind: 'base64',
          mediaType: 'image/png',
          width: 1920,
          height: 1768,
          objectKey: null,
          displayWidth: null,
          displayHeight: null,
          displayObjectKey: null,
          sourceWidth: 1920,
          sourceHeight: 1768,
          sourceObjectKey: null,
          displayScale: null,
          previewImageKind: null,
          overlays: [],
          interaction: null,
        }
      : null,
    galleryItems: [],
    columns: [],
    rows: [],
    rowCount: null,
    emptyText: null,
  }
}

describe('WorkflowAppModeDisplayGrid', () => {
  it('原位展开与还原保留未提交输入，不触发执行或打开 JSON', async () => {
    const wrapper = mount(WorkflowAppModeDisplayGrid, {
      attachTo: document.body,
      global: { plugins: [i18n] },
      props: {
        config: { format_id: 'amvision.workflow-app-mode.v2', title: '', displays: [
          { node_id: 'first', output_port: 'body', title: '备注', size: 'quarter' },
          { node_id: 'second', output_port: 'body', title: '宽度', size: 'wide', rows: 2 },
        ] },
        widgets: { first: { kind: 'text', interactive: true, entryId: 'input', parameters: {} } },
        displays: {}, nodeTitles: {}, hasRun: false, enabledEntries: new Set(['input']),
      },
    })
    const input = wrapper.get('input')
    await input.setValue('待复核')
    const other = wrapper.findAll('article')[1]!
    await wrapper.get('header button').trigger('click')
    expect(other.isVisible()).toBe(false)
    await input.trigger('keydown', { key: 'Escape' })
    expect(other.isVisible()).toBe(true)
    expect(wrapper.get('input').element.value).toBe('待复核')
    expect(wrapper.emitted('send')).toBeUndefined()
    expect(wrapper.emitted('openDisplay')).toBeUndefined()
    wrapper.unmount()
  })

  it('界面恢复只同步最后有效读数，拒绝旧帧、非法值和停用后的提交', async () => {
    const props = {
      config: { format_id: 'amvision.workflow-app-mode.v2' as const, title: '', displays: [{ node_id: 'value', output_port: 'body', title: '读数', size: 'small' as const }] },
      displays: {}, nodeTitles: {}, hasRun: true, enabledEntries: new Set(['input']),
      widgets: { value: { kind: 'number', interactive: true, entryId: 'input', parameters: { minimum: 0 } } },
    }
    const wrapper = mount(WorkflowAppModeDisplayGrid, {
      props, global: { plugins: [i18n], stubs: { ExtensionOutlet: true } },
    })
    await wrapper.setProps({
      currentRuns: new Map([['value', 'first']]),
      displays: { '["value","body"]': { ...display('value'), payload: { value: 152 }, workflowRunId: 'first' } },
    })
    const send = vi.fn().mockResolvedValue(true)
    const binding = { key: 'view', kind: 'appWidget' as const, packId: 'third', nodeType: 'third.input',
      uiDigest: 'ui', backendDigest: 'backend', exportId: 'meter' }
    const extension = { nodeId: 'value', projectId: 'project', send, binding }
    await wrapper.setProps({ widgets: { value: { ...props.widgets.value, extension } } })
    const outlet = wrapper.getComponent(ExtensionOutlet)
    expect(outlet.props('snapshot')).toMatchObject({ value: 152, readonly: false })
    expect(send).not.toHaveBeenCalled()
    const submit = outlet.props('sendValue')!
    for (const input of [-1, NaN, Infinity, '0', true]) await expect(submit(input)).rejects.toThrow()
    await submit(0)
    expect(send).toHaveBeenCalledExactlyOnceWith(0)
    await wrapper.setProps({ currentRuns: new Map([['value', 'failed']]), enabledEntries: new Set(),
      disabledReasons: new Map([['input', '已暂停 · 必需组故障']]) })
    expect(outlet.props('snapshot')).toMatchObject({ value: null, readonly: true })
    expect(wrapper.text()).toContain('已暂停 · 必需组故障')
    await expect(submit(1)).rejects.toThrow()
    expect(send).toHaveBeenCalledTimes(1)
    await wrapper.setProps({ enabledEntries: new Set(['input']), disabledReasons: new Map() })
    expect(wrapper.text()).not.toContain('必需组故障')
    expect(outlet.props('snapshot')).toMatchObject({ value: null, readonly: false })
    wrapper.unmount()
  })

  it('曲线仅记录同一面板的读数，独立入口互不清空，同入口无结果时清空', async () => {
    const props = {
      config: { format_id: 'amvision.workflow-app-mode.v2' as const, title: '', displays: [{ node_id: 'value', output_port: 'body', title: '读数', size: 'small' as const }] },
      displays: {}, nodeTitles: {}, hasRun: true,
      widgets: { value: { kind: 'trend', interactive: false, parameters: { unit: 'px' } } },
    }
    const wrapper = mount(WorkflowAppModeDisplayGrid, { props, global: { plugins: [i18n] } })
    for (let value = 0; value <= 60; value++) {
      await wrapper.setProps({
        currentRuns: new Map([['value', String(value)]]),
        displays: { '["value","body"]': { ...display('value'), payload: { value }, workflowRunId: String(value) } },
      })
    }
    expect(wrapper.get('polyline').attributes('points')?.split(' ')).toHaveLength(60)
    await wrapper.setProps({ currentRuns: new Map([['other', 'next']]), displays: {} })
    expect(wrapper.text()).toContain('60 px')
    await wrapper.setProps({ currentRuns: new Map([['value', 'next']]) })
    expect(wrapper.text()).not.toContain('60 px')
    expect(wrapper.text()).toContain('数据中断')
    await wrapper.setProps({
      currentRuns: new Map([['value', 'back']]),
      displays: { '["value","body"]': { ...display('value'), payload: { value: 0, sampled_at: 1700000000 }, workflowRunId: 'back' } },
    })
    expect(wrapper.text()).toContain('采集时间')
    expect(wrapper.find('polyline').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('数据中断')
    wrapper.unmount()
  })

  it('uses only fields carried by the image, independent of other display results', async () => {
    const imageDisplay = display('image'), values = display('value')
    imageDisplay.image!.presentation = { type: 'value-display', fields: [{ label: '总产量', value: 24, format: 'integer' }] }
    values.payload = { type: 'value-display', fields: [{ label: 'Other', value: 999 }] }
    const props = {
      config: { format_id: 'amvision.workflow-app-mode.v2' as const, title: '', displays: [{ node_id: 'image', output_port: 'body', title: 'Image', size: 'medium' as const }] },
      displays: { '["image","body"]': imageDisplay, '["value","body"]': values }, nodeTitles: {}, hasRun: true,
    }
    const wrapper = mount(WorkflowAppModeDisplayGrid, { props, global: { plugins: [i18n] } })
    expect(wrapper.text()).not.toContain('总产量24')
    await wrapper.find('img').trigger('load')
    expect(wrapper.text()).toContain('总产量24')
    await wrapper.find('.workflow-graph-node-preview').trigger('dblclick')
    expect(toRaw((wrapper.emitted('openDisplay')![0]![0] as PreviewNodeDisplay).image!)).toBe(imageDisplay.image)
    await wrapper.setProps({ displays: { ...props.displays, '["image","body"]': display('image') } })
    expect(wrapper.text()).not.toContain('总产量24')
    expect(wrapper.text()).not.toContain('999')
    wrapper.unmount()
  })

  it('renders image and value previews together in their bounded slots', () => {
    const wrapper = mount(WorkflowAppModeDisplayGrid, {
      props: {
        config: {
          format_id: 'amvision.workflow-app-mode.v2',
          title: '',
          displays: [
            { node_id: 'image', output_port: 'body', title: 'Image', size: 'medium' },
            { node_id: 'value', output_port: 'body', title: 'Value', size: 'medium' },
          ],
        },
        displays: {
          '["image","body"]': display('image'),
          '["value","body"]': display('value'),
        },
        nodeTitles: {},
        hasRun: true,
      },
      global: { plugins: [i18n] },
    })

    expect(wrapper.find('.app-mode-displays__slot--image img').exists()).toBe(true)
    expect(wrapper.find('.app-mode-displays__slot--value .workflow-graph-node-preview__json').text())
      .toContain('"state": "ok"')
  })
})
