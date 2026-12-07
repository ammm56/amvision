<template>
  <InlineError :message="error" />
  <section v-if="operations.length" class="resource-cleanup" aria-live="polite">
    <h2>{{ t('resourceDeletion.pending') }}</h2>
    <div v-for="operation in operations" :key="operation.operation_id" class="resource-cleanup__row">
      <div><strong>{{ operation.resource_id }}</strong><p>{{ operation.error ? t('resourceDeletion.failed') : operation.resource_kind === 'dataset-export-files' ? t('resourceDeletion.filesOnly') : operation.state === 'prepared' ? t('resourceDeletion.prepared') : t('resourceDeletion.running') }}</p><InlineError :message="operation.error" /></div>
      <Button v-if="operation.state === 'committed'" size="sm" :loading="retrying === operation.operation_id" :disabled="!!retrying" @click="retry(operation.operation_id)">{{ t('resourceDeletion.retry') }}</Button>
    </div>
  </section>
</template>
<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { deletionRevision, listResourceDeletions, retryResourceDeletion, type DeletionStatus } from '@/shared/api/resource-deletion'
import { getErrorMessage } from '@/shared/api/error'
import Button from './Button.vue'
import InlineError from '../feedback/InlineError.vue'
const props = defineProps<{ projectId: string; resourceId?: string }>()
const emit = defineEmits<{ settled: []; status: [operations: DeletionStatus[] | null] }>()
const { t } = useI18n({ useScope: 'global' })
const operations = ref<DeletionStatus[]>([])
const error = ref<string | null>(null)
const retrying = ref<string | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined
let controller: AbortController | undefined
let disposed = false
let epoch = 0
let projectGeneration = 0
let failures = 0
const ACTIVE_POLL_MS = 2500
const IDLE_POLL_MS = 30_000
function canRead() {
  return !disposed && Boolean(props.projectId) && document.visibilityState !== 'hidden'
}
function cancelRead() {
  epoch++
  clearTimeout(timer)
  controller?.abort()
}
async function load() {
  cancelRead()
  if (!canRead()) return
  const currentEpoch = epoch
  const requestController = new AbortController()
  controller = requestController
  try {
    const all = await listResourceDeletions(props.projectId, requestController.signal)
    const next = props.resourceId ? all.filter(item => item.resource_id === props.resourceId) : all
    if (currentEpoch !== epoch || disposed) return
    const previousIds = new Set(operations.value.map(item => item.operation_id))
    operations.value = next
    emit('status', next)
    error.value = null
    failures = 0
    if ([...previousIds].some(id => !next.some(item => item.operation_id === id))) emit('settled')
  } catch (cause) {
    if (currentEpoch === epoch && !requestController.signal.aborted && !disposed) {
      failures = Math.min(failures + 1, 4)
      error.value = getErrorMessage(cause)
      emit('status', null)
    }
  } finally {
    if (currentEpoch === epoch && canRead()) {
      // 无待清理项时仅低频复核；本地删除通知和页面恢复可见时立即读取。
      const delay = failures ? Math.min(IDLE_POLL_MS, ACTIVE_POLL_MS * 2 ** failures)
        : operations.value.length ? ACTIVE_POLL_MS : IDLE_POLL_MS
      timer = setTimeout(() => { void load() }, delay)
    }
  }
}
async function retry(id: string) {
  if (retrying.value) return
  const current = projectGeneration
  const isCurrent = () => current === projectGeneration && !disposed
  retrying.value = id
  try { await retryResourceDeletion(id); if (isCurrent()) await load() }
  catch (cause) { if (isCurrent()) error.value = getErrorMessage(cause) }
  finally { if (isCurrent()) retrying.value = null }
}
watch(() => [props.projectId, props.resourceId], () => {
  projectGeneration++
  cancelRead()
  failures = 0
  retrying.value = null
  operations.value = []
  error.value = null
  if (props.resourceId) void load()
  else if (canRead()) timer = setTimeout(() => { void load() }, 300)
}, { immediate: true })
watch(deletionRevision, () => { void load() })
function onVisibilityChange() {
  if (document.visibilityState === 'hidden') cancelRead()
  else void load()
}
document.addEventListener('visibilitychange', onVisibilityChange)
onBeforeUnmount(() => {
  disposed = true
  cancelRead()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>
<style scoped>
.resource-cleanup { padding: 16px; border: 1px solid var(--am-border); border-radius: 12px; }
.resource-cleanup h2 { margin: 0 0 12px; font-size: 15px; }
.resource-cleanup__row { display: flex; justify-content: space-between; align-items: center; gap: 16px; padding: 10px 0; }
.resource-cleanup__row > div { min-width: 0; overflow-wrap: anywhere; }
.resource-cleanup__row p { margin: 5px 0; font-size: 13px; color: var(--am-text-muted); }
</style>
