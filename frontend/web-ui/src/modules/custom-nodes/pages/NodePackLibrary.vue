<template>
  <section :class="diagnostics ? 'node-diagnostics-workbench' : 'node-pack-workbench'" class="paged-workbench__region">
    <div class="pack-tools">
      <SearchField v-model="query" :aria-label="searchLabel" :placeholder="searchLabel" />
      <SelectField :model-value="filter" :options="filters" :aria-label="t('customNodes.fields.loadStatus')" @update:model-value="filter = String($event)" />
      <span class="muted-note">{{ t('customNodes.managed.generation') }} {{ status.generation }}</span>
    </div>
    <InlineError :message="extensionError || error" />
    <div class="resource-table paginated-table" :class="diagnostics ? 'node-diagnostics-workbench__table' : 'node-pack-workbench__table'">
      <table>
        <thead><tr>
          <th>{{ t('customNodes.columns.pack') }}</th>
          <th v-for="part in parts" :key="part">{{ t('customNodes.managed.' + part) }}</th>
          <th>{{ t(diagnostics ? 'customNodes.columns.issue' : 'customNodes.fields.loadStatus') }}</th>
          <th>{{ t('customNodes.ui.actions') }}</th>
        </tr></thead>
        <tbody>
          <tr v-for="row in page" :key="row.id" :data-pack-id="row.id" :class="{ 'is-selected': selected === row.id }">
            <td>
              <button class="resource-table__row-action" type="button" @click="selected = row.id"><strong>{{ row.name }}</strong></button>
              <small>{{ row.pack.publisher_id }} · {{ row.id }}</small>
            </td>
            <td v-for="part in parts" :key="part">
              <div class="part">
                <span>{{ row.pack[part].version || '—' }}</span>
                <StatusBadge v-if="row.pack[part].version" :tone="row.pack[part].enabled ? 'success' : 'neutral'">
                  {{ t(row.pack[part].enabled ? 'customNodes.ui.enabled' : 'customNodes.status.disabled') }}
                </StatusBadge>
              </div>
            </td>
            <td>
              <StatusBadge :tone="row.state === 'failed' ? 'danger' : row.waiting ? 'warning' : row.active ? 'success' : 'neutral'">{{ row.label }}</StatusBadge>
              <small v-if="diagnostics">{{ row.errors.join(' · ') }}</small>
            </td>
            <td><div class="node-pack-row-actions">
              <Button size="sm" variant="ghost" class="ui-button--row-view" @click="selected = row.id">{{ t('customNodes.ui.view') }}</Button>
              <Button v-if="row.retry" size="sm" data-testid="pack-retry" :disabled="!!retrying || stale" @click="retry(row.id)">{{ t('customNodes.managed.retry') }}</Button>
            </div></td>
          </tr>
          <tr v-if="!page.length" class="node-diagnostics-empty-row"><td colspan="5">
            <div class="node-diagnostics-empty">
              <span v-if="clean" class="node-diagnostics-empty__icon"><CircleCheck :size="26" /></span>
              <strong>{{ t(stale || (diagnostics && extensionError) ? 'customNodes.ui.loadFailed' : clean ? 'customNodes.messages.noIssuesTitle'
                : narrowed ? 'customNodes.ui.noMatches' : 'customNodes.ui.noPacks') }}</strong>
              <Button v-if="stale || (diagnostics && extensionError)" @click="emit('refresh')">{{ t('customNodes.ui.retry') }}</Button>
              <Button v-else-if="narrowed" @click="query = ''; filter = 'all'">{{ t('customNodes.actions.clearFilters') }}</Button>
            </div>
          </td></tr>
        </tbody>
        <tfoot v-if="clean"><tr><td colspan="5">{{ t('customNodes.messages.zeroIssues') }}</td></tr></tfoot>
      </table>
    </div>
    <PaginationControls v-if="page.length" :offset="offset" :limit="limit" :item-count="page.length" :total-count="filtered.length"
      @update:limit="limit = $event; offset = 0" @go="offset = $event" @previous="offset -= limit" @next="offset += limit" />

    <SideDrawer plain :open="!!current" :title="current?.name ?? t('customNodes.ui.packDetail')" :close-label="t('common.close')"
      panel-class="node-management-drawer" @close="selected = null">
      <div v-if="current" class="pack-info">
        <p>{{ current.pack.publisher_id }} / {{ current.id }} · {{ current.label }}</p>
        <InlineError :message="error || current.otherErrors.join(' · ')" />
        <NodePackDependencyIssues :issues="relatedIssues" />
        <div class="actions">
          <Button v-for="action in actions" :key="action" :data-testid="'pack-action-' + action" size="sm"
            :variant="action === 'uninstall' ? 'danger' : 'secondary'" :disabled="!writable"
            @click="emit('change', { action, node_pack_id: current.id })">{{ t(labelKey(action)) }}</Button>
          <Button v-if="current.active" size="sm" variant="ghost" @click="emit('nodes', current.id)">{{ t('customNodes.ui.viewNodes') }}</Button>
        </div>
        <div v-for="part in parts" :key="part" class="pack-part">
          <h3>{{ t('customNodes.managed.' + part) }} · {{ current.pack[part].version ?? t('customNodes.ui.missingDependency') }}</h3>
          <template v-if="current.pack[part].version">
            <p>{{ t(current.pack[part].enabled ? 'customNodes.ui.enabled' : 'customNodes.status.disabled') }}
              <template v-if="part === 'ui' && current.pack.ui.enabled">
                · {{ t('customNodes.managed.' + (current.pack.bound ? 'paired' : 'waiting')) }}
                <template v-if="current.runtime"> · {{ t('customNodes.managed.' + current.runtime.state) }} · {{ Math.round(current.runtime.elapsedMs) }} ms</template>
              </template>
            </p>
            <p>{{ t('customNodes.managed.history') }} · {{ Object.keys(current.pack[part].versions).join(', ') }}</p>
            <small>SHA-256 · {{ artifact(current.pack[part])?.digest }}</small>
          </template>
          <template v-if="part === 'ui' && current.pack.ui.version">
            <p class="muted-note">{{ t('customNodes.managed.requirements') }}</p>
            <details v-if="current.runtime?.timings">
              <summary>{{ t('customNodes.ui.technical') }}</summary>
              <p v-for="(duration, stage) in current.runtime.timings" :key="stage">{{ stage }} · {{ duration }} ms</p>
            </details>
            <Button v-if="current.retry" size="sm" :loading="!!retrying" :disabled="stale" @click="retry(current.id)">{{ t('customNodes.managed.retry') }}</Button>
          </template>
          <template v-if="part === 'backend'">
            <div class="part">{{ t('customNodes.ui.requires') }}
              <Button v-for="id in artifact(current.pack.backend)?.dependencies" :key="id" size="sm" variant="ghost"
                :disabled="!status.packages[id]" @click="selected = id">{{ id }} · {{ status.packages[id]?.backend?.version ?? t('customNodes.status.missing') }}</Button>
              <span v-if="!artifact(current.pack.backend)?.dependencies.length">—</span>
            </div>
            <div class="part">{{ t('customNodes.ui.requiredBy') }}
              <Button v-for="row in dependents" :key="row.id" size="sm" variant="ghost" @click="selected = row.id">{{ row.name }}</Button>
              <span v-if="!dependents.length">—</span>
            </div>
            <details v-if="manifest"><summary>{{ t('customNodes.detail.nodePackManifest') }}</summary><pre>{{ JSON.stringify(manifest, null, 2) }}</pre></details>
          </template>
        </div>
        <h3>{{ t('customNodes.ui.versions') }} · {{ t('customNodes.ui.downloadZip') }}</h3>
        <div v-for="[id, release] in releases" :key="id" class="pack-part">
          <div class="part">
            <strong>{{ id }}</strong>
            <span v-for="part in parts" :key="part">{{ t('customNodes.managed.' + part) }} {{ release.versions[part] ?? '—' }}</span>
            <Button v-if="release.installed_parts.length" size="sm" :disabled="!!downloadRequest || stale" @click="downloadVersion(current.id, id)">
              <Download :size="14" />{{ t('customNodes.ui.downloadZip') }}
            </Button>
            <span v-else>{{ t('customNodes.managed.removed') }}</span>
          </div>
          <small>{{ formatSystemDateTime(release.installed_at) }} · {{ release.installed_by }}</small>
          <small>ZIP SHA-256 · {{ release.archive_sha256 }}</small>
        </div>
      </div>
      <template #footer><Button @click="selected = null">{{ t('common.close') }}</Button></template>
    </SideDrawer>
  </section>
</template>

<script setup lang="ts">
import { CircleCheck, Download } from '@lucide/vue'
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { extensionCatalog, extensionError, extensionStatus, retryExtension } from '@/platform/extensions/runtime'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import type { WorkflowNodePackManifest } from '@/workflows/workflow-editor/types'
import { labelKey, parts, selectable } from '../services/node-pack-change'
import { getNodePackZip, type ChangeIntent, type NodePackAction, type NodePackStatusResponse, type Selection } from '../services/node-pack-status.service'
import NodePackDependencyIssues from './NodePackDependencyIssues.vue'

const props = defineProps<{
  status: NodePackStatusResponse
  names: Record<string, string>
  manifests: WorkflowNodePackManifest[]
  writable: boolean
  stale: boolean
  diagnostics: boolean
}>()
const selected = defineModel<string | null>('selected')
const emit = defineEmits<{ issues: [number]; nodes: [string]; change: [ChangeIntent]; refresh: [] }>()
const { t } = useI18n()
const feedback = useFeedbackStore()
const error = ref('')
const retrying = ref('')
const query = ref('')
const filter = ref('all')
const limit = ref(20)
const offset = ref(0)
const searchLabel = computed(() => t(props.diagnostics ? 'customNodes.ui.searchIssues' : 'customNodes.ui.searchPacks'))
const filters = computed(() => [
  { label: t('customNodes.filterOptions.all'), value: 'all' },
  { label: t('customNodes.managed.error'), value: 'failed' },
  { label: t('customNodes.managed.waiting'), value: 'waiting' },
  ...(!props.diagnostics ? [
    { label: t('customNodes.ui.enabled'), value: 'active' },
    { label: t('customNodes.status.disabled'), value: 'disabled' },
    { label: t('customNodes.managed.removed'), value: 'removed' },
  ] : []),
])
function artifact(side: Selection) {
  return side.version ? side.versions[side.version] : undefined
}
const rows = computed(() => Object.entries(props.status.packages).map(([id, pack]) => {
  const unavailable = props.status.unavailable.includes(id)
  const active = pack.backend.enabled && !unavailable
  const reason = props.status.ui_error_codes?.[id]
  const waiting = pack.ui.enabled && !pack.bound && !unavailable && (
    reason === 'backend_unavailable' || reason === 'backend_mismatch' || (!reason && !props.status.ui_errors[id]))
  const matched = active && pack.ui.enabled && pack.bound
  const extension = extensionCatalog.value?.extensions[id]
  const runtime = matched && extension && extension.ui_digest === artifact(pack.ui)?.digest
    && extension.backend_digest === artifact(pack.backend)?.digest ? extensionStatus.value[id] : undefined
  const failed = runtime?.state === 'error' || runtime?.state === 'blocked'
  const causes = props.status.dependency_issues?.filter(item => item.node_pack_id === id) ?? []
  const otherErrors = [
    !causes.length && (props.status.backend_errors[id] || (unavailable && t('customNodes.managed.backend_unavailable'))),
    props.status.ui_errors[id],
    failed && (runtime.message || t('customNodes.managed.' + runtime.state)),
    matched && !extension && extensionError.value,
  ].filter((value): value is string => typeof value === 'string' && !!value)
  const errors = [...causes.map(item => [
    t('customNodes.dependencies.' + item.code), item.provider, item.dependency,
  ].filter(Boolean).join(' · ')), ...otherErrors]
  const state = unavailable || props.status.backend_errors[id] ? 'failed' : waiting ? 'waiting' : errors.length ? 'failed'
    : active ? 'active' : pack.backend.version || pack.ui.version ? 'disabled' : 'removed'
  const key = state === 'failed' ? 'managed.error' : waiting ? 'managed.waiting' : matched && !extension ? 'ui.unknown'
    : matched ? 'managed.' + (runtime?.state || 'idle')
    : active ? 'status.available' : state === 'disabled' ? 'status.disabled' : 'managed.removed'
  return {
    id, pack, name: Object.hasOwn(props.names, id) ? props.names[id] : id, state, errors, otherErrors, causes, waiting, runtime, active,
    label: t('customNodes.' + key), retry: matched && !!errors.length,
  }
}))
const issues = computed(() => rows.value.filter(row => row.errors.length || row.waiting))
watch(issues, value => emit('issues', value.length), { immediate: true })
const narrowed = computed(() => !!query.value.trim() || filter.value !== 'all')
const clean = computed(() => props.diagnostics && !issues.value.length && !extensionError.value && !props.stale && !narrowed.value)
const filtered = computed(() => (props.diagnostics ? issues.value : rows.value).filter(row =>
  (filter.value === 'all' || filter.value === row.state)
  && [row.name, row.id, row.pack.publisher_id, row.pack.backend.version, row.pack.ui.version, ...row.errors].join(' ').toLowerCase().includes(query.value.trim().toLowerCase())))
const page = computed(() => filtered.value.slice(offset.value, offset.value + limit.value))
watch(() => props.diagnostics, () => { filter.value = 'all'; query.value = ''; offset.value = 0 })
watch([query, filter], () => { offset.value = 0 })
watch(filtered, value => { if (offset.value >= value.length) offset.value = 0 })
const current = computed(() => rows.value.find(row => row.id === selected.value))
const relatedIssues = computed(() => {
  // 详情仅展开选中包的上游故障，循环和共享提供包都只显示一次。
  const index = new Map(rows.value.map(row => [row.id, row.causes]))
  const ids = new Set(selected.value ? [selected.value] : [])
  for (const id of ids) {
    for (const issue of index.get(id) ?? []) {
      if (issue.dependency && ['pack_unavailable', 'pack_cycle'].includes(issue.code)) ids.add(issue.dependency)
    }
  }
  return [...ids].flatMap(id => index.get(id) ?? [])
})
const releases = computed(() => Object.entries(current.value?.pack.releases ?? {}).sort(([, a], [, b]) => b.installed_at.localeCompare(a.installed_at)))
const manifest = computed(() => props.manifests.find(item => (item.node_pack_id ?? item.id) === selected.value))
const dependents = computed(() => rows.value.filter(row => selected.value && artifact(row.pack.backend)?.dependencies.includes(selected.value)))
const actions = computed(() => (['enable', 'disable', 'upgrade', 'rollback', 'uninstall'] as NodePackAction[]).filter(action =>
  parts.some(part => action === 'upgrade' ? !!current.value?.pack[part].version : selectable(part, action, current.value?.pack))))

async function retry(id: string) {
  if (retrying.value) return
  retrying.value = id
  error.value = ''
  try {
    if (!await retryExtension(id)) error.value = extensionError.value || extensionStatus.value[id]?.message || t('customNodes.status.failed')
  }
  catch (cause) { error.value = cause instanceof Error ? cause.message : t('customNodes.status.failed') }
  finally { retrying.value = '' }
}

const downloadRequest = shallowRef<AbortController>()
onBeforeUnmount(() => downloadRequest.value?.abort())
watch(selected, () => { downloadRequest.value?.abort(); error.value = '' })
async function downloadVersion(packId: string, version: string): Promise<void> {
  if (props.stale || downloadRequest.value) return
  const controller = new AbortController()
  downloadRequest.value = controller
  const notice = feedback.info(t('customNodes.ui.preparingZip'))
  error.value = ''
  try {
    const blob = await getNodePackZip(packId, version, controller.signal)
    if (controller.signal.aborted || props.stale) return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${packId}-${version}`.replace(/[^a-zA-Z0-9._+\-]/g, '_') + '.zip'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (cause) {
    if (!controller.signal.aborted) error.value = cause instanceof Error ? cause.message : t('customNodes.ui.downloadFailed')
  } finally {
    feedback.dismiss(notice)
    downloadRequest.value = undefined
  }
}
</script>

<style scoped>
.pack-tools, .part, .actions, .node-pack-row-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.pack-tools { margin-bottom: 14px; }
.pack-tools > :first-child { flex: 1 1 200px; max-width: 330px; }
.pack-tools > span { margin-inline-start: auto; }
.pack-info, .pack-part { display: grid; gap: 12px; overflow-wrap: anywhere; }
.pack-info :is(p,h3) { margin: 0; }
.pack-info summary { cursor: pointer; }
.pack-info pre { white-space: pre-wrap; }
.pack-part { border-top: 1px solid var(--am-border); padding-block: 12px; }
small { display: block; color: var(--am-text-muted); overflow-wrap: anywhere; }
td { overflow-wrap: anywhere; }
table { min-width: 760px; }
.node-diagnostics-workbench__table--empty .node-diagnostics-empty-row:hover {
  background: transparent;
}
.node-diagnostics-empty-row > td {
  height: clamp(180px, 48dvh, 480px);
  vertical-align: middle;
}
.node-diagnostics-empty {
  display: grid;
  justify-items: center;
  gap: 8px;
  text-align: center;
}
.node-diagnostics-empty__icon {
  display: grid;
  place-items: center;
  width: 52px;
  height: 52px;
  margin-bottom: 4px;
  border-radius: 50%;
  background: var(--am-success-surface);
  color: var(--am-success-icon);
}
.node-diagnostics-empty strong {
  color: var(--am-text-strong);
  font-size: 16px;
  font-weight: 600;
}
.node-diagnostics-empty small,
.node-diagnostics-workbench__table tfoot td {
  color: var(--am-text-muted);
  font-size: 13px;
}
.node-diagnostics-workbench__table tfoot td {
  border-top: 1px solid var(--am-border);
}
</style>
