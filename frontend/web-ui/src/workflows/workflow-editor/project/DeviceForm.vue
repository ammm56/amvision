<template>
  <section class="device-form">
    <div v-if="shared" class="pair">
      <label>{{ t('title') }} *<input v-model.trim="draft.name" maxlength="128" /></label>
      <label>{{ t('area') }}<input v-model.trim="draft.area" maxlength="128" /></label>
      <label>{{ t('key') }} *<input v-model.trim="draft.device_id" :disabled="!!draft.revision" maxlength="96" /></label>
    </div>
    <template v-if="profile?.schema">
      <h4>{{ t('connection') }}<small>{{ profile.schema.title }}</small></h4>
      <DeviceFields :values="draft.connection" :schema="profile.schema.connection" @update="draft.connection = $event" />
      <h4>{{ t('channels') }} · {{ draft.channels.length }}
        <Button size="sm" :disabled="draft.channels.length >= 512" @click="append"><Plus :size="14" />{{ t('add') }}</Button>
      </h4>
      <div v-for="(item, index) in draft.channels" :key="index" class="point">
        <button type="button" class="toggle" :aria-expanded="expanded === index" @click="expanded = expanded === index ? -1 : index">
          <ChevronRight :size="15" :class="{ open: expanded === index }" />
          <strong :title="item.name">{{ item.name || item.key }}</strong>
          <small>{{ item.actions.map(action => t(action)).join(' · ') }}</small>
        </button>
        <section v-if="expanded === index" class="expanded">
          <div class="pair">
            <label>{{ t('name') }} *<input v-model.trim="item.name" maxlength="96" /></label>
            <label>{{ t('key') }} *<input v-model.trim="item.key" maxlength="96" /></label>
          </div>
          <div class="actions"><span>{{ t('access') }}</span>
            <label v-for="action in Object.keys(profile.operations)" :key="action">
              <input v-model="item.actions" type="checkbox" :value="action" />{{ t(action) }}
            </label>
          </div>
          <component :is="Object.keys(profile.schema.channel.properties).length > 6 ? 'details' : 'div'">
            <summary v-if="Object.keys(profile.schema.channel.properties).length > 6">{{ t('settings') }}</summary>
            <DeviceFields :values="item.parameters" :schema="profile.schema.channel" @update="item.parameters = $event" />
          </component>
          <div class="pair">
            <label>{{ t('unit') }}<input v-model.trim="item.unit" maxlength="32" /></label>
            <label>{{ t('ttl') }}<input v-model.number="item.freshness_ms" type="number" min="0" max="86400000" /></label>
          </div>
          <details v-if="shared"><summary>{{ t('permissions') }}</summary><label>{{ t('permission') }}
            <input :value="item.applications.join(', ')" @change="item.applications = ($event.target as HTMLInputElement).value.split(/[,，\s]+/).filter(Boolean)" />
          </label></details>
          <Button size="sm" :disabled="draft.channels.length === 1" @click="draft.channels.splice(index, 1); expanded = -1">{{ t('remove') }}</Button>
        </section>
      </div>
    </template>
    <p v-else>{{ t('unavailable') }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ChevronRight, Plus } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import DeviceFields from './DeviceFields.vue'
import { newChannel, type Device, type Driver } from './devices'
import { deviceMessages } from './messages'

const { t } = useI18n({ useScope:'local', messages:deviceMessages })
const props = defineProps<{ draft: Device; shared: boolean; profiles: Driver[] }>()
const profile = computed(() => props.profiles.find(row => row.driver === props.draft.driver))
const expanded = ref(0)

function append() {
  if (!profile.value) return
  const rows = props.draft.channels
  let next = rows.length + 1
  while (rows.some(row => row.key === 'ch' + next)) next++
  expanded.value = rows.length
  rows.push(newChannel(profile.value, next))
}
</script>

<style scoped>
.device-form,.expanded,label {display:grid;min-width:0;gap:12px}
.device-form label {gap:5px}
.device-form {container-type:inline-size}
@container (max-width: 250px) {
  .device-form .pair {grid-template-columns:minmax(0,1fr)}
}
.device-form > .pair label:nth-child(3){grid-column:1/-1}
.expanded :deep(.fields) {grid-template-columns:repeat(auto-fit,minmax(min(114px,100%),1fr))}
.pair {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
h4,.toggle,.actions,.actions label {display:flex;align-items:center;gap:8px;margin:0;min-width:0}
h4 {padding-top:14px;border-top:1px solid var(--am-border);justify-content:space-between}
.actions {flex-wrap:wrap;gap:12px}
.actions label {gap:4px;cursor:pointer}
small {color:var(--am-text-muted);font-weight:400}
.point {border-radius:7px;border:1px solid var(--am-border);min-width:0}
.toggle {width:100%;padding:10px 12px;cursor:pointer;border:0;background:transparent;color:inherit;font:inherit}
.toggle strong {overflow:hidden;white-space:nowrap;text-overflow:ellipsis;flex:1;text-align:left}
.toggle svg.open {transform:rotate(90deg)}
.expanded {padding:4px 12px 12px}
summary {cursor:pointer;margin-bottom:8px}
</style>
