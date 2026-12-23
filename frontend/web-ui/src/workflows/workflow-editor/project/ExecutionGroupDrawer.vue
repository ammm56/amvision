<template>
  <SideDrawer open plain size="compact" :title="t('edit')" :close-label="t('close')" @close="emit('close')">
    <div class="entry-editor">
      <section>
        <strong>{{ node.parameters.display_name || node.node_id }}</strong>
        <small>{{ node.node_id }} · {{ t('scope') }} {{ scope }}</small>
      </section>
      <section>
        <div class="bar">
          <label for="workflow-entry-group">{{ t('group') }}</label>
          <Button size="sm" @click="create"><Plus :size="14" />{{ t('newGroup') }}</Button>
        </div>
        <Select id="workflow-entry-group" v-model="id" floating :aria-label="t('group')" :options="options" />
        <template v-if="selected">
          <label>{{ t('name') }}<input v-model.trim="selected.name" maxlength="120" :aria-label="t('name')" /></label>
          <small v-if="!valid">{{ t('unnamed') }}</small>
          <label class="check"><input v-model="selected.required" type="checkbox" />{{ t('required') }}</label>
          <label v-if="standalone" class="check"><input v-model="independent" type="checkbox" />{{ t('isolate') }}</label>
          <small>{{ t('hint') }}</small>
        </template>
      </section>
      <section>
        <strong>{{ t('affected') }} · {{ affected.length }}</strong>
        <span v-for="n in affected" :key="n.node_id">{{ n.parameters.display_name || n.node_id }} · {{ n.node_id }}</span>
      </section>
      <div v-for="item in empty" :key="item.group_id" class="bar">
        <span>{{ item.name || item.group_id }}</span>
        <Button size="sm" @click="groups = groups.filter(other => other.group_id !== item.group_id)">{{ t('clear') }}</Button>
      </div>
    </div>
    <template #footer>
      <Button @click="emit('close')">{{ t('close') }}</Button>
      <Button variant="primary" :disabled="!valid" @click="apply">{{ t('save') }}</Button>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Plus } from '@lucide/vue'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import type { WorkflowGraphNode } from '../types'
import { defaultGroup, groupOf, type ExecutionGroup } from './entries'
import { entryMessages } from './entry-messages'

const props = defineProps<{ node: WorkflowGraphNode; nodes: WorkflowGraphNode[]; groups: ExecutionGroup[]; scope: number }>()
const emit = defineEmits<{ apply: [values: ExecutionGroup[], id: string, independent: boolean]; close: [] }>()
const { t } = useI18n({ useScope: 'local', messages: entryMessages })
const id = ref(groupOf(props.node))
const independent = ref(props.node.parameters.allow_when_degraded === true)
const standalone = !['core.event.start', 'core.event.stop'].includes(props.node.node_type_id)
const groups = ref(props.groups.map(g => ({ ...g, name: g.name || t('defaultGroup') })))
const options = computed(() => groups.value.map(g => ({ value: g.group_id, label: g.name || g.group_id })))
const entries = computed(() => props.nodes.filter(n => n.node_type_id.startsWith('core.event.')))
const assignment = (n: WorkflowGraphNode) => n.node_id === props.node.node_id ? id.value : groupOf(n)
const affected = computed(() => entries.value.filter(n => assignment(n) === id.value))
const selected = computed(() => groups.value.find(g => g.group_id === id.value))
const valid = computed(() => selected.value && groups.value.every(g => Boolean(g.name.trim()))
  && new Set(groups.value.map(g => g.name.trim())).size === groups.value.length)
const empty = computed(() => groups.value.filter(g => g.group_id !== defaultGroup && !entries.value.some(n => assignment(n) === g.group_id)
  && !props.nodes.some(n => n.parameters.owner_group === g.group_id)))
function create() {
  const group_id = 'group-' + crypto.randomUUID()
  groups.value.push({ group_id, name: t('group') + ' ' + (groups.value.length + 1), required: true })
  id.value = group_id
}
function apply() {
  if (valid.value) emit('apply', groups.value.map(g => ({...g})), id.value, standalone && independent.value)
}
</script>

<style scoped>
.entry-editor, section, label { display: grid; gap: 10px; min-width: 0; overflow-wrap: anywhere; }
.entry-editor { gap: 18px; font-size: 14px; }
section + section { padding-top: 16px; border-top: 1px solid var(--am-border); }
.bar, .check { display: flex; align-items: center; gap: 8px; }
.bar { justify-content: space-between; }
small { font-size: 12px; color: var(--am-text-muted); }
</style>
