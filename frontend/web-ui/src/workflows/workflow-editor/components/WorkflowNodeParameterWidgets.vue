<template>
  <div ref="widgets" class="workflow-graph-node-widgets">
    <div
      v-for="field in fields"
      :key="`${node.node.node_id}-${field.parameter_name}`"
      class="workflow-graph-node-widget"
      :class="{ 'is-connected-input': isParameterInputConnected(node, field) }"
      @mousedown.stop
      @click.stop
    >
      <div
        class="workflow-graph-node-widget__label"
        :class="{ 'has-parameter-input': Boolean(readParameterInputPort(node, field)) }"
      >
        <span
          v-if="readParameterInputPort(node, field)"
          class="workflow-graph-port workflow-graph-port--input workflow-graph-parameter-port"
          :class="{
            'is-connected': isParameterInputConnected(node, field),
            'is-selected-endpoint': isSelectedEdgeEndpoint(node.node.node_id, requireParameterInputPort(node, field).name, 'input'),
            'is-draft-anchor': isDraftAnchorPort(node.node.node_id, requireParameterInputPort(node, field).name, 'input'),
          }"
          :data-node-id="node.node.node_id"
          :data-port-name="requireParameterInputPort(node, field).name"
          :data-payload-type-id="requireParameterInputPort(node, field).payload_type_id"
          data-port-direction="input"
          @mousedown.stop.prevent="emit('start-port-connection', $event, node, requireParameterInputPort(node, field), 'input')"
          @click.stop="emit('select-port-endpoint', node, requireParameterInputPort(node, field), 'input')"
          @contextmenu.prevent.stop="emit('open-port-context-menu', $event, node, requireParameterInputPort(node, field), 'input')"
        >
          <span class="workflow-graph-port__dot" aria-hidden="true" />
        </span>
        <span class="workflow-graph-node-widget__label-text">{{ readLabel(field) }}</span>
        <small
          v-if="isParameterInputConnected(node, field)"
          class="workflow-graph-node-widget__connection-source"
          :title="readParameterInputSourceTitle(node, field)"
        >{{ t('workflowEditor.feedback.parameterFromConnection') }}</small>
      </div>
      <button v-if="groups && node.node.node_type_id.startsWith('core.event.') && field.parameter_name === 'group_id'"
        type="button" class="workflow-binding-button" :disabled="isParameterEditorDisabled(node, field)"
        @click="groups.edit(node.node.node_id)">{{ groups.label(String(node.node.parameters.group_id || 'default')) }}</button>
      <DeviceNodeEditor compact v-else-if="devices && (node.definition?.metadata?.device_resource_v1 || node.definition?.metadata?.device_operation_v1)"
        :key="devices.project() + ':' + devices.application() + ':' + node.node.node_id" :node-id="node.node.node_id"
        :disabled="isParameterEditorDisabled(node, field)" />
      <WorkflowNodeExtension v-else :node="node" :field="field">
      <component
        :is="builtinEditor(node.definition, field.parameter_name)"
        v-if="builtinEditor(node.definition, field.parameter_name)"
        :key="`${node.node.node_id}:${field.parameter_name}`"
        :node-type="node.node.node_type_id"
        :model-value="readValue(node, field)" :disabled="isParameterEditorDisabled(node, field)"
        :parameters="node.node.parameters" :parameter-name="field.parameter_name"
        :preview-display="previewDisplay"
        :input-sources="editorSources?.(node.node.node_id)"
        :draft-issues="draftIssues ? (value:unknown)=>draftIssues!(node.node.node_id,field.parameter_name,value) : undefined"
        @update:model-value="emit('update-value', node, field, $event)"
      />
      <WorkflowDisplayAppearance
        v-else-if="field.json_schema['x-ui-widget'] === 'display-appearance'"
        :model-value="readValue(node, field)" :disabled="isParameterEditorDisabled(node, field)"
        @update:model-value="emit('update-value', node, field, $event)"
      />
      <WorkflowMeasurementResourcePicker
        v-else-if="field.json_schema['x-ui-widget'] === 'measurement-resource'"
        :model-value="readValue(node, field)" :schema="field.json_schema" :disabled="isParameterEditorDisabled(node, field)"
        @update:model-value="emit('update-value', node, field, $event)"
      />
      <CloudResourceParameter
        v-else-if="['cloud-source', 'cloud-target'].includes(String(field.json_schema['x-ui-widget']))"
        :model-value="readValue(node, field)" :schema="field.json_schema" :disabled="isParameterEditorDisabled(node, field)"
        @update:model-value="emit('update-value', node, field, $event)"
      />
      <WorkflowParameterRowsEditor
        v-else-if="field.json_schema['x-ui-widget'] === 'object-rows'"
        :model-value="readValue(node, field)" :schema="field.json_schema" :label="readLabel(field)"
        :disabled="isParameterEditorDisabled(node, field)"
        @update:model-value="emit('update-value', node, field, $event)"
      />
      <WorkflowParameterColorMap
        v-else-if="isColorMap(field)"
        :model-value="readValue(node, field)"
        :label="readLabel(field)"
        :key-label="readColorMapSchemaTitle(field, 'propertyNames', t('workflowEditor.colorMap.keyLabel'))"
        :value-label="readColorMapSchemaTitle(field, 'additionalProperties', t('workflowEditor.colorMap.valueLabel'))"
        :disabled="isParameterEditorDisabled(node, field)"
        @update:model-value="emit('update-value', node, field, $event)"
      />
      <SelectField
        v-else-if="field.enum_options.length"
        :model-value="readEnumValue(node, field)"
        :options="readEnumOptions(field)"
        :disabled="isParameterEditorDisabled(node, field)"
        :aria-label="readLabel(field)"
        @update:model-value="emit('update-enum', node, field, $event)"
      />
      <div
        v-else-if="isModelInferenceDeploymentField(node, field)"
        class="workflow-graph-node-widget__deployment"
      >
        <input
          :value="readTextValue(node, field)"
          readonly
          :title="readTextValue(node, field) || t('workflowEditor.deploymentPicker.notSelected')"
          :placeholder="t('workflowEditor.deploymentPicker.selectPlaceholder')"
        >
        <button
          type="button"
          :disabled="isParameterEditorDisabled(node, field)"
          :title="t('workflowEditor.deploymentPicker.selectApplicable')"
          :aria-label="t('workflowEditor.deploymentPicker.selectAria')"
          @mousedown.stop
          @click.stop="emit('select-deployment-instance', node)"
        >
          <ListFilter :size="13" />
          {{ t('workflowEditor.deploymentPicker.selectAction') }}
        </button>
      </div>
      <WorkflowGraphCheckbox
        v-else-if="isBoolean(field)"
        :checked="readBooleanValue(node, field)"
        :disabled="isParameterEditorDisabled(node, field)"
        :aria-label="readLabel(field)"
        @change="emit('update-checkbox', node, field, $event)"
      />
      <input
        v-else-if="isNumber(field)"
        type="number"
        :min="readWorkflowNumericParameterInputAttributes(field).min"
        :max="readWorkflowNumericParameterInputAttributes(field).max"
        :step="readWorkflowNumericParameterInputAttributes(field).step"
        :title="field.description || undefined"
        :value="readTextValue(node, field)"
        :disabled="isParameterEditorDisabled(node, field)"
        :aria-label="readLabel(field)"
        @input="emit('update-number', node, field, $event)"
      />
      <input
        v-else-if="isString(field)"
        :value="readTextValue(node, field)"
        :disabled="isParameterEditorDisabled(node, field)"
        :aria-label="readLabel(field)"
        @input="emit('update-text', node, field, $event)"
      />
      <template v-else-if="isJson(field)">
        <textarea
          :value="readJsonTextValue(node, field)"
          :disabled="isParameterEditorDisabled(node, field)"
          :aria-label="readLabel(field)"
          :placeholder="readJsonPlaceholder(field)"
          @input="emit('update-json-draft', node, field, $event)"
          @change="emit('commit-json-draft', node, field, $event)"
        />
      </template>
      </WorkflowNodeExtension>
    </div>
    <WorkflowCalibrationResourceSave v-if="isCalibrationDefinition(node.definition)" :parameters="node.node.parameters" :display="previewDisplay" />
  </div>
</template>

<script setup lang="ts">
import { defineAsyncComponent, inject, provide, ref, watchPostEffect } from 'vue'
import { bindingKey } from '../project/devices'
import { groupEditorKey } from '../project/entries'
import { widgetMeasurementKey } from '../geometry/extension-widget-layout'
import { parameterEditorSourcesKey, parameterDraftIssuesKey,parameterNodeContextKey } from '../parameters/editor-context'
import { ListFilter } from '@lucide/vue'
import WorkflowDisplayAppearance from './WorkflowDisplayAppearance.vue'
import { useI18n } from 'vue-i18n'

import SelectField from '@/shared/ui/components/Select.vue'
import WorkflowGraphCheckbox from './WorkflowGraphCheckbox.vue'
import WorkflowParameterColorMap from './WorkflowParameterColorMap.vue'
import WorkflowParameterRowsEditor from './WorkflowParameterRowsEditor.vue'
import WorkflowMeasurementResourcePicker from './WorkflowMeasurementResourcePicker.vue'
import CloudResourceParameter from '../point-cloud/CloudResourceParameter.vue'
import WorkflowCalibrationResourceSave from './WorkflowCalibrationResourceSave.vue'
import WorkflowNodeExtension from './WorkflowNodeExtension.vue'
import { builtinEditor, isCalibrationDefinition } from '../parameters/trusted-editors'
import { readNodeParameterInputPort } from '../parameters/parameter-input-bindings'
import { isModelInferenceDeploymentField } from '../parameters/useWorkflowDeploymentInstancePicker'
import { readWorkflowNumericParameterInputAttributes } from '../parameters/numeric-parameter-input'
import type { NodeDefinition, NodeParameterUiField, NodePortDefinition, WorkflowGraphNode } from '../types'
import type { PreviewNodeDisplay } from '../preview/useWorkflowPreviewDisplays'

type SelectValue = string | number | boolean | null

const { t } = useI18n()
const devices = inject(bindingKey, undefined)
const groups = inject(groupEditorKey, undefined)
const DeviceNodeEditor = defineAsyncComponent(() => import('../project/DeviceNodeEditor.vue'))
const editorSources=inject(parameterEditorSourcesKey,undefined)
const draftIssues=inject(parameterDraftIssuesKey,undefined)

interface SelectOption {
  label: string
  value: SelectValue
  description?: string
}

interface WorkflowNodeParameterNode {
  node: WorkflowGraphNode
  definition: NodeDefinition | null
  title: string
  x: number
  y: number
  width: number
  inputs: NodePortDefinition[]
  outputs: NodePortDefinition[]
}

const props = defineProps<{
  previewDisplay?: PreviewNodeDisplay | null
  node: WorkflowNodeParameterNode
  fields: NodeParameterUiField[]
  readLabel: (field: NodeParameterUiField) => string
  readEnumValue: (node: WorkflowNodeParameterNode, field: NodeParameterUiField) => string
  readEnumOptions: (field: NodeParameterUiField) => SelectOption[]
  isBoolean: (field: NodeParameterUiField) => boolean
  readBooleanValue: (node: WorkflowNodeParameterNode, field: NodeParameterUiField) => boolean
  isNumber: (field: NodeParameterUiField) => boolean
  readTextValue: (node: WorkflowNodeParameterNode, field: NodeParameterUiField) => string
  isString: (field: NodeParameterUiField) => boolean
  isColorMap: (field: NodeParameterUiField) => boolean
  readValue: (node: WorkflowNodeParameterNode, field: NodeParameterUiField) => unknown
  isJson: (field: NodeParameterUiField) => boolean
  readJsonTextValue: (node: WorkflowNodeParameterNode, field: NodeParameterUiField) => string
  readJsonPlaceholder: (field: NodeParameterUiField) => string
  isPortConnected: (nodeId: string, portName: string, direction: 'input' | 'output') => boolean
  isSelectedEdgeEndpoint: (nodeId: string, portName: string, direction: 'input' | 'output') => boolean
  isDraftAnchorPort: (nodeId: string, portName: string, direction: 'input' | 'output') => boolean
  readInputSourceLabel: (nodeId: string, portName: string) => string
}>()

const widgets = ref<HTMLElement>()
const measurements = inject(widgetMeasurementKey, undefined)
watchPostEffect(cleanup => {
  if (!widgets.value || !measurements) return
  const stop = measurements.observe(widgets.value, props.node, props.fields)
  if (stop) cleanup(stop)
})

provide(parameterNodeContextKey,()=>({nodeId:props.node.node.node_id,cloudPorts:props.node.inputs.filter(port=>port.payload_type_id==='point-cloud-ref.v1').map(port=>port.name),sources:editorSources?.(props.node.node.node_id)??{}}))
const emit = defineEmits<{
  'update-enum': [node: WorkflowNodeParameterNode, field: NodeParameterUiField, value: SelectValue]
  'update-checkbox': [node: WorkflowNodeParameterNode, field: NodeParameterUiField, event: Event]
  'update-number': [node: WorkflowNodeParameterNode, field: NodeParameterUiField, event: Event]
  'update-text': [node: WorkflowNodeParameterNode, field: NodeParameterUiField, event: Event]
  'update-value': [node: WorkflowNodeParameterNode, field: NodeParameterUiField, value: unknown]
  'update-json-draft': [node: WorkflowNodeParameterNode, field: NodeParameterUiField, event: Event]
  'commit-json-draft': [node: WorkflowNodeParameterNode, field: NodeParameterUiField, event: Event]
  'select-deployment-instance': [node: WorkflowNodeParameterNode]
  'start-port-connection': [event: MouseEvent, node: WorkflowNodeParameterNode, port: NodePortDefinition, direction: 'input']
  'select-port-endpoint': [node: WorkflowNodeParameterNode, port: NodePortDefinition, direction: 'input']
  'open-port-context-menu': [event: MouseEvent, node: WorkflowNodeParameterNode, port: NodePortDefinition, direction: 'input']
}>()

function readParameterInputPort(node: WorkflowNodeParameterNode, field: NodeParameterUiField): NodePortDefinition | null {
  return readNodeParameterInputPort(node.definition, field.parameter_name)
}

function requireParameterInputPort(node: WorkflowNodeParameterNode, field: NodeParameterUiField): NodePortDefinition {
  const port = readParameterInputPort(node, field)
  if (!port) throw new Error(`parameter input port missing: ${node.node.node_id}/${field.parameter_name}`)
  return port
}

function isParameterInputConnected(node: WorkflowNodeParameterNode, field: NodeParameterUiField): boolean {
  const port = readParameterInputPort(node, field)
  return port ? props.isPortConnected(node.node.node_id, port.name, 'input') : false
}

function isParameterEditorDisabled(node: WorkflowNodeParameterNode, field: NodeParameterUiField): boolean {
  return field.readonly || isParameterInputConnected(node, field)
}

function readParameterInputSourceTitle(node: WorkflowNodeParameterNode, field: NodeParameterUiField): string {
  const port = readParameterInputPort(node, field)
  if (!port) return ''
  const source = props.readInputSourceLabel(node.node.node_id, port.name)
  return source
    ? t('workflowEditor.feedback.parameterConnectionSource', { source })
    : t('workflowEditor.feedback.parameterFromConnection')
}

function readColorMapSchemaTitle(
  field: NodeParameterUiField,
  schemaKey: 'propertyNames' | 'additionalProperties',
  fallback: string,
): string {
  const schema = field.json_schema[schemaKey]
  if (!schema || typeof schema !== 'object' || Array.isArray(schema)) return fallback
  const title = (schema as Record<string, unknown>).title
  return typeof title === 'string' && title.trim() ? title.trim() : fallback
}
</script>

<style>
.workflow-binding-button {
  min-width: 0;
  min-height: 28px;
  padding: 3px 7px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font: inherit;
  border: 1px solid var(--graph-line, var(--am-border));
  background: var(--graph-panel-soft, var(--am-surface-soft));
  border-radius: 6px;
  color: var(--graph-text, var(--am-text));
  cursor: pointer;
}
.workflow-binding-button:hover { border-color: var(--am-brand-primary); }
.workflow-graph-node-widget:has(> .device-node) {
  display: block;
  grid-column: 1 / -1;
  min-width: 0;
}
.workflow-graph-node-widget:has(> .device-node) > .workflow-graph-node-widget__label {
  display: none;
}
/* 扩展负责表单标签。保留宿主的接线端口及连接来源，失败时恢复字段名称。 */
.workflow-graph-node-widgets:has(.workflow-extension-field),
.workflow-graph-node-widget:has(> .workflow-extension-field) {
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
}
.workflow-graph-node-widget:has(> .workflow-extension-field) { gap: 4px; }
.workflow-graph-node-widget:has(> .workflow-extension-field.is-ready) > .workflow-graph-node-widget__label:not(.has-parameter-input),
.workflow-graph-node-widget:has(> .workflow-extension-field.is-ready) .workflow-graph-node-widget__label-text { display: none; }
.workflow-graph-node-widget:has(> .workflow-extension-field.is-ready):has(> .has-parameter-input):not(.is-connected-input) {
  grid-template-columns: 18px minmax(0, 1fr);
}
.workflow-graph-node-widget > .workflow-extension-field {
  min-width: 0;
  max-width: 100%;
  max-height: 360px;
  overflow: auto;
  cursor: default;
}
</style>
