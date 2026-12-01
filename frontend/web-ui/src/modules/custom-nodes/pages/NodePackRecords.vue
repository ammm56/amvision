<template>
  <div class="pack-records">
    <section>
      <h3>{{ t('customNodes.detail.audit') }}</h3>
      <div class="pack-records__filters">
        <label class="field">
          <span>{{ t('customNodes.ui.auditAction') }}</span>
          <SelectField :model-value="action" :options="actionOptions" :aria-label="t('customNodes.ui.auditAction')" @update:model-value="setFilters(String($event), status)" />
        </label>
        <label class="field">
          <span>{{ t('customNodes.ui.auditResult') }}</span>
          <SelectField :model-value="status" :options="statusOptions" :aria-label="t('customNodes.ui.auditResult')" @update:model-value="setFilters(action, String($event))" />
        </label>
        <Button v-if="auditError" size="sm" variant="secondary" @click="revision++">{{ t('customNodes.ui.retry') }}</Button>
      </div>
      <InlineError :message="auditError" />
      <p v-if="loading" role="status" class="muted-note">{{ t('customNodes.ui.detailLoading') }}</p>
      <template v-else-if="!auditError">
        <div v-if="items.length" class="pack-records__events">
          <details v-for="event in items" :key="event.event_id" class="pack-records__event">
            <summary>
              <strong>{{ actionLabel(event.action) }}</strong>
              <StatusBadge :tone="event.status === 'failed' ? 'danger' : 'success'">{{ statusLabel(event.status) }}</StatusBadge>
              <time :datetime="event.created_at">{{ formatSystemDateTime(event.created_at) }}</time>
              <ChevronDown :size="15" aria-hidden="true" />
            </summary>
            <dl>
              <div><dt>{{ t('customNodes.ui.actors') }}</dt><dd>{{ event.actor_id }}</dd></div>
              <div v-if="event.from_version || event.to_version"><dt>{{ t('customNodes.fields.version') }}</dt><dd>{{ event.from_version && event.to_version && event.from_version !== event.to_version ? event.from_version + ' → ' : '' }}{{ event.to_version || event.from_version }}</dd></div>
              <div v-if="event.source_file_name"><dt>{{ t('customNodes.ui.sourceFile') }}</dt><dd>{{ event.source_file_name }}</dd></div>
              <div v-if="event.content_sha256"><dt>{{ t('customNodes.ui.hash') }}</dt><dd><code>{{ event.content_sha256 }}</code></dd></div>
            </dl>
            <details class="pack-records__technical">
              <summary>{{ t('customNodes.ui.technical') }}<ChevronDown :size="14" aria-hidden="true" /></summary>
              <code>{{ event.event_id }}</code>
              <pre v-if="Object.keys(event.details).length" class="json-view">{{ JSON.stringify(event.details, null, 2) }}</pre>
              <div class="pack-records__copy">
                <Button size="sm" variant="secondary" @click="copyRecord(event)"><Copy :size="14" />{{ t('customNodes.ui.copy') }}</Button>
                <span v-if="copied?.id === event.event_id" role="status" class="muted-note">{{ copied.message }}</span>
              </div>
            </details>
          </details>
        </div>
        <p v-else class="muted-note">{{ t(action !== 'all' || status !== 'all' ? 'customNodes.ui.noMatches' : 'customNodes.messages.noAudit') }}</p>
        <PaginationControls v-if="total" :disabled="loading" :offset="offset" :limit="limit" :item-count="items.length" :total-count="total"
          @go="offset = $event" @next="offset += limit" @previous="offset -= limit"
          @update:limit="limit = $event; offset = 0" />
      </template>
    </section>
    <section>
      <h3>{{ t('customNodes.detail.logs') }}</h3>
      <InlineError :message="logError" />
      <Button v-if="logError" size="sm" variant="secondary" @click="revision++">{{ t('customNodes.ui.retry') }}</Button>
      <p v-else-if="logsLoading" role="status" class="muted-note">{{ t('customNodes.ui.detailLoading') }}</p>
      <ol v-else-if="logs.length" class="pack-records__logs">
        <li v-for="(log, index) in logs" :key="log.created_at + ':' + index">
          <div><strong>{{ log.message }}</strong><time :datetime="log.created_at">{{ formatSystemDateTime(log.created_at) }}</time></div>
          <details v-if="Object.keys(log.details).length" class="pack-records__technical"><summary>{{ t('customNodes.ui.technical') }}<ChevronDown :size="14" aria-hidden="true" /></summary><pre class="json-view">{{ JSON.stringify(log.details, null, 2) }}</pre></details>
        </li>
      </ol>
      <p v-else class="muted-note">{{ t('customNodes.messages.noLogs') }}</p>
    </section>
  </div>
</template>

<script setup lang="ts">
import { ChevronDown, Copy } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { getNodePackAuditPage, getNodePackLogs, type NodePackAuditRecord, type NodePackStatusLog } from '../services/node-pack-status.service'

const props = defineProps<{ packId: string; refresh: string }>()
const { t, te } = useI18n()
const limit = ref(10)
const offset = ref(0)
const total = ref(0)
const action = ref('all')
const status = ref('all')
const revision = ref(0)
const items = ref<NodePackAuditRecord[]>([])
const logs = ref<NodePackStatusLog[]>([])
const loading = ref(false)
const logsLoading = ref(false)
const auditError = ref('')
const logError = ref('')
const copied = ref<{ id: string; message: string } | null>(null)
const actionOptions = computed(() => ['all', 'install', 'upgrade', 'enable', 'disable', 'rollback', 'validate']
  .map((value) => ({ value, label: value === 'all' ? t('customNodes.filterOptions.all') : actionLabel(value) })))
const statusOptions = computed(() => ['all', 'succeeded', 'failed']
  .map((value) => ({ value, label: value === 'all' ? t('customNodes.filterOptions.all') : statusLabel(value) })))

function actionLabel(value: string): string {
  const key = 'customNodes.actions.' + value
  return value === 'upgrade' ? t('customNodes.ui.upgrade') : te(key) ? t(key) : value
}

function statusLabel(value: string): string {
  if (value === 'succeeded') return t('customNodes.ui.completed')
  if (value === 'failed') return t('customNodes.ui.operationFailed')
  return value
}

async function copyRecord(event: NodePackAuditRecord): Promise<void> {
  try {
    await navigator.clipboard.writeText(JSON.stringify(event, null, 2))
    copied.value = { id: event.event_id, message: t('customNodes.ui.copied') }
  } catch {
    copied.value = { id: event.event_id, message: t('customNodes.ui.copyFailed') }
  }
}

function setFilters(nextAction: string, nextStatus: string): void {
  offset.value = 0
  action.value = nextAction
  status.value = nextStatus
}

watch([offset, limit, action, status, () => props.refresh, revision], async (_, __, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  loading.value = true
  auditError.value = ''
  try {
    const page = await getNodePackAuditPage(props.packId, {
      offset: offset.value, limit: limit.value,
      action: action.value === 'all' ? undefined : action.value,
      status: status.value === 'all' ? undefined : status.value,
    }, controller.signal)
    if (controller.signal.aborted) return
    items.value = page.items
    total.value = page.total
    if (offset.value >= page.total && offset.value > 0) offset.value = Math.floor(Math.max(0, page.total - 1) / limit.value) * limit.value
  } catch (error) {
    if (!controller.signal.aborted) auditError.value = error instanceof Error ? error.message : t('customNodes.messages.lifecycleLoadFailed')
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })

watch([() => props.refresh, revision], async (_, __, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  logsLoading.value = true
  logError.value = ''
  try {
    const records = await getNodePackLogs(props.packId, controller.signal)
    if (!controller.signal.aborted) logs.value = records
  } catch (error) {
    if (!controller.signal.aborted) logError.value = error instanceof Error ? error.message : t('customNodes.messages.lifecycleLoadFailed')
  } finally {
    if (!controller.signal.aborted) logsLoading.value = false
  }
}, { immediate: true })
</script>

<style scoped>
.pack-records, .pack-records section, .pack-records__events { display: grid; gap: var(--am-pagination-gap); min-width: 0; }
.pack-records { margin-top: 14px; gap: 20px; }
.pack-records :is(h3, p, dl, dd, ol) { margin: 0; }
.pack-records__filters { display: grid; grid-template-columns: 1fr 1fr auto; align-items: end; gap: 8px; }
.pack-records__event { border: 1px solid var(--am-border); border-radius: 8px; overflow: hidden; }
.pack-records__event > summary { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; list-style: none; cursor: pointer; padding: 10px 12px; }
.pack-records__event > summary:hover, .pack-records__event[open] > summary { background: var(--am-surface-soft); }
.pack-records__event > summary::-webkit-details-marker { display: none; }
.pack-records__event[open] > summary svg { transform: rotate(180deg); }
.pack-records time { color: var(--am-text-muted); font-size: 12px; margin-left: auto; }
.pack-records dl { display: grid; gap: 6px; padding: 12px; }
.pack-records dl > div { display: grid; grid-template-columns: 7rem minmax(0, 1fr); gap: 8px; }
.pack-records dt { color: var(--am-text-muted); }
.pack-records dd, .pack-records code { overflow-wrap: anywhere; }
.pack-records__technical { padding: 0 12px 10px; }
.pack-records__technical > summary { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 5px 0; list-style: none; color: var(--am-text-muted); cursor: pointer; }
.pack-records__technical > summary::-webkit-details-marker { display: none; }
.pack-records__technical > summary:hover { color: var(--am-text); }
.pack-records__technical[open] > summary svg { transform: rotate(180deg); }
.pack-records__copy { display: flex; gap: 8px; align-items: center; padding-top: 8px; }
.pack-records__logs { list-style: none; padding: 0; border: 1px solid var(--am-border); border-radius: 8px; }
.pack-records__logs li { padding: 10px 12px; }
.pack-records__logs li + li { border-top: 1px solid var(--am-border); }
.pack-records__logs li > div { display: flex; gap: 6px 12px; flex-wrap: wrap; }
.pack-records__logs .pack-records__technical { padding: 6px 0 0; }
</style>
