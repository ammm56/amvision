<template>
  <SideDrawer plain :open="open" :title="title" :close-label="t('common.close')" panel-class="node-management-drawer" @close="close">
    <div class="pack-change">
      <InlineError :message="errorMessage" />
      <template v-if="operation">
        <h3 role="status">{{ checking ? t('customNodes.ui.checkingResult') : resultLabel }}</h3>
        <dl class="detail-list">
          <div v-if="operation.packId"><dt>{{ t('customNodes.fields.nodePacks') }}</dt><dd>{{ operation.packId }}</dd></div>
          <div v-if="operation.version"><dt>{{ t('customNodes.ui.lastVersion') }}</dt><dd>{{ operation.version }}</dd></div>
          <div v-if="checkedAt"><dt>{{ t('customNodes.ui.checkedAt') }}</dt><dd>{{ formatSystemDateTime(checkedAt) }}</dd></div>
        </dl>
        <p v-if="resultMessage">{{ resultMessage }}</p>
      </template>
      <template v-else-if="canWrite">
        <label v-if="intent?.action === 'install'" class="field">
          <span>{{ t('customNodes.ui.selectedZip') }}</span>
          <input type="file" accept=".zip,application/zip" :disabled="checking" @change="selectFile" />
        </label>
        <p v-if="checking" role="status">{{ t('customNodes.ui.checking') }}</p>
        <template v-if="preview">
          <h3>{{ t('customNodes.ui.installSummary') }}</h3>
          <dl class="detail-list">
            <div v-if="file"><dt>{{ t('customNodes.ui.fileName') }}</dt><dd>{{ file.name }}</dd></div>
            <div><dt>{{ t('customNodes.fields.nodePacks') }}</dt><dd>{{ preview.display_name }}</dd></div>
            <div><dt>{{ t('customNodes.ui.newVersion') }}</dt><dd>{{ preview.version }}</dd></div>
            <div v-if="preview.current_version"><dt>{{ t('customNodes.ui.currentVersion') }}</dt><dd>{{ preview.current_version }}</dd></div>
            <div><dt>{{ t('customNodes.fields.nodeCount') }}</dt><dd>{{ preview.node_count }}</dd></div>
          </dl>
          <details class="pack-change__technical">
            <summary>{{ t('customNodes.ui.compatibility') }} · {{ t('customNodes.fields.dependencies') }}</summary>
            <pre class="json-view">{{ JSON.stringify({ compatibility: preview.compatibility, dependencies: preview.dependencies }, null, 2) }}</pre>
          </details>
          <p v-if="preview.unchanged" role="status">{{ t('customNodes.ui.installUnchanged') }}</p>
          <template v-else>
            <label class="pack-change__check"><input v-model="trusted" type="checkbox" />{{ t('customNodes.ui.trustedSource') }}</label>
            <label class="pack-change__check"><input v-model="enableAfter" type="checkbox" />{{ t('customNodes.ui.enableAfterInstall') }}</label>
          </template>
        </template>
        <template v-if="impact && !preview?.unchanged">
          <h3>{{ t('customNodes.ui.changeImpact') }}</h3>
          <p v-if="intent?.target_version">{{ intent.version || '—' }} → {{ intent.target_version }}</p>
          <p v-if="impact.blocked" class="pack-change__warning" role="alert">{{ t('customNodes.ui.runtimeBlocked') }}</p>
          <p v-if="impact.affected_pack_ids.length"><strong>{{ t('customNodes.ui.affectedPacks') }}</strong> · {{ impact.affected_pack_ids.map(displayPack).join('、') }}</p>
          <p v-if="!impact.drafts.length && !impact.published.length && !impact.runtimes.length && !impact.blocked" class="muted-note">{{ t('customNodes.ui.noImpact') }}</p>
          <section v-if="impact.published.length">
            <h4>{{ t('customNodes.ui.publishedApps') }}</h4>
            <ul><li v-for="app in impact.published" :key="app.project_id + app.application_id + app.version">{{ app.name || app.application_id }} · {{ app.version }}</li></ul>
          </section>
          <section v-if="impact.drafts.length">
            <h4>{{ t('customNodes.ui.draftApps') }}</h4>
            <ul><li v-for="app in impact.drafts" :key="app.project_id + app.application_id">{{ app.name }}</li></ul>
          </section>
          <section v-if="impact.runtimes.length">
            <h4>{{ t('customNodes.ui.relatedRuntimes') }}</h4>
            <ul><li v-for="runtime in impact.runtimes" :key="runtime.runtime_id">
              <RouterLink :to="runtimeLink(runtime)">{{ runtime.name }}</RouterLink> · {{ runtimeState(runtime.state) }}
            </li></ul>
          </section>
        </template>
      </template>
      <p v-else>{{ t('customNodes.ui.readOnly') }}</p>
    </div>
    <template #footer>
      <div class="pack-change__actions">
        <Button variant="secondary" @click="close">{{ t('common.close') }}</Button>
        <template v-if="operation">
          <Button v-if="operation.status === 'pending' || operation.status === 'running'" variant="primary" :disabled="submitting || checking" @click="checkResult">{{ t('customNodes.ui.checkResult') }}</Button>
          <Button v-if="unreceived && canWrite" variant="secondary" :disabled="checking" @click="closeUnreceived">{{ t('customNodes.ui.closeUnreceived') }}</Button>
          <Button v-if="operation.status === 'recovery_required'" variant="primary" @click="openDiagnostics">{{ t('customNodes.tabs.diagnostics') }}</Button>
        </template>
        <template v-else-if="canWrite">
          <Button v-if="intent?.action === 'install' ? !!file : !!intent" variant="secondary" :disabled="checking" @click="check">
            {{ t(intent?.action === 'install' && !impact ? 'customNodes.ui.previewZip' : 'customNodes.ui.reviewAgain') }}
          </Button>
          <Button v-if="impact && !preview?.unchanged" variant="primary" :disabled="!canConfirm" @click="submit">
            {{ t(intent?.action === 'install' ? 'customNodes.ui.confirmInstall' : 'customNodes.ui.confirmChange') }}
          </Button>
        </template>
      </div>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useI18n } from 'vue-i18n'

import { ApiError } from '@/shared/api/error'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import {
  closeUnreceivedNodePackOperation, disableNodePack, enableNodePack, getNodePackOperation, installNodePack, previewNodePackChange, previewNodePackInstall,
  reloadNodePacks, rollbackNodePack, type NodePackAction, type NodePackChange, type NodePackInstallPreview, type NodePackImpact, type NodePackOperation,
} from '../services/node-pack-status.service'

type OperationStatus = NodePackOperation['status'] | 'pending'
type PendingOperation = { id: string; action: NodePackAction; packId?: string; version?: string; status: OperationStatus }

const props = defineProps<{
  intent: (NodePackChange & { version?: string }) | null
  canWrite: boolean
  storageKey: string
  packNames: Record<string, string>
}>()
const emit = defineEmits<{ close: []; changed: []; diagnostics: []; pending: [boolean]; available: [boolean] }>()
const { t, te } = useI18n()
const open = ref(false)
const file = ref<File | null>(null)
const preview = ref<NodePackInstallPreview | null>(null)
const impact = ref<NodePackImpact | null>(null)
const operation = ref<PendingOperation | null>(null)
const trusted = ref(false)
const enableAfter = ref(false)
const checking = ref(false)
const submitting = ref(false)
const errorMessage = ref('')
const resultMessage = ref('')
const checkedAt = ref('')
const unreceived = ref(false)
let generation = 0
let operationKey = ''

const title = computed(() => operation.value
  ? t('customNodes.ui.changeImpact')
  : t('customNodes.actions.' + (props.intent?.action ?? 'install')))
const unresolved = computed(() => ['pending', 'running'].includes(operation.value?.status ?? ''))
const resultLabel = computed(() => t('customNodes.ui.' + ({
  pending: 'pending', running: 'inProgress', succeeded: 'success', failed: 'failed',
  failed_restored: 'failedRestored', recovery_required: 'recoveryRequired', not_received: 'notReceived',
}[operation.value?.status ?? 'pending'])))
const canConfirm = computed(() => props.canWrite && !!impact.value && !checking.value && !impact.value.blocked
  && (props.intent?.action !== 'install' || !!(file.value && preview.value && trusted.value && !preview.value.unchanged)))

watch(unresolved, (value) => emit('pending', value), { immediate: true })
watch(operation, (value) => emit('available', value !== null), { immediate: true })
watch(() => props.storageKey, (key) => {
  operationKey = key
  operation.value = restoreOperation(key)
  open.value = false
}, { immediate: true })
watch(() => props.intent, (intent) => {
  if (!intent) return
  open.value = true
  if (unresolved.value) return
  if (operation.value) persist(null, operationKey)
  reset()
  if (intent.action !== 'install') void check()
})

function restoreOperation(key: string): PendingOperation | null {
  if (!key) return null
  try {
    const value = JSON.parse(localStorage.getItem(key) ?? 'null') as PendingOperation | null
    if (!value?.id) return null
    return value.status === 'running' ? { ...value, status: 'pending' } : value
  } catch { return null }
}

function persist(value: PendingOperation | null, key: string): void {
  try {
    if (!key) return
    if (value) localStorage.setItem(key, JSON.stringify(value))
    else localStorage.removeItem(key)
  } catch { /* 内存仍保留结果编号。 */ }
}

function reset(): void {
  generation++
  checking.value = false
  file.value = null
  preview.value = null
  impact.value = null
  operation.value = null
  errorMessage.value = ''
  resultMessage.value = ''
  checkedAt.value = ''
  unreceived.value = false
  trusted.value = false
  enableAfter.value = false
}

function close(): void {
  open.value = false
  if (!unresolved.value) {
    if (operation.value) persist(null, operationKey)
    reset()
  }
  emit('close')
}

function reopen(): void {
  if (operation.value) open.value = true
}
defineExpose({ reopen })

function selectFile(event: Event): void {
  const input = event.target as HTMLInputElement
  file.value = input.files?.[0] ?? null
  preview.value = null
  impact.value = null
  errorMessage.value = ''
  trusted.value = false
  enableAfter.value = false
  if (file.value) void check()
}

async function check(): Promise<void> {
  const intent = props.intent
  const archive = file.value
  if (!props.canWrite || !intent || checking.value || (intent.action === 'install' && !archive)) return
  const attempt = ++generation
  checking.value = true
  errorMessage.value = ''
  impact.value = null
  try {
    if (intent.action === 'install' && archive) {
      const result = await previewNodePackInstall(archive)
      if (attempt !== generation) return
      preview.value = result
      impact.value = result.impact
    } else {
      const result = await previewNodePackChange({ action: intent.action, node_pack_id: intent.node_pack_id, target_version: intent.target_version })
      if (attempt === generation) impact.value = result
    }
  } catch (error) {
    if (attempt === generation) errorMessage.value = error instanceof Error ? error.message : t('customNodes.ui.failed')
  } finally {
    if (attempt === generation) checking.value = false
  }
}

async function submit(): Promise<void> {
  const intent = props.intent
  if (!intent || !impact.value || !canConfirm.value || submitting.value) return
  const operationId = crypto.randomUUID()
  const key = operationKey
  operation.value = { id: operationId, action: intent.action, packId: preview.value?.node_pack_id ?? intent.node_pack_id, version: preview.value?.current_version ?? intent.version, status: 'running' }
  persist(operation.value, key)
  submitting.value = true
  const confirmation = { operation_id: operationId, expected_revision: impact.value.revision }
  try {
    if (intent.action === 'install' && file.value && preview.value) {
      await installNodePack(file.value, enableAfter.value, { ...confirmation, archive_sha256: preview.value.archive_sha256 })
    } else if (intent.action === 'reload') await reloadNodePacks(confirmation)
    else if (intent.action === 'enable' && intent.node_pack_id) await enableNodePack(intent.node_pack_id, confirmation)
    else if (intent.action === 'disable' && intent.node_pack_id) await disableNodePack(intent.node_pack_id, confirmation)
    else if (intent.action === 'rollback' && intent.node_pack_id && intent.target_version) await rollbackNodePack(intent.node_pack_id, intent.target_version, confirmation)
    setResult(operationId, 'succeeded')
    if (operation.value?.id === operationId) persist(operation.value, key)
  } catch (error) {
    await readResult(operationId, key, error)
  } finally {
    submitting.value = false
  }
}

function setResult(id: string, status: OperationStatus): void {
  if (operation.value?.id !== id) return
  operation.value.status = status
  if (!['running', 'pending'].includes(status)) emit('changed')
}

async function readResult(id: string, key: string, requestError?: unknown): Promise<void> {
  try {
    const result = await getNodePackOperation(id)
    applyResult(id, key, result)
  } catch (error) {
    if (operation.value?.id !== id) return
    if (error instanceof ApiError && error.status === 404 && requestError instanceof ApiError && requestError.status >= 400 && requestError.status < 500) {
      persist(null, key)
      operation.value = null
      impact.value = null
      errorMessage.value = requestError.status === 409 ? t('customNodes.ui.staleConfirmation') : requestError.message
      return
    }
    unreceived.value = error instanceof ApiError && error.status === 404
    setResult(id, 'pending')
  }
}

function applyResult(id: string, key: string, result: NodePackOperation): void {
  if (operation.value?.id !== id) return
  checkedAt.value = result.changed_at
  resultMessage.value = result.message || ''
  errorMessage.value = ''
  unreceived.value = false
  setResult(id, result.status)
  persist(operation.value, key)
}

async function closeUnreceived(): Promise<void> {
  const pending = operation.value
  if (!pending || !props.canWrite || checking.value) return
  const key = operationKey
  checking.value = true
  try { applyResult(pending.id, key, await closeUnreceivedNodePackOperation(pending.id, pending.action)) }
  catch (error) { errorMessage.value = error instanceof Error ? error.message : t('customNodes.ui.failed') }
  finally { checking.value = false }
}

async function checkResult(): Promise<void> {
  if (!operation.value || checking.value) return
  checking.value = true
  try { await readResult(operation.value.id, operationKey) }
  finally { checking.value = false }
}

function openDiagnostics(): void {
  close()
  emit('diagnostics')
}
function displayPack(id: string): string { return props.packNames[id] ?? id }
function runtimeState(state: string): string {
  const key = 'startupPage.states.' + state
  return te(key) ? t(key) : state === 'unknown' ? t('customNodes.ui.unknown') : state
}
function runtimeLink(runtime: NodePackImpact['runtimes'][number]): string {
  return '/workflows/apps/' + encodeURIComponent(runtime.application_id) + '?runtime_id=' + encodeURIComponent(runtime.runtime_id)
}
</script>

<style scoped>
.pack-change { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; overflow-wrap: anywhere; }
.pack-change h3, .pack-change h4, .pack-change p, .pack-change ul { margin: 0; }
.pack-change__check, .pack-change__actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pack-change__warning { padding: 10px 12px; border: 1px solid var(--am-warning-border); color: var(--am-warning-text); background: var(--am-warning-surface); border-radius: 6px; }
.pack-change__technical { padding: 10px 12px; border: 1px solid var(--am-border); border-radius: 6px; }
.pack-change summary { cursor: pointer; }
.pack-change li { margin-top: 6px; overflow-wrap: anywhere; }
</style>
