<template>
  <section class="pack-impact">
    <h3>{{ t('customNodes.ui.changeImpact') }}</h3>
    <p v-if="impact.blocked" class="pack-impact__warning" role="alert">{{ t('customNodes.ui.runtimeBlocked') }}</p>
    <p v-if="impact.blocker" class="pack-impact__warning" role="alert">{{ impact.blocker.message }}</p>
    <NodePackProblemFacts v-if="impact.blocker" :details="impact.blocker.details" :pack-names="packNames" />
    <dl class="pack-impact__summary">
      <div v-for="group in groups" :key="group.id">
        <dt>{{ group.label }}</dt>
        <dd>{{ group.count }}</dd>
      </div>
    </dl>
    <section v-if="impact.runtimes.length">
      <h4>{{ t('customNodes.ui.relatedRuntimes') }}</h4>
      <ul>
        <li v-for="runtime in impact.runtimes" :key="runtime.runtime_id">
          <RouterLink :to="{ path: '/workflows/apps/' + encodeURIComponent(runtime.application_id), query: { runtime_id: runtime.runtime_id } }">{{ runtime.name }}</RouterLink>
          <StatusBadge :tone="runtime.state === 'running' ? 'success' : 'neutral'">{{ runtimeState(runtime.state) }}</StatusBadge>
        </li>
      </ul>
    </section>
    <details v-if="impact.published.length || impact.drafts.length || affected.length" class="pack-impact__details">
      <summary>{{ t('customNodes.ui.references') }}<ChevronDown :size="15" aria-hidden="true" /></summary>
      <div>
        <section v-if="affected.length">
          <h4>{{ t('customNodes.ui.affectedPacks') }}</h4>
          <ul><li v-for="id in affected" :key="id">{{ packNames[id] ?? id }}</li></ul>
        </section>
        <section v-if="impact.published.length">
          <h4>{{ t('customNodes.ui.publishedApps') }}</h4>
          <ul><li v-for="app in impact.published" :key="app.project_id + app.application_id + app.version">{{ app.name || app.application_id }} · {{ app.version }}</li></ul>
        </section>
        <section v-if="impact.drafts.length">
          <h4>{{ t('customNodes.ui.draftApps') }}</h4>
          <ul><li v-for="app in impact.drafts" :key="app.project_id + app.application_id">{{ app.name }}</li></ul>
        </section>
      </div>
    </details>
  </section>
</template>

<script setup lang="ts">
import { ChevronDown } from '@lucide/vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink } from 'vue-router'

import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import type { NodePackImpact } from '../services/node-pack-status.service'
import NodePackProblemFacts from './NodePackProblemFacts.vue'

const props = defineProps<{ impact: NodePackImpact; packNames: Record<string, string>; targetId?: string }>()
const { t, te } = useI18n()
const affected = computed(() => props.impact.affected_pack_ids.filter((id) => id !== props.targetId))
const groups = computed(() => [
  { id: 'published', label: t('customNodes.ui.publishedApps'), count: props.impact.published.length },
  { id: 'drafts', label: t('customNodes.ui.draftApps'), count: props.impact.drafts.length },
  { id: 'runtimes', label: t('customNodes.ui.relatedRuntimes'), count: props.impact.runtimes.length },
])

function runtimeState(state: string): string {
  const key = 'startupPage.states.' + state
  return te(key) ? t(key) : state === 'unknown' ? t('customNodes.ui.unknown') : state
}
</script>

<style scoped>
.pack-impact, .pack-impact__details > div { display: grid; gap: 12px; }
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
.pack-impact__warning { padding: 10px 12px; border: 1px solid var(--am-warning-border); border-radius: 8px; color: var(--am-warning-text); background: var(--am-warning-surface); }
.pack-impact ul { list-style: none; padding: 0; }
.pack-impact li { display: flex; gap: 8px 12px; justify-content: space-between; align-items: center; flex-wrap: wrap; padding: 8px 0; border-bottom: 1px solid var(--am-border); overflow-wrap: anywhere; }
.pack-impact__details { border: 1px solid var(--am-border); border-radius: 8px; }
.pack-impact__details summary { list-style: none; cursor: pointer; display: flex; justify-content: space-between; align-items: center; padding: 10px 12px; }
.pack-impact__details[open] summary svg { transform: rotate(180deg); }
.pack-impact__details > div { padding: 0 12px 12px; }
</style>
