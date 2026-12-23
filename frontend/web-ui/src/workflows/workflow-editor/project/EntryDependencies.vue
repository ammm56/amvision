<template>
  <section v-if="rows.length" class="entry-list">
    <strong>{{ t('entries') }} · {{ rows.length }}</strong>
    <details v-for="entry in rows" :key="entry.entry_id">
      <summary>
        <b :title="entry.display_name || entry.entry_id">{{ entry.display_name || entry.entry_id }}</b>
        <span :title="entry.group_name">{{ entry.group_name || entry.group_id }}</span>
        <small>{{ t(entry.required ? 'required' : 'optional') }}</small>
      </summary>
      <dl>
        <template v-for="[key, value] in lines(entry)" :key="key">
          <dt>{{ key }}</dt><dd>{{ value }}</dd>
        </template>
      </dl>
      <small v-if="entry.allow_when_degraded">{{ t('isolate') }}</small>
    </details>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { admissionMessages } from './admission-messages'

interface Row {
  entry_id: string
  display_name: string
  group_id: string
  group_name: string
  kind: string
  required: boolean
  allow_when_degraded: boolean
  protocol?: string
  inputs: string[]
  outputs: string[]
  node_ids: string[]
  models: Array<{ node_id: string; mode: string; deployment_instance_id?: string }>
  devices: Array<{ resource_id: string; node_id: string; channel: string; action: string; wait_ms: number }>
  service_nodes: string[]
}
const props = defineProps<{ routes?: unknown }>()
const { t } = useI18n({ useScope: 'local', messages: admissionMessages })
const rows = computed<Row[]>(() => Array.isArray(props.routes) ? props.routes : [])

function lines(row: Row) {
  return [
    ['ID', row.entry_id], [t('protocol'), row.protocol || row.kind],
    [t('inputs'), row.inputs.join(', ') || '—'], [t('outputs'), row.outputs.join(', ') || '—'],
    [t('models'), row.models.map(m => [m.node_id, m.deployment_instance_id, m.mode].filter(Boolean).join(' · ')).join('\n')],
    [t('devices'), row.devices.map(d => [d.node_id, d.resource_id, d.channel, d.action, d.wait_ms + ' ms'].join(' · ')).join('\n')],
    [t('services'), row.service_nodes.join(', ')], [t('nodes'), row.node_ids.join(', ')],
  ].filter(([, value]) => value)
}
</script>

<style scoped>
.entry-list { display: grid; gap: 6px; margin-block: 10px; max-height: min(36vh, 350px); overflow: auto; font-size: 13px; }
details { min-width: 0; padding: 8px 10px; border: 1px solid var(--am-border); border-radius: 6px; }
summary { display: grid; grid-template-columns: auto minmax(0, 1fr) minmax(0, .7fr) auto; gap: 8px; align-items: center; cursor: pointer; }
summary::before { content: '›'; }
details[open] summary::before { transform: rotate(90deg); }
summary > * { text-overflow: ellipsis; white-space: nowrap; overflow: hidden; }
span, dt, small { color: var(--am-text-muted); font-size: 12px; }
dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 6px 12px; margin-bottom: 0; }
dd { overflow-wrap: anywhere; white-space: pre-line; margin: 0; }
</style>
