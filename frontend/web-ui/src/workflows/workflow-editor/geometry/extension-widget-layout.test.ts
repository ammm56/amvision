import { computed, reactive } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { resolveContribution } from '@/platform/extensions/runtime'
import type { ExtensionBinding } from '@/platform/extensions/types'
import type { NodeParameterUiField } from '../types'
import { createWidgetMeasurements } from './extension-widget-layout'
import type { WorkflowGraphGeometryNodeView } from './useWorkflowGraphGeometry'

vi.mock('@/platform/extensions/runtime', () => ({ resolveContribution: vi.fn() }))
afterEach(() => { vi.unstubAllGlobals(); vi.resetAllMocks() })

it('按图坐标更新异步表单与端口，离屏保留高度，过期观察回调不再写入', () => {
  const view = reactive({
    node: { node_id: 'one', node_type_id: 'demo.test' }, definition: { node_pack_id: 'sample' }, width: 256,
  } as WorkflowGraphGeometryNodeView)
  const fields = [{ parameter_name: 'settings' }, { parameter_name: 'gain' }] as NodeParameterUiField[]
  const parent = document.createElement('div')
  parent.style.transform = 'scale(0.5)'
  parent.innerHTML = '<div><div></div><div><span class="workflow-graph-parameter-port" data-port-name="gain"></span></div></div>'
  const widgets = parent.firstElementChild as HTMLElement
  const port = widgets.querySelector('span')!
  let height = 50
  Object.defineProperty(widgets, 'offsetHeight', { get: () => height })
  Object.defineProperties(port, {
    offsetHeight: { value: 16 }, offsetParent: { value: parent }, offsetTop: { get: () => height + 60 },
  })
  const disconnect = vi.fn()
  let resize!: () => void
  vi.stubGlobal('ResizeObserver', class {
    constructor(callback: () => void) { resize = callback }
    observe = vi.fn()
    disconnect = disconnect
  })
  vi.mocked(resolveContribution).mockReturnValue({ key: 'active' } as ExtensionBinding)
  const measurements = createWidgetMeasurements()
  const read = computed(() => measurements.read(view, fields))
  const stop = measurements.observe(widgets, view, fields)
  expect(read.value).toBeUndefined()
  resize()
  expect(read.value?.height).toBe(50)
  height = 204
  resize()
  expect(read.value?.height).toBe(204)
  expect(read.value?.portCenters.get('gain')).toBe(272)
  expect(measurements.read({ ...view, node: { ...view.node } }, fields)).toBeUndefined()
  stop?.()
  expect(disconnect).toHaveBeenCalledOnce()
  height = 300
  resize()
  expect(read.value?.height).toBe(204)
  vi.mocked(resolveContribution).mockReturnValue(null)
  expect(measurements.read(view, fields)).toBeUndefined()
})
