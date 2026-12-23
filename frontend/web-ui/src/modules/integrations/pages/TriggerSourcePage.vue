<template>
  <TriggerSourceCreatePage
    v-if="showCreate"
    :key="editId || 'create'"
    :runtime-id="queryValue('runtime_id')"
    :application-id="queryValue('application_id')"
    :edit-id="editId"
    @cancel="leaveCreate"
    @created="onCreated"
    @view-source="viewCreatedSource"
  />
  <section v-else class="trigger-source-list page-stack paged-workbench" :aria-label="t('triggerSources.title')">
    <header class="trigger-source-list__header">
      <Button :loading="loading" :variant="listStale ? 'primary' : 'secondary'" @click="refresh">
        <RefreshCw :size="16" />{{ listStale ? aftercare('reconnect') : t('common.refresh') }}
      </Button>
      <Button v-if="canWrite" :variant="listStale ? 'secondary' : 'primary'" :disabled="!projectId || listStale" @click="openCreate">
        <Plus :size="16" />{{ label('create') }}
      </Button>
    </header>
    <ListToolbar class="trigger-source-list__toolbar">
      <template #search>
        <SearchField v-model="search" maxlength="200" :aria-label="label('search')" :placeholder="label('search')" />
      </template>
      <label class="trigger-source-list__filter">
        <span>{{ t('triggerSources.fields.kind') }}</span>
        <SelectField v-model="kind" floating :options="kindOptions" :aria-label="t('triggerSources.fields.kind')" />
      </label>
      <label class="trigger-source-list__filter">
        <span>{{ t('triggerSources.fields.state') }}</span>
        <SelectField v-model="state" floating :options="stateOptions" :aria-label="t('triggerSources.fields.state')" />
      </label>
    </ListToolbar>

    <InlineMessage v-if="listStale" tone="warning" :title="aftercare('offline')" :message="listCheckedAt ? aftercare('cachedAt', { time: formatSystemDateTime(listCheckedAt) }) : aftercare('noCache')" />
    <InlineMessage v-else-if="!canWrite" :message="aftercare('readOnly')" />
    <InlineError :message="listStale ? null : errorMessage" />
    <InlineMessage v-if="successMessage" tone="success" :message="successMessage" />

    <PageLoading v-if="loading && !listCheckedAt" />
    <div v-else class="paged-list">
      <ResourceTable v-if="sources.length" class="paginated-table" :label="t('triggerSources.title')" :aria-busy="loading">
        <thead>
          <tr>
            <th scope="col">{{ label('name') }}</th>
            <th scope="col">{{ t('triggerSources.fields.kind') }}</th>
            <th scope="col">{{ t('triggerSources.fields.state') }}</th>
            <th scope="col">{{ t('triggerSources.fields.triggeredAt') }}</th>
            <th scope="col">{{ t('triggerSources.fields.actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="source in sources" :key="source.trigger_source_id" :class="{ 'is-selected': source.trigger_source_id === detail?.trigger_source_id }">
            <td :title="sourceName(source)"><button type="button" class="resource-table__row-action" @click="openDetail(source)"><strong>{{ sourceName(source) }}</strong></button></td>
            <td>{{ kindLabel(source.trigger_kind) }}</td>
            <td>
              <StatusBadge :tone="stateTone(source)" :class="{ 'trigger-source-list__pending': unconfirmed[source.trigger_source_id] }" with-dot>{{ stateLabel(source) }}</StatusBadge>
              <small v-if="isUncertain(source) && recordedState(source)" class="trigger-source-list__previous">
                {{ unconfirmed[source.trigger_source_id] ? label('previousState', { state: recordedState(source) }) : aftercare('lastKnown') }}
              </small>
            </td>
            <td class="trigger-source-list__time">{{ triggerTime(source) }}</td>
            <td>
              <div class="trigger-source-list__row-actions">
                <Button size="sm" variant="ghost" class="ui-button--row-view" @click="openDetail(source)">{{ t('triggerSources.actions.details') }}</Button>
                <template v-if="canWrite">
                  <Button
                    size="sm" variant="ghost" :disabled="Boolean(busy) || stateBlocked(source) || (isStopped(source) && source.protocol_available === false)"
                    :loading="busy?.id === source.trigger_source_id && busy?.action === 'state'"
                    @click="isStopped(source) ? changeState(source, true) : requestDisable(source)"
                  >{{ t(isStopped(source) ? 'triggerSources.actions.enable' : 'triggerSources.actions.disable') }}</Button>
                  <ResourceMenu :label="label('more')" :items="rowActions(source)" @action="handleRowAction(source, $event)" />
                </template>
              </div>
            </td>
          </tr>
        </tbody>
      </ResourceTable>

      <EmptyState
        v-else-if="!errorMessage || loading"
        :title="loading ? label('loading') : hasFilters ? label('noMatches') : t('triggerSources.emptyTitle')"
      >
        <Button v-if="!loading && hasFilters" size="sm" @click="clearFilters">{{ label('clearFilters') }}</Button>
      </EmptyState>

      <PaginationControls
        v-if="sources.length"
        @update:limit="pageSize = $event"
        :offset="pagination.offset" :limit="pagination.limit" :item-count="sources.length"
        :total-count="pagination.totalCount" :has-more="pagination.hasMore" :disabled="loading || listStale"
        @previous="loadList(pagination.offset - pagination.limit)"
        @next="loadList(pagination.nextOffset ?? pagination.offset + pagination.limit)"
        @go="loadList"
      />
    </div>

    <TriggerSourceDetailDrawer
      :source="detail" :health="detailHealth" :checked-at="detailCheckedAt" :tab="detailTab"
      :state-label="detail ? stateLabel(detail) : ''" :state-tone="detail ? stateTone(detail) : 'neutral'"
      :previous-state="detail && isUncertain(detail) ? recordedState(detail) : ''"
      :trigger-time="detail ? triggerTime(detail) : ''" :kind-label="detail ? kindLabel(detail.trigger_kind) : ''"
      :error="detailError" :loading="detailLoading" :can-write="canWrite" :state-blocked="!detail || stateBlocked(detail) || Boolean(busy)"
      :can-enable="detail !== null && isStopped(detail)"
      :can-edit="detail !== null && canEdit(detail)"
      :can-rebind="detail !== null && canRebind(detail)"
      @update:tab="detailTab = $event" @close="closeDetail" @refresh="refreshDetail"
      @edit="detail && openEdit(detail)"
      @rebind="detail && openEdit(detail, true)"
      @change-state="detail && (isStopped(detail) ? changeState(detail, true) : requestDisable(detail))"
    />

    <Teleport to="body">
      <ConfirmDialog
        v-if="canWrite && confirmation"
        :title="confirmation.kind === 'disable' ? label('disableTitle') : deleteBlock ? label('deleteBlocked') : label('deleteTitle')"
        :message="confirmation.kind === 'disable' ? label('disableMessage') : deleteBlock ? label(deleteBlock) : label('deleteMessage')"
        :confirm-label="confirmation.kind === 'disable' ? t('triggerSources.actions.disable') : deleteBlock ? label('viewSource') : t('triggerSources.actions.delete')"
        :cancel-label="deleteBlock ? t('common.close') : t('common.cancel')"
        :confirm-variant="confirmation.kind === 'disable' || deleteBlock ? 'primary' : 'danger'"
        :confirm-disabled="confirmation.kind === 'disable' && stateBlocked(confirmation.source)"
        :busy="busy?.id === confirmation.source.trigger_source_id"
        @cancel="confirmation = null"
        @confirm="confirmAction"
      >
        <dl class="trigger-source-confirmation">
          <dt>{{ label('name') }}</dt><dd>{{ sourceName(confirmation.source) }}</dd>
          <dt>{{ t('triggerSources.fields.state') }}</dt><dd><StatusBadge :tone="stateTone(confirmation.source)" with-dot>{{ stateLabel(confirmation.source) }}</StatusBadge></dd>
        </dl>
      </ConfirmDialog>
    </Teleport>
  </section>
</template>

<script setup lang='ts'>
import { revalidateWorkbenchList } from '@/shared/api/workbench-snapshot'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { refDebounced } from '@vueuse/core'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Plus, RefreshCw, Trash2 } from '@lucide/vue'

import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { ApiError } from '@/shared/api/error'
import type { PaginationMeta } from '@/shared/api/pagination'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ListToolbar from '@/shared/ui/components/ListToolbar.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import TriggerSourceCreatePage from './TriggerSourceCreatePage.vue'
import TriggerSourceDetailDrawer from './TriggerSourceDetailDrawer.vue'
import {
  deleteWorkflowTriggerSource,
  disableWorkflowTriggerSource,
  enableWorkflowTriggerSource,
  getWorkflowTriggerSource,
  getWorkflowTriggerSourceHealth,
  listWorkflowTriggerSources,
  type WorkflowTriggerSource,
  type WorkflowTriggerSourceHealth,
} from '../services/trigger-source.service'
import { wizardProtocols } from '../trigger-create-draft'

type DetailTab = 'overview' | 'configuration' | 'diagnostics'
type Unconfirmed = 'enable' | 'disable' | 'delete'
type DeleteBlock = 'deleteRunning' | 'deleteUncertain'
type SourceState = Pick<WorkflowTriggerSource, 'enabled' | 'desired_state' | 'observed_state'>

const triggerKinds = [
  'zeromq-topic', 'local-shared-memory', 'directory-watch', 'directory-poll',
  'plc-register', 'mqtt-topic', 'webhook', 'http-api', 'io-change', 'sensor-read', 'schedule',
] as const
const observedStates = ['running', 'stopped', 'starting', 'stopping', 'failed']
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const projectStore = useProjectStore()
const sessionStore = useSessionStore()
const projectId = computed(() => projectStore.selectedProjectId)
const canWrite = computed(() => sessionStore.hasScopes(['workflows:write']))
const editId = computed(() => canWrite.value && queryValue('mode') === 'edit' ? queryValue('trigger_source_id') : '')
const showCreate = computed(() => Boolean(editId.value) || (canWrite.value && queryValue('mode') === 'create'))

const search = ref('')
const searchQuery = refDebounced(search, 220)
const kind = ref<string | number | boolean | null>('')
const state = ref<string | number | boolean | null>('')
const pageSize = ref<string | number | boolean | null>(20)
const kindOptions = computed(() => [
  { value: '', label: label('all') },
  ...triggerKinds.map((value) => ({ value, label: kindLabel(value) })),
])
const stateOptions = computed(() => [
  { value: '', label: label('all') },
  ...observedStates.map((value) => ({ value, label: label(value) })),
])

const hasFilters = computed(() => Boolean(searchQuery.value.trim() || kind.value || state.value))
const sources = ref<WorkflowTriggerSource[]>([])
const pagination = ref<PaginationMeta>({ offset: 0, limit: 20, totalCount: 0, hasMore: false, nextOffset: null })
const loading = ref(false)
const listStale = ref(false)
const listCheckedAt = ref<string | null>(null)
const errorMessage = ref<string | null>(null)
const successMessage = ref<string | null>(null)
let listRequest: AbortController | undefined

const detail = ref<WorkflowTriggerSource | null>(null)
const detailHealth = ref<WorkflowTriggerSourceHealth | null>(null)
const detailTab = ref<DetailTab>('overview')
const detailCheckedAt = ref<string | null>(null)
const detailError = ref<string | null>(null)
const detailLoading = ref(false)
let detailRequest: AbortController | undefined
const unconfirmed = ref<Record<string, Unconfirmed | undefined>>({})
const failedChecks = ref<Record<string, boolean>>({})
const busy = ref<{ id: string; action: 'state' | 'check' | 'delete' } | null>(null)
const confirmation = ref<{ kind: 'disable' | 'delete'; source: WorkflowTriggerSource; block?: DeleteBlock } | null>(null)
const rowActions = (source: WorkflowTriggerSource) => [
  ...(canEdit(source) ? [{ id: 'edit', label: t('triggerSources.configuration.edit'), disabled: Boolean(busy.value) }] : []),
  { id: 'diagnostics', label: label('diagnostics') },
  { id: 'delete', label: t('triggerSources.actions.delete'), icon: Trash2, danger: true, disabled: Boolean(busy.value) || listStale.value },
]
const deleteBlock = computed(() => {
  const dialog = confirmation.value
  if (!dialog || dialog.kind !== 'delete') return null
  if (dialog.block) return dialog.block
  if (isUncertain(dialog.source)) return 'deleteUncertain'
  return isStopped(dialog.source) ? null : 'deleteRunning'
})

function label(key: string, values: Record<string, string | number> = {}): string {
  return t(`triggerSources.workspace.${key}`, values)
}

function aftercare(key: string, values: Record<string, string> = {}): string {
  return t(`triggerSources.aftercare.${key}`, values)
}

function kindLabel(value: string): string {
  return triggerKinds.some((type) => type === value) ? label(value) : value
}

function queryValue(name: string): string {
  const value = route.query[name]
  return (Array.isArray(value) ? value[0] : value) ?? ''
}

function sourceName(source: WorkflowTriggerSource): string {
  return source.display_name || source.trigger_source_id
}

function recordedState(source: WorkflowTriggerSource): string {
  if (!observedStates.includes(source.observed_state)) return ''
  return label(source.observed_state === 'stopped' && isStopped(source) ? 'disabled' : source.observed_state)
}

function isStopped(source: SourceState): boolean {
  return !source.enabled && source.desired_state === 'stopped' && source.observed_state === 'stopped'
}

function canEdit(source: WorkflowTriggerSource): boolean {
  return canWrite.value && source.trigger_kind !== 'plc-register' && wizardProtocols.some(kind => kind === source.trigger_kind)
    && isStopped(source) && !stateBlocked(source) && source.protocol_available !== false
    && source.runtime_reference_state !== 'missing' && source.runtime_reference_state !== 'unavailable'
}

function canRebind(source: WorkflowTriggerSource): boolean {
  return source.runtime_reference_state === 'missing' && Boolean(detailCheckedAt.value)
    && canEdit({ ...source, runtime_reference_state: 'present' })
}

function isUncertain(source: WorkflowTriggerSource): boolean {
  return Boolean(unconfirmed.value[source.trigger_source_id] || failedChecks.value[source.trigger_source_id] || listStale.value)
    || !observedStates.includes(source.observed_state)
}

function stateLabel(source: WorkflowTriggerSource): string {
  const pending = unconfirmed.value[source.trigger_source_id]
  return pending ? aftercare(`${pending}Pending`) : recordedState(source) || label('pendingState')
}

function stateTone(source: WorkflowTriggerSource): 'success' | 'neutral' | 'warning' | 'danger' {
  if (isUncertain(source)) return unconfirmed.value[source.trigger_source_id] ? 'warning' : 'neutral'
  if (source.observed_state === 'running') return 'success'
  if (source.observed_state === 'failed') return 'danger'
  return source.observed_state === 'stopped' ? 'neutral' : 'warning'
}

function stateBlocked(source: WorkflowTriggerSource): boolean {
  return isUncertain(source) || ['starting', 'stopping'].includes(source.observed_state)
}

function triggerTime(source: WorkflowTriggerSource): string {
  if (source.last_triggered_at) return formatSystemDateTime(source.last_triggered_at)
  return isUncertain(source) ? aftercare('lastUntriggered') : t('triggerSources.values.neverTriggered')
}

function clearFilters(): void {
  search.value = ''
  kind.value = ''
  state.value = ''
}

async function loadList(offset = 0): Promise<void> {
  listRequest?.abort()
  const project = projectId.value
  if (!project || showCreate.value) return
  const request = new AbortController()
  listRequest = request
  const limit = Number(pageSize.value)
  loading.value = true
  errorMessage.value = null
  try {
    const params = {
      projectId: project, offset, limit, search: searchQuery.value.trim(), triggerKind: String(kind.value || ''),
      observedState: String(state.value || ''), includeReferences: false, liveTriggerTimes: true,
    }
    const result = await revalidateWorkbenchList(
      ['trigger-sources', params],
      signal => listWorkflowTriggerSources({ ...params, signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]) }),
      cached => {
        sources.value = cached.items
        pagination.value = cached.pagination
        listCheckedAt.value = new Date().toISOString()
      },
      () => !request.signal.aborted && projectId.value === project,
      undefined,
      { share: true, signal: request.signal },
    )
    if (request.signal.aborted) return
    const lastOffset = Math.floor(Math.max(0, (result.pagination.totalCount ?? 0) - 1) / limit) * limit
    if (result.items.length === 0 && result.pagination.totalCount !== null && lastOffset < offset) {
      await loadList(lastOffset)
      return
    }
    sources.value = result.items
    pagination.value = result.pagination
    listStale.value = false
    listCheckedAt.value = new Date().toISOString()
  } catch {
    if (request.signal.aborted) return
    listStale.value = true
    errorMessage.value = label('listUnavailable')
  } finally {
    if (listRequest === request) loading.value = false
  }
}

async function refresh(): Promise<void> {
  successMessage.value = null
  const project = projectId.value
  const previous = sources.value.filter(source => unconfirmed.value[source.trigger_source_id])
  await loadList(pagination.value.offset)
  if (projectId.value !== project || listStale.value) return
  if (detail.value) void refreshDetail()
  await Promise.all(previous.filter(source => source.trigger_source_id !== detail.value?.trigger_source_id).map(async source => {
    const id = source.trigger_source_id
    try {
      const health = await getWorkflowTriggerSourceHealth(id, AbortSignal.timeout(10000))
      if (projectId.value === project) applyHealth(sources.value.find(item => item.trigger_source_id === id) ?? source, health)
    } catch (error) {
      if (projectId.value === project && unconfirmed.value[id] === 'delete' && error instanceof ApiError && error.status === 404) {
        delete unconfirmed.value[id]
      }
    }
  }))
}

function openCreate(): void {
  if (!canWrite.value || !projectId.value || listStale.value) return
  void router.push({ query: { mode: 'create' } })
}

async function leaveCreate(): Promise<void> {
  const query = { ...route.query }
  if (editId.value) query.mode = 'config'
  else delete query.mode
  delete query.runtime_id
  delete query.application_id
  await router.replace({ query })
}

async function onCreated(source: WorkflowTriggerSource): Promise<void> {
  await leaveCreate()
  successMessage.value = label('created', { name: sourceName(source) })
}

function viewCreatedSource(source: WorkflowTriggerSource): void {
  void router.replace({ query: {
    trigger_source_id: source.trigger_source_id,
    ...(editId.value ? { mode: 'config' } : {}),
  } })
}

function openEdit(source: WorkflowTriggerSource, rebind = false): void {
  if ((rebind ? !canRebind(source) : !canEdit(source)) || busy.value) return
  detailRequest?.abort()
  detail.value = null
  void router.push({ query: { mode: 'edit', trigger_source_id: source.trigger_source_id } })
}

function updateSource(source: WorkflowTriggerSource): void {
  const index = sources.value.findIndex((item) => item.trigger_source_id === source.trigger_source_id)
  if (index >= 0) sources.value[index] = source
  if (detail.value?.trigger_source_id === source.trigger_source_id) detail.value = source
  if (confirmation.value?.source.trigger_source_id === source.trigger_source_id) confirmation.value.source = source
}

function applyHealth(source: WorkflowTriggerSource, health: WorkflowTriggerSourceHealth): WorkflowTriggerSource {
  const updated = {
    ...source, enabled: health.enabled, desired_state: health.desired_state, observed_state: health.observed_state,
    last_triggered_at: health.last_triggered_at ?? null, last_error: health.last_error ?? null,
    health_summary: { ...health.health_summary },
  }
  const id = source.trigger_source_id
  if ((unconfirmed.value[id] === 'disable' && isStopped(updated) && health.health_summary.adapter_running === false)
    || (unconfirmed.value[id] === 'enable' && updated.enabled && updated.observed_state === 'running' && updated.desired_state === 'running')) {
    delete unconfirmed.value[id]
  }
  if (unconfirmed.value[id] === 'enable' && updated.observed_state === 'failed' && updated.desired_state === 'running') delete unconfirmed.value[id]
  delete failedChecks.value[id]
  updateSource(updated)
  return updated
}

function openDetail(source: WorkflowTriggerSource, tab: DetailTab = 'overview'): void {
  detail.value = source
  detailHealth.value = null
  detailCheckedAt.value = null
  detailTab.value = tab
  void fetchDetail(source.trigger_source_id)
}

function refreshDetail(): void {
  if (detail.value) void fetchDetail(detail.value.trigger_source_id)
}

async function fetchDetail(id: string, runtimeId = ''): Promise<void> {
  detailRequest?.abort()
  const request = new AbortController()
  detailRequest = request
  const signal = AbortSignal.any([request.signal, AbortSignal.timeout(10000)])
  const project = projectId.value
  detailLoading.value = true
  detailError.value = null
  try {
    const source = await getWorkflowTriggerSource(id, signal)
    if (request.signal.aborted) return
    if (source.project_id !== project || (runtimeId && source.workflow_runtime_id !== runtimeId)) {
      throw new ApiError(404, { message: '' })
    }
    detail.value = source
    const health = await getWorkflowTriggerSourceHealth(id, signal)
    if (request.signal.aborted) return
    if (busy.value?.id === id) return
    detailHealth.value = health
    detailCheckedAt.value = new Date().toISOString()
    applyHealth(source, health)
  } catch (error) {
    if (request.signal.aborted) return
    if (error instanceof ApiError && error.status === 404 && unconfirmed.value[id] === 'delete') {
      delete unconfirmed.value[id]
      sources.value = sources.value.filter((source) => source.trigger_source_id !== id)
      closeDetail()
      void loadList(pagination.value.offset)
      return
    }
    failedChecks.value[id] = true
    if (detail.value?.trigger_source_id === id) detailError.value = label('detailUnavailable')
    else errorMessage.value = label('detailUnavailable')
  } finally {
    if (detailRequest === request) detailLoading.value = false
  }
}

function closeDetail(): void {
  detailRequest?.abort()
  detail.value = null
  if (!queryValue('trigger_source_id')) return
  const query = { ...route.query }
  delete query.trigger_source_id
  delete query.mode
  void router.replace({ query })
}

function handleRowAction(source: WorkflowTriggerSource, action: string): void {
  if (action === 'edit') openEdit(source)
  else if (action === 'diagnostics') openDetail(source, 'diagnostics')
  else void prepareDelete(source)
}

function requestDisable(source: WorkflowTriggerSource): void {
  if (!canWrite.value || busy.value || stateBlocked(source)) return
  confirmation.value = { kind: 'disable', source }
}

async function prepareDelete(source: WorkflowTriggerSource): Promise<void> {
  if (!canWrite.value || busy.value) return
  if (isUncertain(source) || !isStopped(source)) {
    confirmation.value = {
      kind: 'delete', source,
      block: isUncertain(source) || ['starting', 'stopping'].includes(source.observed_state) ? 'deleteUncertain' : 'deleteRunning',
    }
    return
  }

  const id = source.trigger_source_id
  busy.value = { id, action: 'check' }
  if (detail.value?.trigger_source_id === id) detailRequest?.abort()
  let result = source
  let block: DeleteBlock | undefined
  try {
    const health = await getWorkflowTriggerSourceHealth(id, AbortSignal.timeout(10000))
    if (projectId.value !== source.project_id) return
    result = applyHealth(source, health)
    if (!isStopped(result) || health.health_summary.adapter_running !== false) block = 'deleteRunning'
  } catch {
    failedChecks.value[id] = true
    block = 'deleteUncertain'
  } finally {
    busy.value = null
  }
  if (canWrite.value && projectId.value === source.project_id) confirmation.value = { kind: 'delete', source: result, block }
}

async function confirmAction(): Promise<void> {
  const dialog = confirmation.value
  if (!dialog || !canWrite.value || busy.value) return
  if (dialog.kind === 'disable') {
    if (stateBlocked(dialog.source)) return
    await changeState(dialog.source, false)
    return
  }
  if (deleteBlock.value) {
    confirmation.value = null
    openDetail(dialog.source, 'diagnostics')
    return
  }
  await removeSource(dialog.source)
}

function uncertainMutation(error: unknown): boolean {
  return !(error instanceof ApiError) || error.status >= 500 || error.status === 408
}

async function changeState(source: WorkflowTriggerSource, enable: boolean): Promise<void> {
  if (!canWrite.value || busy.value || stateBlocked(source)) return
  const id = source.trigger_source_id
  busy.value = { id, action: 'state' }
  if (detail.value?.trigger_source_id === id) detailRequest?.abort()
  errorMessage.value = null
  successMessage.value = null
  let submitted = false
  try {
    if (enable) {
      const current = await getWorkflowTriggerSource(id, AbortSignal.timeout(10000))
      if (projectId.value !== source.project_id || !canWrite.value) return
      updateSource(current)
      const runtimeState = current.runtime_summary?.observed_state
      const reason = current.protocol_available === false ? 'protocolUnavailable'
        : current.runtime_reference_state === 'missing' ? 'runtimeMissing'
        : current.runtime_reference_state === 'unavailable' ? 'runtimeUnknown'
        : runtimeState && runtimeState !== 'running' ? runtimeState === 'stopped' ? 'runtimeStopped' : 'runtimeUnknown'
        : null
      if (reason) {
        openDetail(current, 'diagnostics')
        errorMessage.value = `${aftercare(reason)} · ${aftercare(`${reason}Hint`)}`
        return
      }
      if (!isStopped(current)) return
    }
    const request = enable ? enableWorkflowTriggerSource : disableWorkflowTriggerSource
    submitted = true
    const updated = await request(id, AbortSignal.timeout(12000))
    if (projectId.value !== source.project_id) return
    updateSource(updated)
    if (enable ? updated.enabled && updated.observed_state === 'running' : isStopped(updated)) {
      successMessage.value = label(enable ? 'enabledNotice' : 'disabledNotice', { name: sourceName(updated) })
    } else {
      unconfirmed.value[id] = enable ? 'enable' : 'disable'
    }
    void loadList(pagination.value.offset)
  } catch (error) {
    if (projectId.value !== source.project_id) return
    if (!submitted) {
      errorMessage.value = `${aftercare('runtimeUnknown')} · ${aftercare('runtimeUnknownHint')}`
    } else if (uncertainMutation(error)) {
      unconfirmed.value[id] = enable ? 'enable' : 'disable'
      errorMessage.value = label('operationUncertain')
    } else {
      errorMessage.value = error instanceof ApiError ? error.message : t('triggerSources.messages.updateStateFailed')
      if (error instanceof ApiError && error.status === 409) void loadList(pagination.value.offset)
    }
  } finally {
    confirmation.value = null
    busy.value = null
    if (detail.value?.trigger_source_id === id && !unconfirmed.value[id]) refreshDetail()
  }
}

async function removeSource(source: WorkflowTriggerSource): Promise<void> {
  if (!canWrite.value || busy.value || isUncertain(source) || !isStopped(source)) return
  const id = source.trigger_source_id
  busy.value = { id, action: 'delete' }
  errorMessage.value = null
  successMessage.value = null
  try {
    await deleteWorkflowTriggerSource(id, AbortSignal.timeout(12000))
    if (projectId.value !== source.project_id) return
    sources.value = sources.value.filter((item) => item.trigger_source_id !== id)
    if (detail.value?.trigger_source_id === id) closeDetail()
    successMessage.value = label('deleted', { name: sourceName(source) })
    void loadList(pagination.value.offset)
  } catch (error) {
    if (projectId.value !== source.project_id) return
    if (uncertainMutation(error)) {
      unconfirmed.value[id] = 'delete'
      errorMessage.value = label('operationUncertain')
    } else if (error instanceof ApiError && error.status === 409) {
      failedChecks.value[id] = true
      confirmation.value = { kind: 'delete', source, block: 'deleteUncertain' }
      void loadList(pagination.value.offset)
      return
    } else {
      errorMessage.value = error instanceof ApiError ? error.message : t('triggerSources.messages.deleteFailed')
    }
  } finally {
    busy.value = null
  }
  confirmation.value = null
}

watch(projectId, () => {
  sources.value = []
  listStale.value = false
  listCheckedAt.value = null
  failedChecks.value = {}
  unconfirmed.value = {}
  confirmation.value = null
  detail.value = null
  detailRequest?.abort()
  successMessage.value = null
})

watch([projectId, showCreate, searchQuery, kind, state, pageSize], () => void loadList(), { immediate: true })

watch(
  () => [projectId.value, queryValue('trigger_source_id'), queryValue('runtime_id'), queryValue('mode')] as const,
  ([project, id, runtimeId, mode]) => {
    if (!project || !id || editId.value) return
    detailHealth.value = null
    detailCheckedAt.value = null
    detailTab.value = mode === 'config' ? 'configuration' : 'overview'
    void fetchDetail(id, runtimeId)
  },
  { immediate: true },
)

watch(canWrite, (allowed) => {
  if (!allowed) confirmation.value = null
})

onBeforeUnmount(() => {
  listRequest?.abort()
  detailRequest?.abort()
})
</script>

<style scoped>
.trigger-source-list { gap: var(--am-space-md); }
.trigger-source-list__header {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: var(--am-space-sm);
}
.trigger-source-list__filter { display: flex; align-items: center; gap: 8px; white-space: nowrap; }
.trigger-source-list__filter > :deep(.ui-select) { min-width: 118px; }
.trigger-source-list__row-actions { display: flex; align-items: center; gap: 4px; }
.trigger-source-list__row-actions :deep(.ui-button) { flex: none; white-space: nowrap; }
.trigger-source-list__time { white-space: nowrap; font-variant-numeric: tabular-nums; }
.trigger-source-list__previous { display: block; margin-top: 4px; color: var(--am-text-muted); }
.trigger-source-list__pending :deep(.status-badge__label) { white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: anywhere; }
.trigger-source-list :deep(table) { table-layout: fixed; }
.trigger-source-list th:nth-child(1) { width: 29%; }
.trigger-source-list th:nth-child(2) { width: 15%; }
.trigger-source-list th:nth-child(3) { width: 16%; }
.trigger-source-list th:nth-child(5) { width: 172px; }
.trigger-source-list :deep(tbody tr.is-selected) { background: color-mix(in srgb, var(--am-brand-primary) 9%, var(--am-surface)); }
.trigger-source-confirmation { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 10px 16px; margin: 0; }
.trigger-source-confirmation dt { color: var(--am-text-muted); }
.trigger-source-confirmation dd { margin: 0; overflow-wrap: anywhere; }

@media (max-width: 850px) {
  .trigger-source-list :deep(table) { min-width: 640px; }
}
</style>
