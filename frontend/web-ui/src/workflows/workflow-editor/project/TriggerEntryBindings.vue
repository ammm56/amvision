<template>
  <section class="workflow-graph-inspector-card entry-bindings">
    <strong>{{ t('triggerSources.title') }}</strong>
    <span v-if="failed">{{ t('triggerSources.wizard.runtimesFailed') }}</span>
    <span v-else-if="!loading && !runtimeId">{{ t('triggerSources.wizard.noRuntime') }}</span>
    <SelectField v-if="options.length" v-model="runtimeId" :options="options"
      :aria-label="t('triggerSources.wizard.runtime')" />
    <div v-for="source in sources" :key="source.trigger_source_id" class="entry-binding">
      <span :title="source.display_name">{{ source.display_name }}</span>
      <Button v-if="writable && !source.enabled && source.observed_state === 'stopped'
        && source.desired_state === 'stopped' && source.protocol_available !== false
        && (source.trigger_kind !== 'plc-register' || !!source.transport_config.read_node_id)
        && wizardProtocols.some(kind => kind === source.trigger_kind)"
        variant="ghost" size="sm" @click="editId = source.trigger_source_id">{{ t('triggerSources.configuration.edit') }}</Button>
    </div>
    <Button v-if="failed" size="sm" @click="reload++">{{ t('common.refresh') }}</Button>
    <template v-else-if="runtimeId && writable">
      <Button v-if="!protocol || wizardProtocols.some(kind => kind === protocol)" size="sm"
        :disabled="loading" @click="editId = ''">{{ t('triggerSources.wizard.title') }}</Button>
      <span v-else>{{ t('triggerSources.wizard.noProtocols') }} · {{ protocol }}</span>
    </template>
    <SideDrawer :open="editId !== null" :title="t('triggerSources.title')" :close-label="t('common.close')"
      panel-class="graph-trigger-panel" @close="wizard?.leave()">
      <Wizard v-if="editId !== null" ref="wizard" :application-id="applicationId" :runtime-id="runtimeId"
        :bound-entry="{ id: entryId, protocol, readers }" :edit-id="editId" @cancel="close" @created="close" @view-source="close" />
    </SideDrawer>
  </section>
</template>
<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import { listAllWorkflowTriggerSourcesForRuntime, type WorkflowTriggerSource } from '@/modules/integrations/services/trigger-source.service'
import { wizardProtocols } from '@/modules/integrations/trigger-create-draft'
import { listWorkflowAppRuntimes } from '../services/workflow-runtime.service'

const Wizard = defineAsyncComponent(() => import('@/modules/integrations/pages/TriggerSourceCreatePage.vue'))
const props = defineProps<{ projectId: string; applicationId: string; entryId: string; protocol: string; readers: string[] }>()
const { t } = useI18n()
const session = useSessionStore()
const writable = computed(() => session.hasScopes(['workflows:write']))
const options = ref<{ value: string; label: string }[]>([])
const runtimeId = ref('')
const sources = ref<WorkflowTriggerSource[]>([])
const wizard = ref<{ leave(): Promise<void> }>()
const editId = ref<string | null>(null)
const reload = ref(0)
const loading = ref(false)
const failed = ref(false)

function close() {
  editId.value = null
  reload.value++
}

// 每次只取一个实例的绑定。切换节点、实例或项目时丢弃旧响应。
watch([runtimeId, reload], async (_, __, onCleanup) => {
  const { projectId, applicationId, entryId } = props
  if (!projectId || !applicationId) return
  let stale = false
  onCleanup(() => { stale = true })
  loading.value = true
  failed.value = false
  sources.value = []
  try {
    if (!options.value.length) {
      const items = []
      let offset = 0
      while (!stale) {
        const page = await listWorkflowAppRuntimes({ projectId, applicationId, offset })
        if (stale) return
        items.push(...page.items.map(r => ({ value: r.workflow_runtime_id, label: r.display_name })))
        const { hasMore, nextOffset } = page.pagination
        if (!hasMore || nextOffset === null || nextOffset <= offset) break
        offset = nextOffset
      }
      options.value = items
      runtimeId.value = items[0]?.value ?? ''
      return
    }
    const id = runtimeId.value
    const all = await listAllWorkflowTriggerSourcesForRuntime(projectId, id)
    if (!stale) sources.value = all.filter(s => s.project_id === projectId && s.workflow_runtime_id === id && s.entry_id === entryId)
  } catch {
    if (!stale) failed.value = true
  } finally {
    if (!stale) loading.value = false
  }
}, { immediate: true })
</script>
<style scoped>
.entry-bindings { display: grid; gap: 8px; grid-template-columns: minmax(0, 1fr); font-size: 13px; }
.entry-binding { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.entry-binding span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
:global(.side-drawer.graph-trigger-panel) { width: min(900px, 100vw); }
:global(.graph-trigger-panel .trigger-wizard) { height: 100%; }
</style>
