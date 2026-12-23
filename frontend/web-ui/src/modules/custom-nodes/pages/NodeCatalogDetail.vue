<template>
  <div class="node-detail">
    <div class="node-detail__summary">
      <button v-if="node.node_pack_id" type="button" class="node-detail__link" @click="emit('pack', node.node_pack_id)"><StatusBadge tone="brand"><Package :size="13" />{{ source }}<ChevronRight :size="13" /></StatusBadge></button>
      <StatusBadge v-else tone="brand"><Blocks :size="13" />{{ source }}</StatusBadge>
      <StatusBadge v-if="node.version" tone="neutral">{{ node.version }}</StatusBadge>
    </div>
    <p v-if="description && tab !== 'usage'" class="node-detail__description">{{ description }}</p>
    <TabList variant="underline" :model-value="tab" :tabs="tabs" :label="t('customNodes.detail.title')" @update:model-value="tab = $event" />
    <template v-if="tab === 'ports'">
      <section v-for="group in portGroups" :key="group.id">
        <h3>{{ group.label }}</h3>
        <div v-if="group.ports.length" class="resource-table">
          <table>
            <thead><tr><th>{{ t('customNodes.ui.name') }}</th><th>{{ t('customNodes.ui.type') }}</th><th>{{ t('customNodes.ui.rules') }}</th></tr></thead>
            <tbody>
              <tr v-for="port in group.ports" :key="port.name">
                <th scope="row">{{ port.display_name || port.name }}</th>
                <td>{{ port.payload_type_id }}</td>
                <td>
                  <span>{{ portRule(port, group.id) }}</span>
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
    <section v-else-if="tab === 'parameters'" class="node-detail__parameters">
      <SearchField v-if="fields.length" v-model="query" :aria-label="t('customNodes.ui.searchParameters')" :placeholder="t('customNodes.ui.searchParameters')" />
      <div v-if="filteredFields.length" class="resource-table">
        <table class="node-parameter-table">
          <thead><tr><th>{{ t('customNodes.ui.name') }}</th><th>{{ t('customNodes.ui.type') }}</th><th>{{ t('customNodes.fields.defaultValue') }}</th><th>{{ t('customNodes.ui.rules') }}</th></tr></thead>
          <tbody>
            <tr v-for="field in filteredFields" :key="field.name">
              <th scope="row" :class="{ 'node-parameter-child': field.nested }">
                <button v-if="!searchTerm && parameterGroups.has(field.name)" type="button" class="node-parameter-group"
                  :aria-expanded="isGroupOpen(field)" @click="expanded.set(field.name, !isGroupOpen(field))">
                  <ChevronDown :size="14" aria-hidden="true" />{{ field.label }}
                </button>
                <code v-else-if="field.nested" class="node-parameter-path"><template v-for="(segment, index) in field.name.split('.')" :key="index">{{ index ? '.' : '' }}<wbr v-if="index" />{{ segment }}</template></code>
                <span v-else>{{ field.label }}</span>
              </th>
              <td>{{ schemaType(field.schema) }}</td>
              <td class="node-parameter-default" :title="field.defaultValue === null ? 'null' : format(field.defaultValue)">{{ field.defaultValue === null ? 'null' : format(field.defaultValue) }}</td>
              <td>
                {{ t(field.required ? 'customNodes.required' : 'customNodes.optional') }}
                <small v-if="parameterRules(field.schema)">{{ parameterRules(field.schema) }}</small>
                <small v-if="field.binding">{{ t('customNodes.ui.parameterBinding', { input: field.binding }) }}</small>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="muted-note">{{ t(fields.length ? 'customNodes.ui.noMatches' : 'customNodes.ui.noParameters') }}</p>
    </section>
    <section v-else>
      <p v-if="usage || description" class="node-detail__usage">{{ usage || description }}</p>
      <p v-else class="muted-note">{{ t('customNodes.ui.noUsage') }}</p>
      <dl v-if="node.input_ports.length || node.output_ports.length" class="node-detail__usage-ports">
        <div v-if="node.input_ports.length">
          <dt>{{ t('customNodes.ui.inputRules') }}</dt>
          <dd v-for="port in node.input_ports" :key="port.name">{{ port.display_name || port.name }} · {{ portRule(port, 'inputs') }}</dd>
        </div>
        <div v-if="node.output_ports.length">
          <dt>{{ t('customNodes.ui.outputRules') }}</dt>
          <dd v-for="port in node.output_ports" :key="port.name">{{ port.display_name || port.name }} · {{ port.payload_type_id }}</dd>
        </div>
      </dl>
    </section>
    <details class="node-detail__technical">
      <summary>{{ t('customNodes.ui.technical') }}</summary>
      <dl class="node-detail__facts">
        <div><dt>{{ t('customNodes.fields.nodeTypeId') }}</dt><dd><code>{{ node.node_type_id }}</code></dd></div>
        <div><dt>{{ t('customNodes.fields.category') }}</dt><dd>{{ node.category || '—' }}</dd></div>
        <div><dt>{{ t('customNodes.fields.implementationKind') }}</dt><dd>{{ node.implementation_kind }}</dd></div>
        <div><dt>{{ t('customNodes.fields.runtimeKind') }}</dt><dd>{{ node.runtime_kind }}</dd></div>
      </dl>
      <pre class="json-view">{{ JSON.stringify({ runtime_requirements: node.runtime_requirements, parameter_schema: node.parameter_schema }, null, 2) }}</pre>
    </details>
  </div>
</template>

<script setup lang="ts">
import { Blocks, ChevronDown, ChevronRight, Package } from '@lucide/vue'
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { SupportedLocale } from '@/platform/i18n'
import SearchField from '@/shared/ui/components/SearchField.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import type { NodeDefinition, NodePortDefinition, WorkflowJsonObject } from '@/workflows/workflow-editor/types'
import { resolveNodeDefinitionDescription, resolveNodeParameterDescription, resolveNodeParameterDisplayName } from '@/workflows/workflow-editor/node-definition-localization'

const props = defineProps<{ node: NodeDefinition; source: string }>()
const emit = defineEmits<{ pack: [id: string] }>()
const { t, locale } = useI18n()
const language = computed(() => locale.value as SupportedLocale)
const tab = ref('ports')
const query = ref('')
const searchTerm = computed(() => query.value.trim().toLowerCase())
const expanded = reactive(new Map<string, boolean>())
const description = computed(() => resolveNodeDefinitionDescription(props.node, language.value))
const usage = computed(() => typeof props.node.metadata.usage === 'string' ? props.node.metadata.usage : '')
const tabs = computed(() => ['ports', 'parameters', 'usage'].map((id) => ({ id, label: t('customNodes.ui.' + id) })))
const portGroups = computed(() => [
  { id: 'inputs', label: t('customNodes.detail.inputs'), ports: props.node.input_ports },
  { id: 'outputs', label: t('customNodes.detail.outputs'), ports: props.node.output_ports },
])
interface ParameterRow {
  name: string
  label: string
  description: string
  schema: WorkflowJsonObject
  defaultValue: unknown
  required: boolean
  nested?: boolean
  parent?: string
  binding?: string
}

const fields = computed<ParameterRow[]>(() => {
  const root = props.node.parameter_schema
  const configured = props.node.parameter_ui_schema?.fields
  const entries = configured?.length
    ? configured.filter((field) => !field.hidden).map((field) => ({
      name: field.parameter_name, label: resolveNodeParameterDisplayName(field, language.value) || field.parameter_name,
      description: resolveNodeParameterDescription(field, language.value),
      schema: { ...field.json_schema, ...schemaObject(schemaObject(root.properties)?.[field.parameter_name]) },
      defaultValue: field.default_value, required: field.required,
    }))
    : childRows(root, '')
  const bindings = new Map(props.node.parameter_input_bindings?.map((binding) => [binding.parameter_name, binding.input_port_name]))
  return entries.flatMap((entry) => expandSchemaRow({ ...entry, nested: false, binding: bindings.get(entry.name) }, root, new Set()))
})
const parameterGroups = computed(() => new Set(fields.value.map((field) => field.parent).filter(Boolean)))
const filteredFields = computed(() => {
  if (searchTerm.value) return fields.value.filter((field) =>
    [field.name, field.label, field.description].join(' ').toLowerCase().includes(searchTerm.value),
  )
  const closed = new Set<string>()
  return fields.value.filter((field) => {
    const hidden = field.parent != null && closed.has(field.parent)
    if (hidden || !isGroupOpen(field)) closed.add(field.name)
    return !hidden
  })
})
function isGroupOpen(field: ParameterRow): boolean {
  return expanded.get(field.name) ?? (field.schema.type === 'array' || field.name.endsWith('[]'))
}
function portRule(port: NodePortDefinition, group: string): string {
  const condition = port.metadata.condition ?? port.metadata.availability
  if (group === 'outputs' && condition != null) return format(condition)
  return [t(port.required ? 'customNodes.required' : 'customNodes.optional'), port.multiple ? t('customNodes.ui.multipleValues') : ''].filter(Boolean).join(' · ')
}
function format(value: unknown): string {
  if (value == null) return '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
function parameterRules(schema: WorkflowJsonObject): string {
  if (Array.isArray(schema.enum)) return schema.enum.map(format).join(' / ')
  const bounds = { minimum: '≥', maximum: '≤', exclusiveMinimum: '>', exclusiveMaximum: '<', minItems: '≥', maxItems: '≤', minLength: '≥', maxLength: '≤' }
  return Object.entries(bounds)
    .filter(([key]) => schema[key] != null)
    .map(([key, symbol]) => symbol + ' ' + format(schema[key]))
    .join(' · ')
}

function schemaObject(value: unknown): WorkflowJsonObject | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as WorkflowJsonObject : undefined
}

function childRows(schema: WorkflowJsonObject, path: string, parent = path): ParameterRow[] {
  const required = Array.isArray(schema.required) ? schema.required : []
  return Object.entries(schemaObject(schema.properties) ?? {}).flatMap(([key, value]) => {
    const child = schemaObject(value)
    if (!child) return []
    return [{
      name: path ? path + '.' + key : key, label: typeof child.title === 'string' ? child.title : key,
      description: typeof child.description === 'string' ? child.description : '', schema: child,
      defaultValue: child.default, required: required.includes(key), parent: parent || undefined, nested: !!parent,
    }]
  })
}

function expandSchemaRow(row: ParameterRow, root: WorkflowJsonObject, ancestors: Set<string>): ParameterRow[] {
  const ref = row.schema.$ref
  let schema = row.schema
  if (typeof ref === 'string' && ref.startsWith('#/')) {
    if (ancestors.has(ref)) return [row]
    const resolved = ref.slice(2).split('/').reduce<unknown>((value, part) =>
      schemaObject(value)?.[part.replace(/~1/g, '/').replace(/~0/g, '~')], root)
    schema = { ...schemaObject(resolved), ...schema }
    ancestors = new Set([...ancestors, ref])
  }
  const children = childRows(schema, row.name)
  const item = schemaObject(schema.items)
  if (item) {
    const itemPath = row.name + '[]'
    const itemChildren = childRows(item, itemPath, row.name)
    children.push(...(itemChildren.length ? itemChildren : [{
      name: itemPath, label: itemPath, description: typeof item.description === 'string' ? item.description : '',
      schema: item, defaultValue: item.default, required: false, nested: true, parent: row.name,
    }]))
  }
  const description = /^配置节点的.+[；;](?:必填|可选)参数/.test(row.description) ? '' : row.description
  return [{ ...row, schema, description }, ...children.flatMap((child) => expandSchemaRow(child, root, ancestors))]
}

function schemaType(schema: WorkflowJsonObject): string {
  if (Array.isArray(schema.type)) return schema.type.join(' / ')
  const alternatives = schema.anyOf ?? schema.oneOf
  if (Array.isArray(alternatives)) return alternatives.map((item) => format(schemaObject(item)?.type)).join(' / ')
  return format(schema.type ?? (schema.properties ? 'object' : schema.items ? 'array' : schema.$ref))
}
</script>

<style scoped>
.node-detail { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; }
.node-detail p, .node-detail h3 { margin: 0 0 8px; }
.node-detail section, .node-detail td, .node-detail th { min-width: 0; overflow-wrap: anywhere; }
.node-detail .resource-table table { width: 100%; min-width: 0; table-layout: fixed; }
.node-detail .resource-table thead th:first-child { width: 38%; }
.node-detail__parameters { display: grid; gap: 12px; grid-template-columns: minmax(0, 1fr); }
.node-detail .node-parameter-table thead th:nth-child(1) { width: 35%; }
.node-detail .node-parameter-table thead th:nth-child(2) { width: 18%; }
.node-detail .node-parameter-table thead th:nth-child(3) { width: 22%; }
.node-parameter-path { font-weight: 500; }
.node-detail .node-parameter-child { padding-inline-start: 23px; }
.node-parameter-group { display: inline-flex; align-items: center; gap: 5px; min-height: 26px; padding: 0 3px; border: 0; border-radius: 4px; background: transparent; color: inherit; font: inherit; text-align: start; cursor: pointer; }
.node-parameter-group:hover { background: var(--am-hover-surface); }
.node-parameter-group svg { flex: none; }
.node-parameter-group[aria-expanded="false"] svg { transform: rotate(-90deg); }
.node-detail td, .node-detail th { padding: 9px 10px; vertical-align: middle; }
.node-detail small { display: block; color: var(--am-text-muted); margin-top: 4px; font-weight: 400; }
.node-detail__summary { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.node-detail__summary :deep(.status-badge__label) { display: inline-flex; gap: 5px; align-items: center; }
.node-detail__description { color: var(--am-text-muted); overflow-wrap: anywhere; }
.node-detail p.node-detail__description { margin: 0; }
.node-detail__facts { display: grid; gap: 8px; }
.node-detail__facts div { display: grid; grid-template-columns: minmax(90px, 28%) minmax(0, 1fr); gap: 12px; }
.node-detail__facts dt { color: var(--am-text-muted); }
.node-detail__facts dd { margin: 0; }
.node-detail .node-parameter-default { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.node-detail__link:hover { text-decoration: underline; }
.node-detail__usage { white-space: pre-line; }
.node-detail__usage-ports { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px; margin: 0 0 12px; }
.node-detail__usage-ports > div { padding: 8px 12px; border: 1px solid var(--am-border); border-radius: 8px; }
.node-detail__usage-ports dt { font-weight: 600; margin-bottom: 6px; }
.node-detail__usage-ports dd { margin: 3px 0 0; overflow-wrap: anywhere; }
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
