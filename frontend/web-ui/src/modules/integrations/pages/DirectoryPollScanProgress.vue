<template>
  <section class="scan-progress" :aria-label="label('scanTitle')" :aria-busy="loading">
    <div class="scan-progress__heading">
      <h4><ScanLine :size="17" aria-hidden="true" />{{ label('scanTitle') }}</h4>
      <StatusBadge v-if="progress && (progress.scanning || !needsRecovery)" :tone="progress.scanning ? 'success' : 'neutral'" with-dot>
        {{ label(progress.scanning ? 'scanning' : progress.state) }}
      </StatusBadge>
    </div>
    <InlineError v-if="!dialog" :message="errorMessage" />
    <template v-if="progress">
      <InlineMessage v-if="needsRecovery" tone="danger" :title="label(progress.state)" :message="label(`cause_${progress.state}`)" />
      <dl v-if="needsRecovery && checkpointPath" class="scan-progress__details">
        <dt>{{ label('checkpointFile') }}</dt>
        <dd class="scan-progress__path">
          <span>{{ checkpointName }}</span>
          <Button size="sm" variant="ghost" :aria-label="label('copyCheckpointPath')" @click="emit('copy', checkpointPath)"><Copy :size="14" /></Button>
        </dd>
      </dl>
      <template v-if="progress.last_scan">
        <p class="scan-progress__time">{{ label('lastScan') }} · {{ formatSystemDateTime(progress.last_scan.last_scan_at) }}</p>
        <dl class="scan-progress__metrics">
          <div><dt>{{ label('visibleFiles') }}</dt><dd>{{ numberFormat.format(progress.last_scan.last_visible_count) }}</dd></div>
          <div><dt>{{ label('newCandidates') }}</dt><dd>{{ numberFormat.format(progress.last_scan.last_new_candidate_count) }}</dd></div>
          <div><dt>{{ label('submittedFiles') }}</dt><dd>{{ numberFormat.format(progress.last_scan.last_batch_file_count) }}</dd></div>
        </dl>
        <p class="scan-progress__time">{{ label('scanStatsHint') }}</p>
      </template>
      <p v-else class="scan-progress__time">{{ label('noScans') }}</p>
      <IntegrationDisclosure v-if="checkpointPath || progress.recorded_count !== null" :title="label('scanDetails')">
        <p v-if="progress.checkpoint_from_backup" class="scan-progress__time">{{ label('checkpointBackup') }}</p>
        <dl class="scan-progress__details">
          <dt v-if="checkpointPath">{{ label('checkpointFile') }}</dt>
          <dd v-if="checkpointPath" class="scan-progress__path">
            <span>{{ checkpointPath }}</span>
            <Button v-if="!needsRecovery" size="sm" variant="ghost" :aria-label="label('copyCheckpointPath')" @click="emit('copy', checkpointPath)"><Copy :size="14" /></Button>
          </dd>
          <dt v-if="progress.recorded_count !== null">{{ label('recordedCount') }}</dt>
          <dd v-if="progress.recorded_count !== null">{{ numberFormat.format(progress.recorded_count) }}</dd>
          <dt v-if="progress.checkpoint_sequence != null">{{ label('checkpointSequence') }}</dt>
          <dd v-if="progress.checkpoint_sequence != null">{{ numberFormat.format(progress.checkpoint_sequence) }}</dd>
          <dt v-if="progress.checkpoint_updated_at">{{ label('checkpointAt') }}</dt>
          <dd v-if="progress.checkpoint_updated_at">{{ formatSystemDateTime(progress.checkpoint_updated_at) }}</dd>
        </dl>
      </IntegrationDisclosure>
      <IntegrationDisclosure v-if="progress.last_error && progress.last_error !== knownError" :title="label('scanErrorDetails')">
        <pre class="json-view scan-progress__error">{{ progress.last_error }}</pre>
      </IntegrationDisclosure>
      <InlineMessage v-if="feedback" tone="success" :message="feedback" />
      <InlineMessage v-if="pending" tone="warning" :message="label('resultPending')" />
    </template>
    <p v-else-if="loading" class="scan-progress__time" role="status">{{ t('triggerSources.workspace.loading') }}</p>
    <Button v-else-if="errorMessage" size="sm" @click="refresh">{{ t('common.refresh') }}</Button>

    <Teleport to="body">
      <ConfirmDialog
        v-if="dialog && progress && canWrite"
        :title="label(needsRecovery ? 'recoverProgress' : 'manageProgress')" :message="label('staysDisabled')"
        :cancel-label="t('common.cancel')" :confirm-label="label('confirmProgress')"
        :confirm-disabled="!choice || blocked || loading || !progressChecked || !progress.confirmed_stopped || Boolean(pending) || (choice === 'restore' && !progress.restore_available)"
        :busy="saving" confirm-variant="primary" @cancel="dialog = false" @confirm="submit"
      >
        <InlineError :message="errorMessage" />
        <fieldset class="scan-progress__choices">
          <legend class="scan-progress__sr">{{ label('progressAction') }}</legend>
          <label v-if="needsRecovery">
            <input v-model="choice" type="radio" name="scan-progress-action" value="restore" :disabled="!progress.restore_available" />
            <span><strong>{{ label('restoreBackup') }}</strong><small>{{ label(progress.restore_available ? 'backupReady' : 'backupUnavailable') }}</small></span>
          </label>
          <label>
            <input v-model="choice" type="radio" name="scan-progress-action" value="rescan" />
            <span><strong>{{ label('rescan') }}</strong><small>{{ label('rescanWarning') }}</small></span>
          </label>
        </fieldset>
      </ConfirmDialog>
    </Teleport>
  </section>
</template>

<script setup lang="ts">
import { Copy, ScanLine } from '@lucide/vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { useSessionStore } from '@/app/stores/session.store'
import { readStorageValue, removeStorageValue, writeStorageValue } from '@/platform/storage/browser-storage'
import { ApiError } from '@/shared/api/error'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import IntegrationDisclosure from '../components/IntegrationDisclosure.vue'
import {
  changeDirectoryPollProgress, getDirectoryPollProgress, type DirectoryPollProgress, type ScanProgressAction,
} from '../services/trigger-source.service'

const props = defineProps<{ sourceId: string; checkedAt: string | null; canWrite: boolean; blocked: boolean; knownError?: string }>()
const emit = defineEmits<{ changed: []; copy: [value: string] }>()
const { t, locale } = useI18n()
const sessionStore = useSessionStore()
const pendingKey = `amvision.scan-progress.${encodeURIComponent(sessionStore.currentUser?.principal_id || '')}.${encodeURIComponent(props.sourceId)}`
const progress = ref<DirectoryPollProgress | null>(null)
const progressChecked = ref(false)
const loading = ref(false)
const saving = ref(false)
const dialog = ref(false)
const choice = ref<ScanProgressAction | null>(null)
const pending = ref<string | null>(null)
try {
  pending.value = readStorageValue(pendingKey, 'sessionStorage')
} catch {
  // 存储受限时在当前诊断页保留请求标识。
}
const errorMessage = ref<string | null>(null)
const feedback = ref('')
const needsRecovery = computed(() => ['missing', 'invalid', 'incompatible'].includes(progress.value?.state || ''))
const actionLabel = computed(() => {
  if (pending.value) return label('checkProgressResult')
  if (needsRecovery.value) return label('chooseRecovery')
  return progress.value?.state === 'ready' ? label('manageProgress') : ''
})
const actionDisabled = computed(() => loading.value || saving.value
  || (!pending.value && (props.blocked || !progressChecked.value || !progress.value?.confirmed_stopped)))
const enableBlocked = computed(() => needsRecovery.value || Boolean(pending.value))
const numberFormat = computed(() => new Intl.NumberFormat(locale.value))
const checkpointPath = computed(() => progress.value?.checkpoint_path || '')
const checkpointName = computed(() => checkpointPath.value.split(/[\\/]/).pop() || checkpointPath.value)
let request: AbortController | undefined

function label(key: string): string {
  return t(`triggerSources.configuration.${key}`)
}

function setPending(value: string | null): void {
  pending.value = value
  try {
    if (value) writeStorageValue(pendingKey, value, 'sessionStorage')
    else removeStorageValue(pendingKey, 'sessionStorage')
  } catch {
    // 当前诊断页仍可读取原请求结果。
  }
}

function applyProgress(result: DirectoryPollProgress): void {
  progress.value = result
  progressChecked.value = true
  if (pending.value && result.operation?.operation_id === pending.value) {
    setPending(null)
    feedback.value = label(result.operation.action === 'restore' ? 'restored' : 'reset')
    emit('changed')
  }
}

async function refresh(): Promise<void> {
  request?.abort()
  const controller = new AbortController()
  request = controller
  loading.value = true
  progressChecked.value = false
  errorMessage.value = null
  try {
    const result = await getDirectoryPollProgress(props.sourceId, AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]))
    if (!controller.signal.aborted && !saving.value) applyProgress(result)
  } catch {
    if (!controller.signal.aborted) errorMessage.value = label('progressFailed')
  } finally {
    if (request === controller) loading.value = false
  }
}

function openRecovery(): void {
  if (!props.canWrite || props.blocked || !progressChecked.value || !progress.value?.confirmed_stopped || pending.value) return
  choice.value = null
  errorMessage.value = null
  dialog.value = true
}

function runProgressAction(): void {
  if (!props.canWrite || actionDisabled.value) return
  if (pending.value) void refresh()
  else openRecovery()
}

defineExpose({ actionLabel, actionDisabled, enableBlocked, runProgressAction })

async function submit(): Promise<void> {
  const current = progress.value
  const action = choice.value
  if (!props.canWrite || props.blocked || loading.value || !progressChecked.value || !current?.confirmed_stopped || !action || pending.value || saving.value
    || (action === 'restore' && !current.restore_available)) return
  const id = crypto.randomUUID()
  feedback.value = ''
  errorMessage.value = null
  saving.value = true
  setPending(id)
  let keepDialog = false
  try {
    const result = await changeDirectoryPollProgress(props.sourceId, action, current.updated_at, id, AbortSignal.timeout(15000))
    applyProgress(result)
  } catch (error) {
    if (error instanceof ApiError && error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) {
      setPending(null)
      keepDialog = true
      saving.value = false
      await refresh()
      errorMessage.value = error.message || label('progressFailed')
    }
  } finally {
    saving.value = false
    if (!keepDialog) dialog.value = false
  }
}

watch(() => props.checkedAt, () => void refresh(), { immediate: true })
onBeforeUnmount(() => request?.abort())
</script>

<style scoped>
.scan-progress { display: grid; gap: 10px; }
.scan-progress__heading,
.scan-progress__heading h4 { display: flex; align-items: center; gap: 8px; }
.scan-progress__heading { justify-content: space-between; flex-wrap: wrap; }
.scan-progress__heading h4 { margin: 0; }
.scan-progress__time { margin: 0; color: var(--am-text-muted); }
.scan-progress__metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); margin: 0; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); }
.scan-progress__metrics > div { padding: 9px 10px; }
.scan-progress__metrics > div + div { border-inline-start: 1px solid var(--am-border); }
.scan-progress__metrics dt, .scan-progress__details dt { color: var(--am-text-muted); }
.scan-progress__metrics dd { margin: 2px 0 0; font-size: 19px; font-weight: 650; font-variant-numeric: tabular-nums; }
.scan-progress__details { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 4px 12px; margin: 0; }
.scan-progress__details dd { margin: 0; }
.scan-progress__path { display: flex; align-items: flex-start; gap: 4px; overflow-wrap: anywhere; }
.scan-progress__path > span { min-width: 0; }
.scan-progress__error { margin: 0; max-height: 200px; white-space: pre-wrap; overflow-wrap: anywhere; }
.scan-progress__choices { display: grid; gap: 8px; margin: 0; border: 0; padding: 0; }
.scan-progress__choices label { display: flex; gap: 10px; align-items: flex-start; padding: 10px; border: 1px solid var(--am-border); border-radius: var(--am-radius-md); }
.scan-progress__choices label:has(input:checked) { border-color: var(--am-brand-primary); }
.scan-progress__choices small { display: block; margin-top: 3px; color: var(--am-text-muted); }
.scan-progress__sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
</style>
