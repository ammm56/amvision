<template>
  <button v-if="compact && binding" type="button" class="device-node-summary" :title="summary"
    @pointerdown.stop @mousedown.stop @dblclick.stop @click.stop="editor.inspect?.(nodeId)">
    <Cable :size="15" /><span>{{ summary }}</span><ChevronRight :size="14" />
  </button>
  <section v-else-if="binding" :class="['device-node', { 'is-action': !!binding.action }]" :aria-label="binding.driver"
    @pointerdown.stop @mousedown.stop @wheel.stop @dblclick.stop @keydown.stop @contextmenu.stop>
    <InlineError v-if="error || editor.error.value" :message="error || editor.error.value" />
    <Button v-if="editor.error.value" size="sm" @click="editor.load(true)">{{ t('refresh') }}</Button>
    <small v-if="!profile">{{ editor.loading.value ? '…' : t('unavailable') }}</small>
    <template v-else-if="binding.action">
      <small v-if="!channels.length">{{ t('bound') }}</small>
      <template v-else>
        <label>{{ t('channelList') }}
          <Select floating :aria-label="t('channelList')" :model-value="validChannel?.key" :disabled="locked"
            :options="channels.map(c => ({ label: c.name + ' · ' + c.key, value:c.key }))"
            @update:model-value="selectChannel(String($event))" />
        </label>
        <small v-if="parameters.channel && !validChannel" class="warn">{{ t('changed') }}</small>
        <label :title="t('waitHelp')">{{ t('waiting') }}
          <input type="number" min="0" max="60000" :value="parameters.wait_ms ?? 0" :disabled="locked"
            @change="number('wait_ms', $event, 60000)" />
        </label>
        <label v-if="binding.action.action === 'read'">{{ t('sample') }}
          <input type="number" min="0" :max="sampleLimit" :value="parameters.sample_ms ?? 0"
            :disabled="locked || !validChannel" @change="number('sample_ms', $event, sampleLimit)" />
          <small v-if="validChannel" :class="{warn: Number(parameters.sample_ms) > sampleLimit}">{{ t('ttl') }} · {{ sampleLimit }}</small>
        </label>
      </template>
    </template>
    <template v-else>
      <div class="modes">
        <button v-for="mode in [false, true]" :key="String(mode)" type="button" :aria-pressed="shared === mode"
          :disabled="locked || !!draft" @click="chooseMode(mode)">{{ t(mode ? 'shared' : 'independent') }}</button>
        <Button v-if="shared && !draft" size="sm" icon-only :aria-label="t('refresh')" :title="t('refresh')"
          :loading="editor.loading.value" @click="editor.load(true)"><RefreshCw :size="14" /></Button>
      </div>
      <template v-if="draft">
        <fieldset class="scroll" :disabled="locked">
          <label v-if="!shared && owners.length > 1">{{ t('own') }}
            <Select v-model="draft.owner" floating :options="owners" :aria-label="t('own')" />
          </label>
          <DeviceForm :shared="shared" :draft="draft.row" :profiles="[profile]" />
          <small v-if="draft.row.revision" class="warn">{{ t('impact') }}</small>
        </fieldset>
        <div class="footer">
          <Button size="sm" :disabled="busy" @click="cancel">{{ t('cancel') }}</Button>
          <Button size="sm" variant="primary" :disabled="locked" :loading="busy" @click="save">
            {{ t(shared ? 'save' : 'apply') }}
          </Button>
        </div>
      </template>
      <template v-else>
        <template v-if="shared">
          <input v-if="choices.length > 6" v-model="search" type="search" :aria-label="t('filter')" :placeholder="t('filter')" />
          <Select v-if="choices.length" floating :aria-label="t('notset')" :model-value="selected?.device_id"
            :disabled="locked" :placeholder="t('notset')" :options="filtered" @update:model-value="bind(String($event))" />
          <small v-if="!selected && parameters.device_id" class="warn">{{ t('missing') }}</small>
          <Button v-if="choosing" size="sm" :disabled="locked" @click="cancel">{{ t('cancel') }}</Button>
          <Button size="sm" :disabled="locked" @click="edit()"><Plus :size="14" />{{ t('create') }}</Button>
        </template>
        <template v-if="details">
          <div class="summary">
            <b :title="details.name || profile.schema.title">{{ details.name || profile.schema.title }}</b>
            <small v-if="selected" :class="state">{{ t(state) }} · v{{ selected.revision }}</small>
          </div>
          <div class="scroll">
            <div v-for="(value,key) in details.connection" :key="key" class="summary">
              <small>{{ profile.schema.connection.properties[key]?.title || key }}</small><span>{{ value }}</span>
            </div>
            <details v-if="selected?.runtime_ids.length">
              <summary>{{ t('users') }} · {{ selected.runtime_ids.length }}</summary>
              <small>{{ selected.status.connection_id }}</small>
              <small v-for="id in selected.runtime_ids" :key="id">{{ id }}</small>
              <small>{{ t('inUse') }}</small>
            </details>
            <details v-if="staticReferenceCount > 0">
              <summary>{{ t('staticRefs') }} · {{ staticReferenceCount }}</summary>
              <small v-for="id in selected?.references?.draft_application_ids" :key="'d-' + id">draft: {{ id }}</small>
              <small v-for="id in selected?.references?.stopped_runtime_ids" :key="'r-' + id">stopped: {{ id }}</small>
              <small v-for="id in selected?.references?.version_ids" :key="'v-' + id">version: {{ id }}</small>
            </details>
            <small v-if="selected?.status.reason" class="warn">{{ t(reason(selected.status.reason)) }}</small>
            <details v-for="channel in details.channels" :key="channel.key">
              <summary>{{ channel.name }} · {{ channel.key }} · {{ channel.actions.map(a => t(a)).join(' / ') }}</summary>
              <div v-for="(value,key) in channel.parameters" :key="key" class="summary">
                <small>{{ profile.schema.channel.properties[key]?.title || key }}</small><span>{{ value }}</span>
              </div>
              <small>{{ t('ttl') }} · {{ channel.freshness_ms }} {{ channel.unit }}</small>
              <small v-if="selected?.status.samples?.[channel.key]">{{ t('sequence') }} {{ selected.status.samples[channel.key][0] }} · {{ new Date(selected.status.samples[channel.key][1] * 1000).toLocaleString() }}</small>
              <small v-if="channel.applications.length">{{ channel.applications.join(', ') }}</small>
            </details>
          </div>
        </template>
        <div v-if="!shared || selected" class="footer">
          <Button v-if="shared && selected" size="sm" variant="secondary" :disabled="locked" @click="unbindNode">
            {{ t('unbind') }}
          </Button>
          <template v-if="!shared || (selected && !selected.runtime_ids.length)">
            <Button v-if="selected" size="sm" :disabled="locked" :variant="confirm ? 'danger' : 'secondary'" @click="remove">
              {{ t(confirm ? 'confirm' : 'clear') }}
            </Button>
            <Button size="sm" :disabled="locked" @click="edit(details)">{{ t(shared ? 'edit' : 'configure') }}</Button>
          </template>
        </div>
      </template>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { Cable, ChevronRight, Plus, RefreshCw } from '@lucide/vue'
import { useI18n } from 'vue-i18n'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { getErrorMessage } from '@/shared/api/error'
import DeviceForm from './DeviceForm.vue'
import { deviceMessages } from './messages'
import { entryMessages } from './entry-messages'
import {
  bindingKey, bindingUpdate, checkDevice, deleteDevice, deviceDraft, eligibleChannels, newChannel, saveDevice, type Device,
} from './devices'

const props = defineProps<{ nodeId: string; disabled: boolean; compact?: boolean }>()
const editor = inject(bindingKey)!
const { t } = useI18n({ useScope:'local', messages:Object.fromEntries(
  Object.entries(deviceMessages).map(([lang, values]) => [lang, { ...values, own: entryMessages[lang as keyof typeof entryMessages].own }]),
) })
const binding = computed(() => editor.binding(props.nodeId))
const parameters = computed(() => binding.value?.node.parameters ?? {})
const profile = computed(() => editor.data.value?.drivers.find(row => row.driver === binding.value?.driver && row.schema))
const owners = computed(() => binding.value?.owners ?? [])
const error = ref(''), confirm = ref(false)
const busy = computed(() => !!binding.value && editor.saving.has(binding.value.node))
const locked = computed(() => busy.value || props.disabled || !editor.writable())
const search = ref('')
const choosing = computed(() => !!binding.value && editor.choosing.has(binding.value.node))
const draft = computed(() => binding.value && editor.drafts.get(binding.value.node))
const shared = computed(() => draft.value?.shared ?? (choosing.value || !!parameters.value.device_id))
const choices = computed(() => (editor.data.value?.devices ?? []).filter(row => row.driver === binding.value?.driver))
const filtered = computed(() => choices.value.filter(d =>
  [d.name, d.area, d.device_id, ...Object.values(d.connection)].join(' ').toLowerCase().includes(search.value.trim().toLowerCase()))
  .map(d => ({label:[d.name,d.area,d.device_id].filter(Boolean).join(' · '), value:d.device_id})))
const selected = computed(() => shared.value && choices.value.find(row => row.device_id === parameters.value.device_id) || undefined)
const staticReferenceCount = computed(() => {
  const refs = selected.value?.references
  if (!refs) return 0
  return refs.draft_application_ids.length + refs.stopped_runtime_ids.length + refs.version_ids.length
})
const details = computed(() => shared.value ? selected.value : parameters.value.channels ? deviceDraft(parameters.value) : undefined)
const state = computed(() => !selected.value?.runtime_ids.length ? 'idle' :
  !selected.value.status.available ? 'offline' : selected.value.status.busy ? 'busy' : 'online')
const resource = computed(() => {
  const row = binding.value?.resource
  return row?.device_id ? choices.value.find(item => item.device_id === row.device_id) :
    row?.driver === binding.value?.driver ? deviceDraft(row) : undefined
})
const channels = computed(() => binding.value?.action && resource.value
  ? eligibleChannels(resource.value, binding.value, editor.application()) : [])
const validChannel = computed(() => channels.value.find(c => c.key === parameters.value.channel))
const sampleLimit = computed(() => Math.min(60000, validChannel.value?.freshness_ms || 0))
const summary = computed(() => {
  if (binding.value && editor.pending(binding.value.node)) return t('pending')
  if (binding.value?.action) return validChannel.value?.name || (parameters.value.channel ? t('changed') : t('chooseChannel'))
  const row = details.value
  if (row?.channels?.length) return [row.name || t('independent'), t('channels') + ' · ' + row.channels.length].join(' · ')
  return parameters.value.device_id ? t('missing') : t('configure')
})
watch(() => binding.value?.node.parameters, () => { confirm.value = false; error.value = ''})
void editor.load()

function reason(code: string) {
  return code === 'close_unconfirmed' ? 'unconfirmed' : code === 'owner_unavailable' ? 'losing' : 'offline'
}
function chooseMode(value: boolean) {
  if (!binding.value || locked.value) return
  if (value && !parameters.value.device_id) editor.choosing.add(binding.value.node)
  else editor.choosing.delete(binding.value.node)
  confirm.value = false
  error.value = ''
  if (!value && parameters.value.device_id) edit()
}
function edit(row?: Device) {
  if (locked.value || !binding.value || !profile.value) return
  const value = deviceDraft(row ?? {
    driver: binding.value.driver, device_id: shared.value ? 'device-' + crypto.randomUUID().slice(0, 8) : '',
  })
  if (!value.channels.length) value.channels.push(newChannel(profile.value, 1))
  const owner = owners.value.find(g => g.value === parameters.value.owner_group)?.value || owners.value[0]?.value
  editor.resume?.()
  editor.drafts.set(binding.value.node, {row: value, shared: shared.value, owner})
  error.value = ''
  confirm.value = false
}
function cancel() {
  editor.resume?.()
  if (binding.value) editor.drafts.delete(binding.value.node)
  if (binding.value) editor.choosing.delete(binding.value.node)
  error.value = ''
  confirm.value = false
}
function bind(key: string) {
  const row = choices.value.find(d => d.device_id === key)
  if (locked.value || !row) return
  editor.apply(props.nodeId, bindingUpdate(row, true))
  cancel()
}
function unbindNode() {
  if (locked.value || !binding.value) return
  editor.apply(props.nodeId, { device_id: undefined })
  cancel()
}
async function remove() {
  if (!confirm.value) { confirm.value = true; return }
  const chosen = selected.value
  const node = binding.value?.node
  if (!chosen || locked.value || !node) return
  editor.saving.add(node)
  try {
    await deleteDevice(editor.project(), chosen)
    if (editor.binding(props.nodeId)?.node === node && node.parameters.device_id === chosen.device_id) {
      editor.apply(props.nodeId, {device_id:undefined})
      cancel()
    }
    await editor.load(true)
  } catch (e) { error.value = getErrorMessage(e) }
  finally { editor.saving.delete(node) }
}
async function save() {
  const current = draft.value
  const node = binding.value?.node
  if (!node || locked.value || !current) return
  const row = deviceDraft(current.row)
  const valid = (key: string) => /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$/.test(key)
  if ((current.shared && (!valid(row.device_id) || !row.name)) || !row.channels.length ||
    new Set(row.channels.map(c => c.key)).size !== row.channels.length ||
    row.channels.some(c => !valid(c.key) || !c.name || !c.actions.length || !Number.isInteger(c.freshness_ms) ||
      c.freshness_ms < 0 || c.actions.includes('latest') && !c.freshness_ms)) {
    error.value = t('invalid')
    return
  }
  editor.saving.add(node)
  error.value = ''
  try {
    if (current.shared) await saveDevice(editor.project(), row)
    else await checkDevice(editor.project(), row)
    if (editor.binding(props.nodeId)?.node === node && editor.drafts.get(node) === current && editor.writable()) {
      editor.apply(props.nodeId, { ...bindingUpdate(row, current.shared), owner_group: current.shared ? undefined : current.owner })
      editor.resume?.()
      editor.drafts.delete(node)
      editor.choosing.delete(node)
    }
    if (current.shared) await editor.load(true)
  } catch (e) { error.value = getErrorMessage(e) }
  finally { editor.saving.delete(node) }
}

function selectChannel(channel: string) {
  if (locked.value || !channels.value.some(c => c.key === channel)) return
  const read = binding.value?.action?.action === 'read'
  const point = channels.value.find(c => c.key === channel)!
  const reset = read && Number(parameters.value.sample_ms) > point.freshness_ms
  editor.apply(props.nodeId, {channel, ...(reset ? {sample_ms:0} : {})})
}
function number(key: 'wait_ms' | 'sample_ms', event: Event, limit: number) {
  const input = event.target as HTMLInputElement
  if (locked.value || !Number.isInteger(input.valueAsNumber) || input.valueAsNumber < 0 || input.valueAsNumber > limit) {
    input.value = String(parameters.value[key] ?? 0)
    error.value = t('invalidWait')
    return
  }
  editor.apply(props.nodeId, {[key]: input.valueAsNumber})
  error.value = ''
}
</script>

<style scoped>
.device-node-summary {display:flex;align-items:center;gap:6px;font:inherit;height:32px;max-width:100%;width:100%;padding:0 8px;border:1px solid var(--am-border);border-radius:6px;background:var(--am-surface);color:inherit;cursor:pointer}
.device-node-summary span {flex:1;overflow:hidden;text-overflow:ellipsis;text-align:left;white-space:nowrap}
.device-node-summary:hover {border-color:var(--am-brand-primary);color:var(--am-brand-primary)}
.device-node, .scroll, .device-node label {display:grid; grid-template-columns:minmax(0,1fr);min-width:0;gap:7px}
.device-node {font-size:13px;cursor:default;user-select:text}
.device-node :deep(input:not([type=checkbox])) {height:32px;border:1px solid var(--am-border);background:var(--am-surface);color:inherit;min-width:0;width:100%;padding:0 8px;border-radius:6px;font:inherit}
.device-node :deep(input[type=checkbox]) {width:15px;height:15px;padding:0;margin:0;cursor:pointer}
.device-node :deep(input:focus) {outline:2px solid var(--am-focus-ring);border-color:var(--am-brand-primary)}
.modes,.summary,.footer {display:flex;align-items:center;gap:6px;min-width:0}
.modes button[aria-pressed] {flex:1;border:1px solid var(--am-border);color:inherit;background:var(--am-surface);font:inherit;min-height:30px;border-radius:6px;cursor:pointer}
.modes button[aria-pressed=true] {border-color:var(--am-brand-primary);color:var(--am-brand-primary);background:var(--am-action-soft)}
.scroll {max-height:clamp(164px, calc(100vh - var(--workflow-toolbar-bottom, 104px) - 328px), 680px);overflow-y:auto;overscroll-behavior:contain;align-content:start;width:100%;padding:3px 5px 3px 2px;border:0;margin:0}
.summary {justify-content:space-between}
.summary b, .summary span {overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.device-node small {font-size:12px;color:var(--am-text-muted);white-space:normal;display:block;overflow-wrap:anywhere}
small.online {color:var(--am-brand-primary)}
small.offline,small.warn {color:var(--am-danger)}
details {min-width:0;border-top:1px solid var(--am-border);padding-top:6px;overflow-wrap:anywhere}
summary {cursor:pointer}
.footer {justify-content:flex-end;flex-wrap:wrap}
</style>
