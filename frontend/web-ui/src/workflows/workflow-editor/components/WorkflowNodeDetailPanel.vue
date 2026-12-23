<template>
  <section class="workflow-graph-inspector-card workflow-graph-node-summary">
    <div class="workflow-graph-inspector-card__header">
      <span class="workflow-graph-inspector-card__summary">
        <strong>{{ readTitle(node) }}</strong>
      </span>
      <label
        class="workflow-graph-inspector-switch"
        :title="t('workflowEditor.editor.enableNode')"
      >
        <WorkflowGraphCheckbox
          :aria-label="t('workflowEditor.editor.enableNode')"
          :checked="node.node.enabled !== false"
          @change="emit('updateEnabled', node, $event)"
        />
      </label>
    </div>
  </section>
  <section v-if="devices && (node.definition?.metadata?.device_resource_v1 || node.definition?.metadata?.device_operation_v1)"
    class="workflow-graph-inspector-card workflow-device-properties">
    <DeviceNodeEditor :key="devices.project() + ':' + devices.application() + ':' + node.node.node_id"
      :node-id="node.node.node_id" :disabled="!devices.writable()" />
  </section>
  <WorkflowNodeExtension v-if="node.definition" :node="node" />
  <section v-else class="workflow-graph-inspector-card">
    <p role="alert">节点定义不可用，请检查节点包是否已启用。已保留原始参数和连线。</p>
    <pre class="json-view">{{ JSON.stringify(node.node.parameters, null, 2) }}</pre>
  </section>
</template>

<script setup lang="ts">
import { defineAsyncComponent, inject } from 'vue'
import { bindingKey } from '../project/devices'
import { useTranslation } from '@/platform/i18n'

import type { WorkflowGraphNodeView } from '../nodes/useWorkflowGraphNodeViews'
import WorkflowNodeExtension from './WorkflowNodeExtension.vue'
import WorkflowGraphCheckbox from './WorkflowGraphCheckbox.vue'

const { t } = useTranslation()
const devices = inject(bindingKey, undefined)
const DeviceNodeEditor = defineAsyncComponent(() => import('../project/DeviceNodeEditor.vue'))

defineProps<{
  node: WorkflowGraphNodeView
  readTitle: (node: WorkflowGraphNodeView) => string
}>()

const emit = defineEmits<{
  updateEnabled: [node: WorkflowGraphNodeView, event: Event]
}>()
</script>
