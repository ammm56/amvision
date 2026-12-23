<template>
  <WorkflowGraphNode
    v-for="node in visibleNodes"
    :key="node.node.node_id"
    v-bind="nodeProps"
    :style="entryScope && !entryScope.has(node.node.node_id) ? {opacity: 0.4} : undefined"
    :node="node"
    :selected="selectedNodeIds ? selectedNodeIds.has(node.node.node_id) : selectedNodeId === node.node.node_id"
    :runtime-failed="lastPreviewFailureNodeId === node.node.node_id"
    v-on="nodeEvents"
    @focusin="retainInteractedNode"
    @mousedown.capture="retainInteractedNode"
  />
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import WorkflowGraphNode from './WorkflowGraphNode.vue'
import type { WorkflowGraphNodeView } from '../nodes/useWorkflowGraphNodeViews'
import type { WorkflowGraphNodeProps, WorkflowGraphNodeEvents } from './workflow-graph-node.types'
import { visibleWorkflowNodes, type WorkflowVisibleRect } from '../canvas/workflowVisibleNodes'

const props = defineProps<Omit<WorkflowGraphNodeProps, 'node'> & {
  nodes: WorkflowGraphNodeView[]
  viewport?: WorkflowVisibleRect | null
  entryScope?: Set<string>
  connectionNodeId?: string | null
}>()
const emit = defineEmits<WorkflowGraphNodeEvents>()
// 焦点或弹出编辑器所属节点保持挂载，直到交互转移至另一节点。
const interactedNodeId = ref<string | null>(null)
function retainInteractedNode(event: Event) {
  const element = event.currentTarget
  if (element instanceof HTMLElement) interactedNodeId.value = element.dataset.nodeId ?? null
}
const visibleNodes = computed<WorkflowGraphNodeView[]>((previous) => {
  const pinned = new Set(props.selectedNodeIds ?? (props.selectedNodeId ? [props.selectedNodeId] : []))
  if (interactedNodeId.value) pinned.add(interactedNodeId.value)
  if (props.connectionNodeId) pinned.add(props.connectionNodeId)
  const nodes = visibleWorkflowNodes(props.nodes, props.viewport, pinned, props.readNodeHeight)
  // 视口或坐标变化但挂载成员不变时，保持节点层列表身份。
  return previous && previous.length === nodes.length && nodes.every((node, index) => node === previous[index]) ? previous : nodes
})
// 全局选中集合不下传；选中或错误状态变化时仅更新对应节点。
const nodeProps = computed(() => {
  const { nodes: _nodes, entryScope: _scope, viewport: _viewport, connectionNodeId: _connection, selectedNodeIds: _ids, selectedNodeId: _id, lastPreviewFailureNodeId: _failure, ...rest } = props
  return { ...rest, selectedNodeId: null, lastPreviewFailureNodeId: null }
})
// 避免在 v-for 每次执行时创建新回调，导致无关节点更新。
const nodeEvents: { [Event in keyof WorkflowGraphNodeEvents]: (...args: WorkflowGraphNodeEvents[Event]) => void } = {
  startNodeDrag: (event, node) => emit('startNodeDrag', event, node),
  nodeClick: (nodeId, event) => emit('nodeClick', nodeId, event),
  openNodeContextMenu: (event, node) => emit('openNodeContextMenu', event, node),
  startPortConnection: (event, node, port, direction) => emit('startPortConnection', event, node, port, direction),
  selectPortEndpoint: (node, port, direction) => emit('selectPortEndpoint', node, port, direction),
  openPortContextMenu: (event, node, port, direction) => emit('openPortContextMenu', event, node, port, direction),
  updateEnumParameter: (node, field, value) => emit('updateEnumParameter', node, field, value),
  updateCheckboxParameter: (node, field, event) => emit('updateCheckboxParameter', node, field, event),
  updateNumberParameter: (node, field, event) => emit('updateNumberParameter', node, field, event),
  updateTextParameter: (node, field, event) => emit('updateTextParameter', node, field, event),
  updateValueParameter: (node, field, value) => emit('updateValueParameter', node, field, value),
  updateJsonParameterDraft: (node, field, event) => emit('updateJsonParameterDraft', node, field, event),
  commitJsonParameterDraft: (node, field, event) => emit('commitJsonParameterDraft', node, field, event),
  selectDeploymentInstance: node => emit('selectDeploymentInstance', node),
  openPreviewDisplay: display => emit('openPreviewDisplay', display),
  openPreviewImage: image => emit('openPreviewImage', image),
}
</script>
