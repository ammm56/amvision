import { describe, expect, it } from 'vitest'

import type { NodeDefinition, WorkflowGraphNode, WorkflowGraphEdge } from '../types'
import {
  buildWorkflowAppModeDisplayCandidates,
  orderWorkflowAppContractInputs,
  readWorkflowAppModeConfig,
  writeWorkflowAppModeConfig,
} from './workflow-app-mode'

import { isLegacyOperation } from '../node-roles'

describe('workflow app mode metadata', () => {
  it('第三方节点通过显示声明选择输出，不要求官方类型标识', () => {
    const id = 'custom.example.reading'
    const node: WorkflowGraphNode = {
      node_id: 'screen', node_type_id: id, enabled: true, parameters: { title: '温度' }, metadata: {}, ui_state: {},
    }
    const definition: NodeDefinition = {
      format_id: 'amvision.node-definition.v1', category: 'example.measure', description: '',
      implementation_kind: 'custom-node', runtime_kind: 'python-callable', runtime_requirements: {},
      input_ports: [], parameter_schema: {}, parameter_ui_schema: null,
      node_type_id: id, display_name: '读数', capability_tags: ['ui.preview'],
      metadata: { display_v1: { renderer: 'value-preview', output: 'reading' } },
      output_ports: ['raw', 'reading'].map(name => ({
        name, display_name: name, payload_type_id: 'response-body.v1', description: '',
        required: true, multiple: false, metadata: {},
      })),
    }
    const items = buildWorkflowAppModeDisplayCandidates([node], new Map([[id, definition]]))
    expect(items).toHaveLength(1)
    expect(items[0]).toMatchObject({ title: '温度', output_port: 'reading', renderer: 'value-preview' })
    expect(isLegacyOperation(id)).toBe(false)
    expect(isLegacyOperation('custom.amvar.system.task.result')).toBe(false)
    expect(isLegacyOperation('core.service.task.result')).toBe(true)
    expect(isLegacyOperation('core.io.image-preview')).toBe(true)
  })

  it('使用配置标题区分同类节点，并完整派生一对多和已禁用图片关联', () => {
    const nodes: WorkflowGraphNode[] = [
      { node_id: 'values', node_type_id: 'core.io.value-display', parameters: { title: '治具检测' }, ui_state: {}, metadata: {}, enabled: true },
      { node_id: 'image-1', node_type_id: 'core.io.image-preview', parameters: {}, ui_state: { title: '左边选位' }, metadata: {}, enabled: true },
      { node_id: 'image-2', node_type_id: 'core.io.image-preview', parameters: {}, ui_state: {}, metadata: {}, enabled: false },
    ]
    const definitions = new Map(nodes.map(node => [node.node_type_id, { node_type_id: node.node_type_id, display_name: node.node_type_id,
      capability_tags: ['ui.preview'], output_ports: [{ name: 'body', display_name: 'Body' }] } as NodeDefinition]))
    const edges = ['image-1', 'image-2'].map(id => ({ source_node_id: 'values', source_port: 'body', target_node_id: id, target_port: 'presentation' })) as WorkflowGraphEdge[]
    const before = JSON.stringify({ nodes, edges })
    const result = buildWorkflowAppModeDisplayCandidates(nodes, definitions, edges)
    expect(result[0]).toMatchObject({ title: '治具检测', node_title: '治具检测', connectedImages: [
      { nodeId: 'image-1', enabled: true }, { nodeId: 'image-2', enabled: false },
    ] })
    expect(result[1]!.presentationSource).toEqual({ nodeId: 'values', title: '治具检测', enabled: true })
    expect(result[1]!.title).toBe('左边选位')
    expect(result).toHaveLength(2)
    const disconnected = buildWorkflowAppModeDisplayCandidates(nodes, definitions, [])
    expect(disconnected[1]!.presentationSource).toBeUndefined()
    expect(disconnected[0]!.connectedImages).toEqual([])
    expect(JSON.stringify({ nodes, edges })).toBe(before)
  })
  it('round trips a normalized v1 config without changing sibling metadata', () => {
    const metadata = writeWorkflowAppModeConfig(
      { retained: true },
      {
        format_id: 'amvision.workflow-app-mode.v1',
        title: '  Station 1  ',
        displays: [{ node_id: 'preview-1', output_port: 'preview', title: ' Main ', size: 'large' }],
      },
    )

    expect(metadata.retained).toBe(true)
    expect(readWorkflowAppModeConfig(metadata)).toEqual({
      format_id: 'amvision.workflow-app-mode.v1',
      title: 'Station 1',
      displays: [{ node_id: 'preview-1', output_port: 'preview', title: 'Main', size: 'large' }],
    })
    expect(writeWorkflowAppModeConfig(metadata, null)).toEqual({ retained: true })
  })

  it('扩展布局写入 v2，拒绝旧格式夹带新尺寸及非法行高', () => {
    const display = { node_id: 'a', output_port: 'body', title: 'A', size: 'three-quarters' as const, rows: 3 }
    const config = { format_id: 'amvision.workflow-app-mode.v1' as const, title: '', displays: [display] }
    const metadata = writeWorkflowAppModeConfig({ other: true }, config)
    expect(metadata.other).toBe(true)
    expect(readWorkflowAppModeConfig(metadata)).toEqual({ ...config, format_id: 'amvision.workflow-app-mode.v2' })
    expect(readWorkflowAppModeConfig({ app_mode: config })).toBeNull()
    for (const rows of [0, -1, 1.5, 4, '2', null, true]) {
      expect(readWorkflowAppModeConfig({ app_mode: {
        ...config, format_id: 'amvision.workflow-app-mode.v2', displays: [{ ...display, rows }],
      } })).toBeNull()
    }
  })

  it('rejects duplicate, empty, or invalid display configuration', () => {
    expect(readWorkflowAppModeConfig({
      app_mode: {
        format_id: 'amvision.workflow-app-mode.v1',
        displays: [
          { node_id: 'preview-1', output_port: 'preview' },
          { node_id: 'preview-1', output_port: 'preview' },
        ],
      },
    })).toBeNull()
    expect(readWorkflowAppModeConfig({
      app_mode: { format_id: 'amvision.workflow-app-mode.v1', displays: [] },
    })).toBeNull()
    expect(readWorkflowAppModeConfig({
      app_mode: {
        format_id: 'amvision.workflow-app-mode.v1',
        displays: [{ node_id: 'preview-1', output_port: 'preview', size: 'huge' }],
      },
    })).toBeNull()
    expect(readWorkflowAppModeConfig({
      app_mode: {
        format_id: 'amvision.workflow-app-mode.v1',
        title: 'x'.repeat(129),
        displays: [{ node_id: 'preview-1', output_port: 'preview', size: 'medium' }],
      },
    })).toBeNull()
  })

  it('only exposes enabled ui.preview outputs', () => {
    const nodes = [
      { node_id: 'preview-1', node_type_id: 'preview', enabled: true },
      { node_id: 'preview-2', node_type_id: 'preview', enabled: false },
      { node_id: 'logic-1', node_type_id: 'logic', enabled: true },
    ] as WorkflowGraphNode[]
    const previewDefinition = {
      node_type_id: 'preview', display_name: 'Image Preview', capability_tags: ['ui.preview'],
      output_ports: [{ name: 'preview', display_name: 'Preview' }],
    } as unknown as NodeDefinition
    const logicDefinition = {
      node_type_id: 'logic', display_name: 'Logic', capability_tags: [], output_ports: [{ name: 'value' }],
    } as unknown as NodeDefinition

    expect(buildWorkflowAppModeDisplayCandidates(nodes, new Map([
      ['preview', previewDefinition], ['logic', logicDefinition],
    ]))).toEqual([{
      node_id: 'preview-1', output_port: 'preview', title: 'Image Preview', size: 'medium',
      node_title: 'Image Preview', output_title: 'Preview', node_type_id: 'preview',
    }])
  })

  it('orders contract inputs by the explicit App Entry binding order', () => {
    const contract = {
      format_id: 'amvision.workflow-app-contract.v1',
      application_id: 'app-1',
      inputs: [
        { binding_id: 'request_file' },
        { binding_id: 'request_image_ref' },
        { binding_id: 'request_json' },
      ],
      outputs: [],
    } as never
    const application = {
      bindings: [
        { binding_id: 'request_image_ref', direction: 'input' },
        { binding_id: 'request_json', direction: 'input' },
        { binding_id: 'result', direction: 'output' },
        { binding_id: 'request_file', direction: 'input' },
      ],
    } as never

    expect(orderWorkflowAppContractInputs(application, contract).map((item) => item.binding_id)).toEqual([
      'request_image_ref',
      'request_json',
      'request_file',
    ])
  })
})
