import { shallowReactive, type InjectionKey } from 'vue'
import { resolveContribution } from '@/platform/extensions/runtime'
import type { WorkflowGraphGeometryNodeView } from './useWorkflowGraphGeometry'
import type { WorkflowGraphNode, NodeParameterUiField } from '../types'

export interface WidgetLayout {
  height: number
  portCenters: Map<string, number>
}

/** 画布使用 transform 缩放。读取布局坐标，避免把视口像素当作图坐标。 */
function measure(widgets: HTMLElement) {
  const portCenters = new Map<string, number>()
  for (const port of widgets.querySelectorAll<HTMLElement>('.workflow-graph-parameter-port[data-port-name]')) {
    let center = port.offsetHeight / 2
    let current: HTMLElement | null = port
    while (current && current !== widgets.parentElement) {
      center += current.offsetTop
      current = current.offsetParent as HTMLElement | null
    }
    if (current && port.dataset.portName) portCenters.set(port.dataset.portName, center)
  }
  return { height: widgets.offsetHeight, portCenters }
}

export function createWidgetMeasurements() {
  // 视口裁剪时保持上次测量，避免节点离屏导致连线跳动。替换文档时随节点对象回收。
  const layouts = shallowReactive(new WeakMap<WorkflowGraphNode, {
    width: number; signature: string; layout: WidgetLayout
  }>())

  function signature(view: WorkflowGraphGeometryNodeView, fields: NodeParameterUiField[]) {
    if (!view.definition?.node_pack_id) return ''
    if (view.definition.metadata?.device_resource_v1 || view.definition.metadata?.device_operation_v1) {
      return 'device:' + view.node.node_type_id
    }
    const keys = fields.map(field => resolveContribution('parameterEditor', view.node.node_type_id, field.parameter_name)?.key)
    return keys.some(Boolean) ? JSON.stringify([keys, fields.map(field => field.parameter_name)]) : ''
  }

  function read(view: WorkflowGraphGeometryNodeView, fields: NodeParameterUiField[]) {
    const item = layouts.get(view.node)
    return item && item.width === view.width && item.signature === signature(view, fields) ? item.layout : undefined
  }

  function observe(widgets: HTMLElement, view: WorkflowGraphGeometryNodeView, fields: NodeParameterUiField[]) {
    const id = signature(view, fields)
    const node = view.node
    if (!id) {
      layouts.delete(node)
      return
    }
    const width = view.width
    let active = true
    function update() {
      if (!active) return
      const layout = measure(widgets)
      if (!layout.height) return
      const previous = layouts.get(node)
      if (previous && previous.width === width && previous.signature === id &&
          previous.layout.height === layout.height && previous.layout.portCenters.size === layout.portCenters.size &&
          [...layout.portCenters].every(([name, y]) => previous.layout.portCenters.get(name) === y)) return
      layouts.set(node, { signature: id, width, layout })
    }
    if (typeof ResizeObserver === 'undefined') {
      update()
      return
    }
    const observer = new ResizeObserver(update)
    observer.observe(widgets)
    for (const row of widgets.children) observer.observe(row)
    return () => { active = false; observer.disconnect() }
  }
  return { read, observe }
}

export const widgetMeasurementKey: InjectionKey<ReturnType<typeof createWidgetMeasurements>> = Symbol('workflow-widget-measurements')
