<template>
  <section :class="diagnostics ? 'node-diagnostics-workbench' : 'node-pack-workbench'" class="paged-workbench__region">
    <div class="pack-tools">
      <SearchField v-model="query" :aria-label="searchLabel" :placeholder="searchLabel" />
      <SelectField :model-value="filter" :options="filters" :aria-label="t('customNodes.fields.loadStatus')" @update:model-value="filter = String($event)" />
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
              <button class="resource-table__row-action" type="button" :title="row.name" @click="selected = row.id"><strong>{{ row.name }}</strong></button>
            </td>
            <td v-for="part in parts" :key="part">
              <div class="part">
                <StatusBadge v-if="row.pack[part].version" tone="neutral">{{ row.pack[part].version }}</StatusBadge><span v-else>—</span>
                <StatusBadge v-if="row.pack[part].version" :tone="row.pack[part].enabled ? 'success' : 'neutral'">
                  {{ t(row.pack[part].enabled ? 'customNodes.ui.enabled' : 'customNodes.status.disabled') }}
                </StatusBadge>
              </div>
            </td>
            <td>
              <StatusBadge :tone="row.tone">{{ row.label }}</StatusBadge>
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
      </table>
    </div>
    <PaginationControls v-if="page.length" :offset="offset" :limit="limit" :item-count="page.length" :total-count="filtered.length"
      @update:limit="limit = $event; offset = 0" @go="offset = $event" @previous="offset -= limit" @next="offset += limit" />

    <SideDrawer plain :open="!!current" :title="current?.name ?? t('customNodes.ui.packDetail')" :close-label="t('common.close')"
      panel-class="node-management-drawer" @close="selected = null">
      <template #header-leading><Package :size="20" aria-hidden="true" /></template>
      <div v-if="current" :key="current.id" class="pack-info">
        <div class="pack-summary">
          <div>
            <div class="part">
              <StatusBadge :tone="current.tone" with-dot>{{ current.label }}</StatusBadge>
            </div>

          </div>
          <Button v-if="current.active" size="sm" @click="emit('nodes', current.id)">
            <Blocks :size="14" />{{ t('customNodes.ui.viewNodes') }}
            <span v-if="nodeCount">{{ nodeCount }}</span>
          </Button>
        </div>
        <InlineError :message="error || current.otherErrors.join(' · ')" />
        <NodePackDependencyIssues :issues="relatedIssues" />
        <section>
          <h3>{{ t('customNodes.ui.currentVersion') }}</h3>
          <div class="pack-components">
            <div v-for="part in installedParts" :key="part" class="pack-component">
              <div class="part">
                <component :is="part === 'backend' ? Cpu : PanelsTopLeft" :size="16" aria-hidden="true" />
                {{ t('customNodes.managed.' + part) }}
              </div>
              <strong>{{ current.pack[part].version }}</strong>
              <small v-if="part === 'ui' && current.pack.ui.enabled">
                {{ t('customNodes.managed.' + (current.pack.bound ? 'paired' : 'waiting')) }}
                <template v-if="current.runtime?.elapsedMs"> · {{ Math.round(current.runtime.elapsedMs) }} ms</template>
              </small>
              <StatusBadge :tone="current.pack[part].enabled ? 'success' : 'neutral'">
                {{ t(current.pack[part].enabled ? 'customNodes.ui.enabled' : 'customNodes.status.disabled') }}
              </StatusBadge>
            </div>
          </div>
          <Button v-if="current.retry" class="pack-retry" size="sm" :loading="!!retrying" :disabled="stale" @click="retry(current.id)">{{ t('customNodes.managed.retry') }}</Button>
        </section>
        <section v-if="dependencies.length || dependents.length">
          <h3>{{ t('customNodes.ui.dependencies') }}</h3>
          <div v-if="dependencies.length" class="part">
            <span class="muted-note">{{ t('customNodes.ui.requires') }}</span>
            <Button v-for="id in dependencies" :key="id" size="sm" variant="ghost"
              :disabled="!status.packages[id]" @click="selected = id">{{ id }} · {{ status.packages[id]?.backend.version ?? t('customNodes.status.missing') }}</Button>
          </div>
          <div v-if="dependents.length" class="part">
            <span class="muted-note">{{ t('customNodes.ui.requiredBy') }}</span>
            <Button v-for="row in dependents" :key="row.id" size="sm" variant="ghost" @click="selected = row.id">{{ row.name }}</Button>
          </div>
        </section>
        <section v-if="releases.length">
          <h3>{{ t('customNodes.managed.archives') }} <span>{{ releases.length }}</span></h3>
          <div v-for="[id, release] in releases" :key="id" class="pack-release">
            <div>
              <div class="part">
                <span v-for="part in release.installed_parts" :key="part" class="release-version">
                  {{ t('customNodes.managed.' + part) }} {{ release.versions[part] }}
                  <CircleCheck v-if="artifact(current.pack[part])?.archive_sha256 === release.archive_sha256"
                    :size="14" role="img" :aria-label="t('customNodes.ui.currentVersion')" />
                </span>
              </div>
              <small :title="id">{{ formatSystemDateTime(release.installed_at) }}<template v-if="!Object.values(release.versions).includes(id)"> · {{ shortReleaseId(id) }}</template></small>
            </div>
            <Button size="sm" :aria-label="t('customNodes.ui.downloadZip') + ' · ' + shortReleaseId(id)" :disabled="!!downloadRequest || stale" @click="downloadVersion(current.id, id)">
              <Download :size="14" />{{ t('customNodes.ui.downloadZip') }}
            </Button>
          </div>
        </section>
        <div class="pack-details">
          <details>
            <summary>{{ t('customNodes.ui.technical') }}<ChevronDown :size="16" /></summary>
            <div class="pack-facts">
              <span>{{ t('customNodes.managed.generation') }}</span><span>{{ status.generation }}</span>
              <span>{{ t('customNodes.managed.publisher') }}</span><strong>{{ current.pack.publisher_id }}</strong>
              <span>{{ t('customNodes.columns.pack') }} ID</span><code>{{ current.id }}</code>
              <template v-for="part in installedParts" :key="part">
                <span>{{ t('customNodes.managed.' + part) }} · SHA-256</span>
                <ChecksumButton :value="artifact(current.pack[part])?.digest" :label="t('customNodes.managed.' + part) + ' · SHA-256'" />
              </template>
              <template v-for="[id, release] in releases" :key="id">
                <span :title="id + ' · ' + release.installed_by">{{ shortReleaseId(id) }} · ZIP SHA-256</span>
                <ChecksumButton :value="release.archive_sha256" :label="shortReleaseId(id) + ' · ZIP SHA-256'" />
              </template>
            </div>
            <div v-if="current.pack.ui.version">
              <small>{{ t('customNodes.managed.requirements') }}</small>
              <small v-for="(duration, stage) in current.runtime?.timings" :key="stage">{{ stage }} · {{ duration }} ms</small>
            </div>
          </details>
          <details v-if="manifest">
            <summary>{{ t('customNodes.detail.nodePackManifest') }}<ChevronDown :size="16" /></summary>
            <pre>{{ JSON.stringify(manifest, null, 2) }}</pre>
          </details>
        </div>
      </div>
      <template #footer>
        <div v-if="current" class="actions">
          <Button v-for="action in actions" :key="action" :data-testid="'pack-action-' + action" size="sm"
            :class="{ 'pack-uninstall': action === 'uninstall' }" :variant="action === 'uninstall' ? 'danger' : 'secondary'" :disabled="!writable"
            @click="emit('change', { action, node_pack_id: current.id })">{{ t(labelKey(action)) }}</Button>
        </div>
      </template>
    </SideDrawer>
  </section>
</template>

<script setup lang="ts">
import { Blocks, ChevronDown, CircleCheck, Cpu, Download, Package, PanelsTopLeft } from '@lucide/vue'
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
import ChecksumButton from '@/shared/ui/components/ChecksumButton.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import type { WorkflowNodePackManifest } from '@/workflows/workflow-editor/types'
import { labelKey, parts, selectable } from '../services/node-pack-change'
import { getNodePackZip, type ChangeIntent, type NodePackAction, type NodePackStatusResponse, type Selection } from '../services/node-pack-status.service'
import NodePackDependencyIssues from './NodePackDependencyIssues.vue'

const props = defineProps<{
  status: NodePackStatusResponse
  names: Record<string, string>
  manifests: WorkflowNodePackManifest[]
  nodeCount: number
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
  ] : []),
])
function shortReleaseId(id: string) {
  return id.length > 28 ? id.slice(0, 16) + '…' + id.slice(-8) : id
}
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
    : active ? 'active' : 'disabled'
  const key = state === 'failed' ? 'managed.error' : waiting ? 'managed.waiting' : matched && !extension ? 'ui.unknown'
    : matched ? 'managed.' + (runtime?.state || 'idle')
    : active ? 'status.available' : 'status.disabled'
  return {
    tone: ({ failed: 'danger', waiting: 'warning', active: 'success', disabled: 'neutral' } as const)[state],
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
const installedParts = computed(() => parts.filter(part => current.value?.pack[part].version))
const dependencies = computed(() => current.value ? artifact(current.value.pack.backend)?.dependencies ?? [] : [])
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
const releases = computed(() => Object.entries(current.value?.pack.releases ?? {})
  .filter(([, release]) => release.installed_parts.length)
  .sort(([, a], [, b]) => b.installed_at.localeCompare(a.installed_at)))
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
.pack-info { display: grid; grid-template-columns: minmax(0, 1fr); gap: 22px; overflow-wrap: anywhere; }
.pack-summary, .pack-release, .pack-info summary { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.pack-summary > div, .pack-release > div { min-width: 0; }
.pack-summary > button, .pack-release > button { flex-shrink: 0; }
.pack-summary small, .pack-release small { margin-top: 5px; }
.pack-info h3 { margin: 0 0 10px; color: var(--am-text-strong); font-size: 15px; }
.pack-info h3 span { margin-left: 4px; font-weight: 400; color: var(--am-text-muted); font-size: 13px; }
.pack-components, .pack-details { border: 1px solid var(--am-border); border-radius: 8px; overflow: hidden; }
.pack-component { display: grid; grid-template-columns: 1fr 1fr 1fr auto; align-items: center; gap: 8px; padding: 12px; }
.pack-component > :last-child { grid-column: 4; }
.pack-component svg, .pack-info summary svg { color: var(--am-text-muted); }
.pack-component + .pack-component, .pack-release + .pack-release, .pack-details details + details { border-top: 1px solid var(--am-border); }
.pack-retry { margin-top: 8px; }
.pack-release { padding-block: 10px; }
.release-version { display: inline-flex; align-items: center; gap: 5px; font-weight: 600; }
.release-version svg { color: var(--am-brand-primary); flex: none; }
.pack-release:last-child { padding-bottom: 0; }
.pack-info summary { list-style: none; padding: 11px 12px; cursor: pointer; font-weight: 500; }
.pack-info summary:hover { background: var(--am-hover-surface); }
.pack-info details[open] > summary { background: var(--am-surface-soft); }
.pack-info details[open] > summary svg { transform: rotate(180deg); }
.pack-info details > :not(summary) { margin: 12px; font-size: 13px; }
.pack-facts { display: grid; grid-template-columns: minmax(104px, 40%) minmax(0, 1fr); align-items: center; justify-items: start; gap: 8px 12px; }
.pack-facts > span { color: var(--am-text-muted); }
.resource-table__row-action, .resource-table__row-action strong { display: block; max-width: 100%; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; text-align: start; }
.pack-info pre { white-space: pre-wrap; max-height: 260px; overflow: auto; }
.actions { width: 100%; }
.pack-uninstall { margin-inline-start: auto; }
:global(.side-drawer.node-management-drawer .side-drawer__heading h2) { overflow-wrap: anywhere; }
small { display: block; color: var(--am-text-muted); overflow-wrap: anywhere; }
td { overflow-wrap: anywhere; }
table { min-width: 0; table-layout: fixed; }
th:first-child { width: 32%; }
th:nth-child(2), th:nth-child(3) { width: 19%; }
th:last-child { width: 12%; }
.node-diagnostics-empty-row:hover {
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
</style>
