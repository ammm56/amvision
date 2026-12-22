<template>
  <section class="pack-impact">
    <NodePackDependencyIssues :issues="preview.dependency_issues ?? []" />
    <p v-if="impact.blocked" class="pack-impact__warning" role="alert">
      <StatusBadge tone="danger">{{ t('customNodes.managed.blocked') }}</StatusBadge>
      <span>{{ t('customNodes.ui.runtimeBlocked') }}</span>
    </p>
    <p v-for="(blocker, index) in blockers" :key="'blocker' + index" class="pack-impact__warning" role="alert">
      <StatusBadge tone="danger">{{ t('customNodes.managed.blocked') }}</StatusBadge>
      <span>{{ describe(blocker) }}</span>
    </p>
    <p v-for="(warning, index) in preview.warnings" :key="'warning' + index" class="pack-impact__warning">
      <StatusBadge tone="warning">{{ t('customNodes.ui.warning') }}</StatusBadge>
      <span>{{ describe(warning) }}</span>
    </p>
    <h3 v-if="impact.services?.length || hasReferences">{{ t('customNodes.ui.changeImpact') }}</h3>
    <section v-if="impact.services?.length">
      <h4>{{ t('customNodes.managed.services') }}</h4>
      <ul><li v-for="service in impact.services" :key="service.instance_id">
        {{ service.project_id }} · {{ service.name }} · {{ service.service_id }}
        <span v-if="service.state">{{ t('customNodes.managed.' + service.state) }}</span>
      </li></ul>
    </section>
    <dl v-if="hasReferences" class="pack-impact__summary">
      <div v-for="group in groups" :key="group.id">
        <dt>{{ group.label }}</dt>
        <dd>{{ group.count }}</dd>
      </div>
    </dl>
    <section v-if="impact.runtimes?.length">
      <h4>{{ t('customNodes.ui.relatedRuntimes') }}</h4>
      <ul>
        <li v-for="runtime in impact.runtimes" :key="runtime.runtime_id">
          <span>{{ runtime.project_id }} · {{ runtime.name }}</span>
          <span v-if="runtime.release === 'busy_or_unconfirmed'">{{ t('customNodes.managed.unconfirmed') }}</span>
          <StatusBadge :tone="runtime.state === 'running' ? 'success' : 'neutral'">{{ runtimeState(runtime.state) }}</StatusBadge>
        </li>
      </ul>
    </section>
    <details v-if="impact.published?.length || impact.drafts?.length || affected.length" class="pack-impact__details">
      <summary>{{ t('customNodes.ui.references') }}<ChevronDown :size="15" aria-hidden="true" /></summary>
      <div>
        <section v-if="affected.length">
          <h4>{{ t('customNodes.ui.affectedPacks') }}</h4>
          <ul><li v-for="id in affected" :key="id">{{ id }}</li></ul>
        </section>
        <section v-if="impact.published?.length">
          <h4>{{ t('customNodes.ui.publishedApps') }}</h4>
          <ul><li v-for="app in impact.published" :key="app.project_id + app.application_id + app.version">{{ app.project_id }} · {{ app.name || app.application_id }} · {{ app.version }}</li></ul>
        </section>
        <section v-if="impact.drafts?.length">
          <h4>{{ t('customNodes.ui.draftApps') }}</h4>
          <ul><li v-for="app in impact.drafts" :key="app.project_id + app.application_id">{{ app.project_id }} · {{ app.name }}</li></ul>
        </section>
      </div>
    </details>
  </section>
</template>

<script setup lang="ts">
import { ChevronDown } from '@lucide/vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import type { Blocker, Preview } from '../services/node-pack-status.service'
import NodePackDependencyIssues from './NodePackDependencyIssues.vue'

const props = defineProps<{ preview: Preview }>()
const { t, te } = useI18n()
const impact = computed(() => props.preview.impact)
const affected = computed(() => props.preview.affected_pack_ids.filter(id => id !== props.preview.change.node_pack_id))
const hasReferences = computed(() => impact.value.published?.length || impact.value.drafts?.length || impact.value.runtimes?.length)
const blockers = computed(() => props.preview.blockers.filter(item =>
  typeof item === 'string' || item.reason !== 'backend_unavailable'
  || !props.preview.dependency_issues?.some(issue => issue.blocking && issue.node_pack_id === item.node_pack_id)))
function describe(item: Blocker): string {
  const reason = typeof item === 'string' ? item : item.reason
  const key = 'customNodes.managed.' + reason
  const detail = typeof item === 'string' ? '' : Object.entries(item).filter(([key]) => key !== 'reason').map(([, value]) => String(value)).join(' · ')
  return [te(key) ? t(key) : reason, detail].filter(Boolean).join(' · ')
}
const groups = computed(() => [
  { id: 'published', label: t('customNodes.ui.publishedApps'), count: impact.value.published?.length ?? 0 },
  { id: 'drafts', label: t('customNodes.ui.draftApps'), count: impact.value.drafts?.length ?? 0 },
  { id: 'runtimes', label: t('customNodes.ui.relatedRuntimes'), count: impact.value.runtimes?.length ?? 0 },
])

function runtimeState(state: string): string {
  const key = 'startupPage.states.' + state
  return te(key) ? t(key) : state === 'unknown' ? t('customNodes.ui.unknown') : state
}
</script>

<style scoped>
.pack-impact, .pack-impact__details > div { display: grid; gap: 12px; }
.pack-impact:empty { display: none; }
.pack-impact :is(h3, h4, p, ul, dl, dd) { margin: 0; }
.pack-impact__summary {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  padding: 10px 0;
  border: 1px solid var(--am-border);
  border-radius: 8px;
}
.pack-impact__summary > div { padding: 0 14px; }
.pack-impact__summary > div + div { border-inline-start: 1px solid var(--am-border); }
.pack-impact__summary dt { color: var(--am-text-muted); font-size: 12px; }
.pack-impact__summary dd { font-size: 20px; font-weight: 650; font-variant-numeric: tabular-nums; }
.pack-impact__warning {
  display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 10px; align-items: start;
  padding: 10px 14px; border: 1px solid var(--am-border); border-radius: 8px; background: var(--am-surface);
}
.pack-impact ul { list-style: none; padding: 0; }
.pack-impact li { display: flex; gap: 8px 12px; justify-content: space-between; align-items: center; flex-wrap: wrap; padding: 8px 0; border-bottom: 1px solid var(--am-border); overflow-wrap: anywhere; }
.pack-impact__details { border: 1px solid var(--am-border); border-radius: 8px; }
.pack-impact__details summary { list-style: none; cursor: pointer; display: flex; justify-content: space-between; align-items: center; padding: 10px 12px; }
.pack-impact__details[open] summary svg { transform: rotate(180deg); }
.pack-impact__details > div { padding: 0 12px 12px; }
</style>
