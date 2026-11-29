<template>
  <div class="node-detail">
    <p v-if="description">{{ description }}</p>
    <div class="node-detail__summary">
      <button v-if="node.node_pack_id" type="button" class="node-detail__link" @click="emit('pack', node.node_pack_id)">{{ source }}</button>
      <span v-else>{{ source }}</span>
      <span>{{ node.version || '—' }}</span>
    </div>
    <TabList variant="underline" :model-value="tab" :tabs="tabs" :label="t('customNodes.detail.title')" @update:model-value="tab = $event" />
    <template v-if="tab === 'ports'">
      <section v-for="group in portGroups" :key="group.id">
        <h3>{{ group.label }}</h3>
        <div v-if="group.ports.length" class="resource-table">
          <table>
            <thead><tr><th>{{ t('customNodes.ui.name') }}</th><th>{{ t('customNodes.ui.type') }}</th><th>{{ t('customNodes.ui.rules') }}</th></tr></thead>
            <tbody>
              <tr v-for="port in group.ports" :key="port.name">
                <th scope="row">{{ port.display_name || port.name }}<small v-if="portDescription(port)">{{ portDescription(port) }}</small></th>
                <td>{{ port.payload_type_id }}</td>
                <td>
                  <span>{{ outputRule(port, group.id) }}</span>
                  <small v-if="port.metadata.unit != null">{{ t('customNodes.ui.unit') }} · {{ format(port.metadata.unit) }}</small>
                  <small v-if="port.metadata.frame != null">{{ t('customNodes.ui.frame') }} · {{ format(port.metadata.frame) }}</small>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="muted-note">—</p>
      </section>
    </template>
    <section v-else-if="tab === 'parameters'">
      <label v-if="fields.length" class="field"><span>{{ t('customNodes.ui.searchParameters') }}</span><input v-model="query" type="search" /></label>
      <div v-if="filteredFields.length" class="resource-table">
        <table>
          <thead><tr><th>{{ t('customNodes.ui.name') }}</th><th>{{ t('customNodes.ui.type') }}</th><th>{{ t('customNodes.fields.defaultValue') }}</th><th>{{ t('customNodes.ui.rules') }}</th></tr></thead>
          <tbody>
            <tr v-for="field in filteredFields" :key="field.name">
              <th scope="row">{{ field.label }}<small v-if="field.description">{{ field.description }}</small></th>
              <td>{{ format(field.schema.type) }}</td>
              <td>{{ field.defaultValue === null ? 'null' : format(field.defaultValue) }}</td>
              <td>
                {{ t(field.required ? 'customNodes.required' : 'customNodes.optional') }}
                <small v-if="parameterRules(field.schema)">{{ parameterRules(field.schema) }}</small>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="muted-note">{{ t(fields.length ? 'customNodes.ui.noMatches' : 'customNodes.ui.noParameters') }}</p>
    </section>
    <section v-else>
      <p v-if="usage">{{ usage }}</p>
      <p v-else class="muted-note">{{ t('customNodes.ui.noUsage') }}</p>
      <ButtonLink v-if="canOpenEditor" to="/workflows/graph" size="sm" variant="secondary">{{ t('customNodes.ui.openEditor') }}</ButtonLink>
    </section>
    <details class="node-detail__technical">
      <summary>{{ t('customNodes.ui.technical') }}</summary>
      <dl class="detail-list">
        <div><dt>{{ t('customNodes.fields.nodeTypeId') }}</dt><dd><code>{{ node.node_type_id }}</code> <button type="button" class="node-detail__link" @click="copyId">{{ t('customNodes.ui.copy') }}</button><small v-if="copyStatus" role="status">{{ copyStatus }}</small></dd></div>
        <div><dt>{{ t('customNodes.fields.category') }}</dt><dd>{{ node.category || '—' }}</dd></div>
        <div><dt>{{ t('customNodes.fields.implementationKind') }}</dt><dd>{{ node.implementation_kind }}</dd></div>
        <div><dt>{{ t('customNodes.fields.runtimeKind') }}</dt><dd>{{ node.runtime_kind }}</dd></div>
      </dl>
      <pre class="json-view">{{ JSON.stringify({ runtime_requirements: node.runtime_requirements, parameter_schema: node.parameter_schema }, null, 2) }}</pre>
    </details>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { SupportedLocale } from '@/platform/i18n'
import ButtonLink from '@/shared/ui/components/ButtonLink.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import type { NodeDefinition, NodePortDefinition, WorkflowJsonObject } from '@/workflows/workflow-editor/types'
import { resolveNodeDefinitionDescription, resolveNodeParameterDescription, resolveNodeParameterDisplayName, resolveNodePortDescription } from '@/workflows/workflow-editor/node-definition-localization'

const props = defineProps<{ node: NodeDefinition; source: string; canOpenEditor: boolean }>()
const emit = defineEmits<{ pack: [id: string] }>()
const { t, locale } = useI18n()
const language = computed(() => locale.value as SupportedLocale)
const tab = ref('ports')
const query = ref('')
const copyStatus = ref('')
const description = computed(() => resolveNodeDefinitionDescription(props.node, language.value))
const usage = computed(() => typeof props.node.metadata.usage === 'string' ? props.node.metadata.usage : '')
const tabs = computed(() => ['ports', 'parameters', 'usage'].map((id) => ({ id, label: t('customNodes.ui.' + id) })))
const portGroups = computed(() => [
  { id: 'inputs', label: t('customNodes.detail.inputs'), ports: props.node.input_ports },
  { id: 'outputs', label: t('customNodes.detail.outputs'), ports: props.node.output_ports },
])
const fields = computed(() => {
  const configured = props.node.parameter_ui_schema?.fields
  if (configured?.length) {
    return configured.filter((field) => !field.hidden).map((field) => ({
      name: field.parameter_name, label: resolveNodeParameterDisplayName(field, language.value) || field.parameter_name,
      description: resolveNodeParameterDescription(field, language.value), schema: field.json_schema,
      defaultValue: field.default_value, required: field.required,
    }))
  }
  const properties = props.node.parameter_schema.properties as Record<string, WorkflowJsonObject> | undefined
  const required = Array.isArray(props.node.parameter_schema.required) ? props.node.parameter_schema.required : []
  return Object.entries(properties ?? {}).map(([name, schema]) => ({
    name, label: typeof schema.title === 'string' ? schema.title : name, schema,
    description: typeof schema.description === 'string' ? schema.description : '',
    defaultValue: schema.default, required: required.includes(name),
  }))
})
const filteredFields = computed(() => fields.value.filter((field) =>
  [field.name, field.label, field.description].join(' ').toLowerCase().includes(query.value.trim().toLowerCase()),
))
function portDescription(port: NodePortDefinition): string {
  const description = resolveNodePortDescription(port, language.value)
  return /^(必需|可选)(输入|输出).*数据契约为/.test(description) ? '' : description
}
function outputRule(port: NodePortDefinition, group: string): string {
  const condition = port.metadata.condition ?? port.metadata.availability
  if (group === 'outputs' && condition != null) return format(condition)
  return t(port.required ? 'customNodes.required' : 'customNodes.optional')
}
function format(value: unknown): string {
  if (value == null) return '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
function parameterRules(schema: WorkflowJsonObject): string {
  if (Array.isArray(schema.enum)) return schema.enum.map(format).join(' / ')
  const bounds = { minimum: '≥', maximum: '≤', exclusiveMinimum: '>', exclusiveMaximum: '<' }
  return Object.entries(bounds)
    .filter(([key]) => schema[key] != null)
    .map(([key, symbol]) => symbol + ' ' + format(schema[key]))
    .join(' · ')
}
async function copyId(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.node.node_type_id)
    copyStatus.value = t('customNodes.ui.copied')
  } catch {
    copyStatus.value = t('customNodes.ui.copyFailed')
  }
}
</script>

<style scoped>
.node-detail { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; }
.node-detail p, .node-detail h3 { margin: 0 0 8px; }
.node-detail section, .node-detail td, .node-detail th { min-width: 0; overflow-wrap: anywhere; }
.node-detail .resource-table table { width: 100%; min-width: 0; table-layout: fixed; }
.node-detail .resource-table thead th:first-child { width: 38%; }
.node-detail td, .node-detail th { padding: 9px 12px; vertical-align: top; }
.node-detail small { display: block; color: var(--am-text-muted); margin-top: 4px; font-weight: 400; }
.node-detail__summary { display: flex; gap: 14px; align-items: center; }
.node-detail__link { color: var(--am-brand-primary); background: transparent; border: 0; padding: 0; font: inherit; font-weight: 600; cursor: pointer; }
.node-detail__technical { border: 1px solid var(--am-border); border-radius: 8px; overflow-wrap: anywhere; }
.node-detail__technical summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 12px;
  list-style: none;
  cursor: pointer;
}
.node-detail__technical summary::-webkit-details-marker { display: none; }
.node-detail__technical summary::after {
  content: '';
  width: 7px;
  height: 7px;
  border-right: 1.5px solid var(--am-text-muted);
  border-bottom: 1.5px solid var(--am-text-muted);
  transform: translateY(-1px) rotate(45deg);
}
.node-detail__technical[open] > summary { background: var(--am-surface-soft); }
.node-detail__technical[open] > summary::after { transform: translateY(2px) rotate(225deg); }
.node-detail__technical summary:hover { background: var(--am-hover-surface); }
.node-detail__technical > :not(summary) { margin: 10px 12px; }
.node-detail__technical pre { max-height: 260px; overflow: auto; }
</style>
