import { mount } from '@vue/test-utils'
import { toRaw } from 'vue'
import { describe, expect, it } from 'vitest'

import { i18n } from '@/platform/i18n'
import type { PreviewNodeDisplay } from '../preview/useWorkflowPreviewDisplays'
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
  it('曲线仅记录同一面板的读数，独立入口互不清空，同入口无结果时清空', async () => {
    const props = {
      config: { format_id: 'amvision.workflow-app-mode.v1' as const, title: '', displays: [{ node_id: 'value', output_port: 'body', title: '读数', size: 'small' as const }] },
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
    wrapper.unmount()
  })

  it('uses only fields carried by the image, independent of other display results', async () => {
    const imageDisplay = display('image'), values = display('value')
    imageDisplay.image!.presentation = { type: 'value-display', fields: [{ label: '总产量', value: 24, format: 'integer' }] }
    values.payload = { type: 'value-display', fields: [{ label: 'Other', value: 999 }] }
    const props = {
      config: { format_id: 'amvision.workflow-app-mode.v1' as const, title: '', displays: [{ node_id: 'image', output_port: 'body', title: 'Image', size: 'medium' as const }] },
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
          format_id: 'amvision.workflow-app-mode.v1',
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
