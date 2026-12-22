<template>
  <section v-if="issues.length" class="pack-causes" :aria-label="t(prefix + 'title')">
    <article v-for="[key, group] in groups" :key="key" :role="group.head.blocking ? 'alert' : undefined">
      <header>
        <strong>{{ group.head.node_pack_id }}</strong>
        <span>{{ group.head.version }}</span>
        <StatusBadge v-if="group.head.blocking === false" tone="warning">{{ t(prefix + 'beforeEnable') }}</StatusBadge>
        <StatusBadge v-else tone="danger">{{ t(group.head.blocking ? 'customNodes.managed.blocked' : 'customNodes.managed.error') }}</StatusBadge>
      </header>
      <div v-for="[action, items] in group.actions" :key="action" class="pack-causes__section">
        <div v-for="(item, index) in items" :key="index" class="pack-causes__row">
          <span>{{ te(prefix + item.code) ? t(prefix + item.code) : t(prefix + 'title') }}</span>
          <code v-if="item.dependency">{{ item.provider ? item.provider + ' / ' : '' }}{{ subject(item) }}</code>
          <div v-if="item.required || item.actual" class="pack-causes__versions">
            <span v-if="item.required">{{ t(prefix + 'required') }} <b>{{ item.required }}</b></span>
            <span v-if="item.actual">{{ t(prefix + 'actual') }} <b>{{ item.actual }}</b></span>
          </div>
        </div>
        <p>{{ t(prefix + action) }}</p>
      </div>
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import type { DependencyIssue } from '../services/node-pack-status.service'

const props = defineProps<{ issues: DependencyIssue[] }>()
const { t, te } = useI18n()
const prefix = 'customNodes.dependencies.'
const actions: Record<string, string> = {
  pack_missing: 'install', pack_disabled: 'enable', pack_version: 'switchVersion',
  pack_cycle: 'breakCycle', pack_unavailable: 'resolveProvider',
  python_missing: 'repairPython', python_version: 'repairPython', python_module: 'repairPython',
  python_provider: 'repairProvider', python_imports: 'fixImports', host_version: 'matchHost',
  algorithm_version: 'matchContract', algorithm_missing: 'matchContract', payload_missing: 'matchContract',
  backend_integrity: 'restoreFiles',
}
const groups = computed(() => {
  // 同一版本下按处理方法归组，保留各依赖的要求与实际值。
  const result = new Map<string, { head: DependencyIssue; actions: Map<string, DependencyIssue[]> }>()
  for (const item of props.issues) {
    const key = JSON.stringify([item.node_pack_id, item.version, item.blocking])
    const group = result.get(key) ?? { head: item, actions: new Map<string, DependencyIssue[]>() }
    const action = actions[item.code] ?? 'checkFiles'
    const rows = group.actions.get(action) ?? []
    rows.push(item)
    group.actions.set(action, rows)
    result.set(key, group)
  }
  return result
})
function subject(item: DependencyIssue) {
  if (item.code === 'host_version' && item.dependency && te(prefix + item.dependency)) return t(prefix + item.dependency)
  return item.dependency
}
</script>

<style scoped>
.pack-causes { display: grid; gap: 10px; min-width: 0; }
.pack-causes article {
  min-width: 0;
  border: 1px solid var(--am-border);
  background: var(--am-surface);
  border-radius: 8px;
  overflow-wrap: anywhere;
  font-size: 13px;
  line-height: 1.5;
}
.pack-causes header, .pack-causes__row, .pack-causes__versions {
  display: flex; align-items: center; flex-wrap: wrap; gap: 4px 10px;
}
.pack-causes header { padding: 9px 14px; color: var(--am-text-muted); }
.pack-causes header strong { font-size: 14px; color: var(--am-text-strong); }
.pack-causes header .status-badge { margin-inline-start: auto; }
.pack-causes__section { display: grid; gap: 8px; padding: 10px 14px; border-top: 1px solid var(--am-border); }
.pack-causes code {
  padding: 1px 6px; border-radius: 4px; font: inherit; font-weight: 500;
  color: var(--am-code-text); background: var(--am-code-surface); white-space: normal;
}
.pack-causes__versions { margin-inline-start: auto; color: var(--am-text-muted); font-variant-numeric: tabular-nums; }
.pack-causes__versions b { font-weight: 550; color: var(--am-text-strong); }
.pack-causes p { margin: 0; color: var(--am-text-muted); }
@media (max-width: 540px) {
  .pack-causes__versions { flex-basis: 100%; }
}
</style>
