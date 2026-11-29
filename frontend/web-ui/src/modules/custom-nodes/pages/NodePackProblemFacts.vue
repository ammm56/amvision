<template>
  <dl v-if="facts.length" class="pack-problem-facts">
    <div v-for="(fact, index) in facts" :key="index">
      <dt>{{ fact.label }}</dt>
      <dd>{{ fact.value }}</dd>
    </div>
  </dl>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

const props = defineProps<{ details: Record<string, unknown>; packNames: Record<string, string> }>()
const { t } = useI18n()
const facts = computed(() => {
  const details = props.details
  const items: { label: string; value: string }[] = []
  const labels: Record<string, string> = { api: 'API', runtime: 'Python', operatingSystems: 'OS', architectures: 'CPU', pythonDistributions: 'Python' }
  if (typeof details.node_type_id === 'string') {
    items.push({ label: t('customNodes.fields.nodeTypeId'), value: details.node_type_id })
  }
  if (Array.isArray(details.source_node_pack_ids)) {
    for (const id of details.source_node_pack_ids) {
      if (id !== null && typeof id !== 'string') continue
      items.push({ label: t('customNodes.ui.problemSource'), value: id === null ? t('customNodes.sourceOptions.core') : packName(id) })
    }
  }
  if (typeof details.dependency_node_pack_id === 'string') {
    items.push(
      { label: t('customNodes.fields.dependencies'), value: packName(details.dependency_node_pack_id) },
      { label: t('customNodes.ui.selectedRange'), value: format(details.dependency_version_range) },
      { label: t('customNodes.ui.installedVersion'), value: format(details.installed_version ?? details.dependency_version) },
    )
    const state = details.dependency_state
    if (state || state === null) {
      const key = state === null ? 'missingDependency' : state === 'disabled' ? 'dependencyDisabled'
        : state === 'loaded' ? 'dependencyVersionMismatch' : 'dependencyUnavailable'
      items.push({ label: t('customNodes.columns.status'), value: t('customNodes.ui.' + key) })
    }
  }
  if (details.reason === 'version_content_mismatch') {
    items.push(
      { label: t('customNodes.ui.targetVersion'), value: format(details.version) },
      { label: t('customNodes.ui.currentVersion'), value: format(details.current_version) },
    )
  }
  if (Array.isArray(details.incompatibilities)) {
    for (const item of details.incompatibilities) {
      if (!item || typeof item !== 'object' || typeof item.field !== 'string') continue
      const label = String(item.distribution ?? labels[item.field] ?? item.field)
      items.push({
        label,
        value: t('customNodes.ui.conditionMismatch', { required: format(item.required), actual: format(item.actual) }),
      })
    }
  }
  return items
})

function packName(id: string): string { return props.packNames[id] ?? id }
function format(value: unknown): string {
  if (Array.isArray(value)) return value.join(', ')
  return value == null || value === '' ? '—' : String(value)
}
</script>

<style scoped>
.pack-problem-facts { margin: 0; border: 1px solid var(--am-border); border-radius: 8px; }
.pack-problem-facts > div { display: grid; grid-template-columns: minmax(7rem, 1fr) minmax(0, 2fr); gap: 8px; padding: 8px 12px; }
.pack-problem-facts > div + div { border-top: 1px solid var(--am-border); }
.pack-problem-facts dt { color: var(--am-text-muted); }
.pack-problem-facts dd { margin: 0; overflow-wrap: anywhere; }
</style>
