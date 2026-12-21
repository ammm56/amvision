import { computed, defineAsyncComponent, getCurrentInstance, h, inject, render, watch, type Component } from 'vue'
import type { CloudSelection, Host, Snapshot } from '@/platform/extensions/types'
import { panelContainer } from '@/platform/extensions/panel-container'
import { parameterCloudPreviewsKey, parameterEditorSourcesKey, parameterPreviewStateKey } from './editor-context'
import type { WorkflowNodeParameterView } from './useWorkflowNodeParameters'

const CloudViewer = defineAsyncComponent(() => import('../point-cloud/CloudViewer.vue').then(module => module.default))

/** 点云内容与资产引用仅驻留在宿主。对外提供当前节点与直接输入的显示标识。 */
export function useCloudExtension(node: () => WorkflowNodeParameterView, projectId: () => string | undefined) {
  const context = getCurrentInstance()!.appContext
  const previews = inject(parameterCloudPreviewsKey, undefined)
  const sources = inject(parameterEditorSourcesKey, undefined)
  const state = inject(parameterPreviewStateKey, undefined)
  const inputs = computed(() => (node().definition?.input_ports ?? [])
    .filter(port => port.payload_type_id === 'point-cloud-ref.v1').map(port => port.name))
  const eligible = computed(() => !!inputs.value.length || node().definition?.output_ports?.some(port =>
    port.payload_type_id === 'point-cloud-ref.v1'))
  const run = computed(() => state?.().succeeded ? state().runId : '')
  const displays = computed(() => {
    if (!eligible.value || !run.value || !previews) return []
    const nodeId = node().node.node_id
    const connections = sources?.(nodeId) ?? {}
    const ports = inputs.value.flatMap(name => connections[name] ?? [])
    return previews().filter(item => item.projectId === projectId() && item.sourceNodeId &&
      (item.sourceNodeId === nodeId || ports.some(port => port.nodeId === item.sourceNodeId &&
        port.outputPort === item.sourcePort))).map(item => ({ ...item, id: JSON.stringify([run.value, item.id]) }))
  })
  const summary = computed(() => {
    if (!previews || !eligible.value) return {}
    return {
      cloudInputs: inputs.value, cloudRunId: run.value,
      cloudDisplays: displays.value.map(({ payload, ...item }) => {
        const { type, state, spatial, observation_id, bounds } = payload
        const frame = (payload.geometry as Snapshot | undefined)?.frame
        return { ...item, payload: { type, state, spatial, observation_id, bounds, ...(frame ? {
          geometry: { format_id: 'amvision.geometry-preview.v1', frame, curves: [] },
        } : {}) } }
      }),
    }
  })

  const mount: NonNullable<Host['mountCloudPreview']> = (slot, id, event) => {
    const find = (key:unknown) => displays.value.find(item => item.id === key)
    const current = find(id)
    if (!current) throw Error('三维显示已失效')
    const location = panelContainer(slot, slot)
    const element = location.container
    element.style.cssText = 'display:grid;min-height:0;height:100%;min-width:0'
    let disposed = false
    const valid = () => !disposed && location.present() && find(id)?.payload === current.payload
    const stop = watch(valid, ok => { if (!ok) dispose() }, { flush: 'sync' })
    const observer = new MutationObserver(() => { if (!valid() || !slot.isConnected) dispose() })
    observer.observe(slot.getRootNode(), { childList: true, subtree: true })
    function dispose() {
      if (disposed) return
      disposed = true
      stop()
      observer.disconnect()
      render(null, element)
      location.remove()
    }
    function forward(name:CloudSelection, data:Snapshot) {
      if (!valid()) return
      const { payload, ...selection } = data
      if (payload === current!.payload) event(name, selection)
    }
    return { dispose, update(options) {
      if (!valid()) return dispose()
      const { editRois, selectedRoiId, candidate, editArc, roiScope, hiddenRoiIds, presentation } = options
      const view = h(CloudViewer as Component, {
        projectId: current.projectId, payload: current.payload, comparePayload: find(options.compareId)?.payload,
        editRois, selectedRoiId, candidate, editArc, roiScope, presentation,
        pickActive: options.pickActive === true, allowPick: options.allowPick === true,
        hiddenRoiIds: new Set(Array.isArray(hiddenRoiIds) ? hiddenRoiIds : []),
        onRoiChange: (roi:Snapshot) => { if (valid()) event('roi-change', roi) },
        onCandidate: (point:Snapshot) => forward('candidate', point),
        onArcChange: (arc:Snapshot) => forward('arc-change', arc),
        onFeatureSelection: (feature:Snapshot) => forward('feature-selection', feature),
      })
      view.appContext = context
      render(view, element)
    } }
  }
  return { summary, mount }
}
