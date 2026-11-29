<template>
  <ConfirmDialog
    v-if="open && !installing && !operation"
    :title="actionLabel"
    :confirm-label="actionLabel"
    :cancel-label="t('common.cancel')"
    :confirm-variant="intent?.action === 'disable' ? 'danger' : 'primary'"
    :show-confirm="canWrite && !impact?.blocked && !impact?.blocker"
    :confirm-disabled="!canConfirm"
    size="medium"
    scroll-body
    @cancel="close"
    @confirm="submit"
  >
    <div class="pack-change">
      <div v-if="intent?.node_pack_id" class="pack-change__target">
        <Package :size="18" aria-hidden="true" />
        <strong>{{ displayPack(intent.node_pack_id) }}</strong>
        <span v-if="intent.version">{{ intent.version }}<template v-if="intent.target_version"> → {{ intent.target_version }}</template></span>
      </div>
      <p v-if="checking" class="muted-note" role="status">{{ t('customNodes.ui.checking') }}</p>
      <InlineError :message="errorMessage" />
      <p v-if="!canWrite">{{ t('customNodes.ui.readOnly') }}</p>
      <NodePackImpactDetails v-else-if="impact" :impact="impact" :pack-names="packNames" :target-id="intent?.node_pack_id" />
    </div>
    <template v-if="canWrite && (errorMessage || impact?.blocked || impact?.blocker)" #leading-actions>
      <Button variant="secondary" :disabled="checking" @click="check">{{ t('customNodes.ui.reviewAgain') }}</Button>
    </template>
  </ConfirmDialog>
  <SideDrawer plain :open="open && (installing || !!operation)" :title="title" :close-label="t('common.close')" panel-class="node-management-drawer" @close="close">
    <div class="pack-change">
      <ol v-if="installing || operation?.action === 'install'" class="pack-change__steps" :aria-label="t('customNodes.actions.install')">
        <li v-for="(label, index) in steps" :key="label" :class="{ 'is-reached': index <= step }" :aria-current="index === step ? 'step' : undefined">
          <span><Check v-if="index < step" :size="14" aria-hidden="true" /><template v-else>{{ index + 1 }}</template></span>
          {{ label }}
        </li>
      </ol>
      <InlineError :message="errorMessage" />
      <NodePackProblemFacts v-if="errorMessage && problemDetails" :details="problemDetails" :pack-names="packNames" />
      <template v-if="operation">
        <div class="pack-change__result" :data-tone="resultTone">
          <component :is="resultIcon" :size="24" aria-hidden="true" />
          <div>
            <h3 role="status">{{ checking ? t('customNodes.ui.checkingResult') : resultLabel }}</h3>
            <p v-if="resultMessage">{{ resultMessage }}</p>
            <p v-else-if="operation.status === 'pending'">{{ t('customNodes.ui.pendingHint') }}</p>
          </div>
        </div>
        <dl class="pack-change__facts">
          <div><dt>{{ t('customNodes.ui.actions') }}</dt><dd>{{ actionLabel }}</dd></div>
          <div v-if="operation.packId"><dt>{{ t('customNodes.fields.nodePacks') }}</dt><dd>{{ displayPack(operation.packId) }}</dd></div>
          <div v-if="operation.version"><dt>{{ t('customNodes.ui.lastVersion') }}</dt><dd>{{ operation.version }}</dd></div>
          <div v-if="operation.currentVersion"><dt>{{ t('customNodes.ui.currentVersion') }}</dt><dd>{{ operation.currentVersion }}</dd></div>
          <div v-if="operation.targetVersion && operation.targetVersion !== operation.currentVersion"><dt>{{ t('customNodes.ui.targetVersion') }}</dt><dd>{{ operation.targetVersion }}</dd></div>
          <div v-if="operation.checkedAt"><dt>{{ t('customNodes.ui.lastChecked') }}</dt><dd>{{ formatSystemDateTime(operation.checkedAt) }}</dd></div>
        </dl>
        <details class="pack-change__technical">
          <summary>{{ t('customNodes.ui.technical') }}<ChevronDown :size="15" aria-hidden="true" /></summary>
          <div><code>{{ operation.id }}</code></div>
        </details>
      </template>
      <template v-else-if="canWrite">
        <FilePicker :model-value="file" :label="t('customNodes.ui.selectedZip')" :description="t('customNodes.ui.zipDropHint')" accept=".zip" icon="archive" :show-label="false" :disabled="checking"
          @update:model-value="selectFile" @rejected="selectFile(null); errorMessage = t('customNodes.ui.zipOnly')" />
        <div v-if="checking" class="pack-change__result" role="status"><LoaderCircle :size="20" class="spin" aria-hidden="true" />{{ t('customNodes.ui.checking') }}</div>
        <section v-if="preview && !checking" class="pack-change__card">
          <h3>{{ t('customNodes.ui.installSummary') }}</h3>
          <dl class="pack-change__facts">
            <div><dt>{{ t('customNodes.fields.nodePacks') }}</dt><dd>{{ preview.display_name }}</dd></div>
            <div><dt>{{ t('customNodes.ui.newVersion') }}</dt><dd>{{ preview.version }}</dd></div>
            <div v-if="preview.current_version"><dt>{{ t('customNodes.ui.currentVersion') }}</dt><dd>{{ preview.current_version }}</dd></div>
            <div><dt>{{ t('customNodes.fields.nodeCount') }}</dt><dd>{{ preview.node_count }}</dd></div>
          </dl>
        </section>
        <section v-if="preview && !checking" class="pack-change__card">
          <h3>{{ t('customNodes.ui.checks') }}</h3>
          <ul class="pack-change__checks">
            <li v-for="item in installChecks" :key="item.label">
              <CircleCheck :size="16" aria-hidden="true" />
              <strong>{{ item.label }}</strong><span v-if="item.value">{{ item.value }}</span>
            </li>
          </ul>
        </section>
        <p v-if="preview?.unchanged" class="pack-change__result" data-tone="success" role="status"><CircleCheck :size="20" aria-hidden="true" />{{ t('customNodes.ui.installUnchanged') }}</p>
        <NodePackImpactDetails v-if="impact && hasInstallImpact && !preview?.unchanged" :impact="impact" :pack-names="packNames" :target-id="preview?.node_pack_id" />
        <fieldset v-if="preview && impact && !preview.unchanged && !impact.blocked" class="pack-change__card">
          <label class="pack-change__check"><input v-model="trusted" type="checkbox" />{{ t('customNodes.ui.trustedSource') }}</label>
          <label class="pack-change__check"><input v-model="enableAfter" type="checkbox" />{{ t('customNodes.ui.enableAfterInstall') }}</label>
        </fieldset>
      </template>
      <p v-else>{{ t('customNodes.ui.readOnly') }}</p>
    </div>
    <template #footer>
      <div class="pack-change__actions">
        <Button variant="secondary" @click="close">{{ t(operation || preview?.unchanged ? 'common.close' : 'common.cancel') }}</Button>
        <template v-if="operation">
          <Button v-if="operation.status === 'pending' || operation.status === 'running'" variant="primary" :disabled="submitting || checking" @click="checkResult">{{ t('customNodes.ui.checkResult') }}</Button>
          <Button v-if="unreceived && canWrite" variant="secondary" :disabled="checking" @click="closeUnreceived">{{ t('customNodes.ui.closeUnreceived') }}</Button>
          <Button v-if="needsDiagnostics" variant="secondary" @click="openDiagnostics">{{ t('customNodes.tabs.diagnostics') }}</Button>
          <Button v-if="operation.status === 'succeeded' && operation.packId" variant="primary" @click="openPack(operation.packId)">{{ t('customNodes.ui.viewPack') }}</Button>
        </template>
        <template v-else-if="canWrite">
          <Button v-if="!preview || impact?.blocked" variant="primary" :disabled="!file || checking" :loading="checking" @click="check">
            {{ t(errorMessage || impact?.blocked ? 'customNodes.ui.reviewAgain' : 'customNodes.ui.previewZip') }}
          </Button>
          <Button v-else-if="!preview.unchanged" variant="primary" :disabled="!canConfirm" @click="submit">
            {{ t(preview.current_version ? 'customNodes.ui.confirmUpgrade' : 'customNodes.ui.confirmInstall') }}
          </Button>
          <Button v-else variant="primary" @click="openPack(preview.node_pack_id)">{{ t('customNodes.ui.viewPack') }}</Button>
        </template>
      </div>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Check, ChevronDown, CircleAlert, CircleCheck, Clock3, LoaderCircle, Package } from '@lucide/vue'
import { useI18n } from 'vue-i18n'

import { ApiError } from '@/shared/api/error'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import NodePackImpactDetails from './NodePackImpactDetails.vue'
import NodePackProblemFacts from './NodePackProblemFacts.vue'
import {
  closeUnreceivedNodePackOperation, disableNodePack, enableNodePack, getNodePackOperation, installNodePack, previewNodePackChange, previewNodePackInstall,
  reloadNodePacks, rollbackNodePack, type NodePackAction, type NodePackChange, type NodePackInstallPreview, type NodePackImpact, type NodePackOperation,
} from '../services/node-pack-status.service'

type OperationStatus = NodePackOperation['status'] | 'pending'
type PendingOperation = {
  id: string
  action: NodePackAction
  packId?: string
  version?: string
  targetVersion?: string
  currentVersion?: string
  checkedAt?: string
  status: OperationStatus
}

const props = defineProps<{
  intent: (NodePackChange & { version?: string }) | null
  canWrite: boolean
  storageKey: string
  packNames: Record<string, string>
}>()
const emit = defineEmits<{ close: []; changed: []; diagnostics: []; pack: [string]; pending: [boolean]; available: [boolean] }>()
const { t } = useI18n()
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
const problemDetails = ref<Record<string, unknown> | null>(null)
const resultMessage = ref('')
const unreceived = ref(false)
let generation = 0
let operationKey = ''

const installing = computed(() => props.intent?.action === 'install')
const actionLabel = computed(() => t('customNodes.actions.' + (operation.value?.action ?? props.intent?.action ?? 'install')))
const title = computed(() => operation.value ? t('customNodes.ui.operationResult') : actionLabel.value)
const steps = computed(() => ['selectArchive', 'checkAndInstall', 'operationResult'].map((key) => t('customNodes.ui.' + key)))
const step = computed(() => operation.value ? 2 : file.value && (preview.value || checking.value || errorMessage.value) ? 1 : 0)
const unresolved = computed(() => ['pending', 'running'].includes(operation.value?.status ?? ''))
const resultLabel = computed(() => operation.value?.status === 'succeeded'
  ? t('customNodes.ui.actionCompleted', { action: actionLabel.value })
  : t('customNodes.ui.' + ({
  pending: 'pending', running: 'inProgress', succeeded: 'success', failed: 'failed',
  failed_restored: 'failedRestored', recovery_required: 'recoveryRequired', not_received: 'notReceived',
}[operation.value?.status ?? 'pending'])))
const needsDiagnostics = computed(() => ['failed', 'failed_restored', 'recovery_required'].includes(operation.value?.status ?? ''))
const hasInstallImpact = computed(() => {
  const result = impact.value
  return !!result && (result.blocked || result.published.length > 0 || result.drafts.length > 0
    || result.runtimes.length > 0 || result.affected_pack_ids.some((id) => id !== preview.value?.node_pack_id))
})
const resultTone = computed(() => operation.value?.status === 'succeeded' ? 'success' : needsDiagnostics.value ? 'danger' : 'neutral')
const resultIcon = computed(() => resultTone.value === 'success' ? CircleCheck : resultTone.value === 'danger' ? CircleAlert
  : operation.value?.status === 'running' ? LoaderCircle : Clock3)
const installChecks = computed(() => {
  const pack = preview.value
  if (!pack) return []
  const compatibility = Object.entries(pack.compatibility).filter(([, value]) => typeof value === 'string' && value)
    .map(([key, value]) => `${key === 'api' ? 'API' : key === 'runtime' ? 'Python' : key} ${value}`).join(' · ')
  return [
    { label: t('customNodes.ui.zipValidated'), value: '' },
    { label: t('customNodes.ui.compatibility'), value: compatibility },
    { label: t('customNodes.fields.dependencies'), value: pack.dependencies.map((dependency) =>
      [dependency.nodePackId && displayPack(dependency.nodePackId), dependency.versionRange].filter(Boolean).join(' ')).join('、')
      || t('customNodes.messages.noDependencies') },
  ]
})
const canConfirm = computed(() => props.canWrite && !!impact.value && !checking.value && !impact.value.blocked && !impact.value.blocker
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
  problemDetails.value = null
  resultMessage.value = ''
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

function selectFile(value: File | File[] | null): void {
  file.value = Array.isArray(value) ? value[0] ?? null : value
  preview.value = null
  impact.value = null
  errorMessage.value = ''
  problemDetails.value = null
  trusted.value = false
  enableAfter.value = false
}

async function check(): Promise<void> {
  const intent = props.intent
  const archive = file.value
  if (!props.canWrite || !intent || checking.value || (intent.action === 'install' && !archive)) return
  const attempt = ++generation
  checking.value = true
  errorMessage.value = ''
  problemDetails.value = null
  impact.value = null
  preview.value = null
  trusted.value = false
  enableAfter.value = false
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
    if (attempt === generation) {
      errorMessage.value = error instanceof Error ? error.message : t('customNodes.ui.failed')
      if (error instanceof ApiError && error.details && typeof error.details === 'object' && !Array.isArray(error.details)) {
        problemDetails.value = error.details as Record<string, unknown>
      }
    }
  } finally {
    if (attempt === generation) checking.value = false
  }
}

async function submit(): Promise<void> {
  const intent = props.intent
  if (!intent || !impact.value || !canConfirm.value || submitting.value) return
  const operationId = crypto.randomUUID()
  const key = operationKey
  const startingVersion = preview.value?.current_version ?? intent.version
  operation.value = {
    id: operationId, action: intent.action, packId: preview.value?.node_pack_id ?? intent.node_pack_id,
    version: startingVersion === '-' ? undefined : startingVersion,
    targetVersion: preview.value?.version ?? intent.target_version,
    checkedAt: new Date().toISOString(), status: 'running',
  }
  persist(operation.value, key)
  submitting.value = true
  const confirmation = { operation_id: operationId, expected_revision: impact.value.revision }
  try {
    let confirmedVersion: string | null | undefined
    if (intent.action === 'install' && file.value && preview.value) {
      confirmedVersion = (await installNodePack(file.value, enableAfter.value, { ...confirmation, archive_sha256: preview.value.archive_sha256 })).version
    } else if (intent.action === 'reload') await reloadNodePacks(confirmation)
    else if (intent.action === 'rollback' && intent.node_pack_id && intent.target_version) {
      confirmedVersion = (await rollbackNodePack(intent.node_pack_id, intent.target_version, confirmation)).version
    } else if (intent.node_pack_id && (intent.action === 'enable' || intent.action === 'disable')) {
      const run = intent.action === 'enable' ? enableNodePack : disableNodePack
      const status = await run(intent.node_pack_id, confirmation)
      confirmedVersion = status.items.find((item) => item.node_pack_id === intent.node_pack_id)?.version
    }
    if (operation.value?.id === operationId) {
      operation.value.currentVersion = confirmedVersion ?? undefined
      operation.value.checkedAt = new Date().toISOString()
    }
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
    const rejected = requestError instanceof ApiError && requestError.status >= 400 && requestError.status < 500
    if (rejected && ((error instanceof ApiError && error.status === 404) || [401, 403].includes(requestError.status))) {
      persist(null, key)
      operation.value = null
      impact.value = null
      preview.value = null
      trusted.value = false
      errorMessage.value = [401, 403].includes(requestError.status) ? t('customNodes.ui.writeDenied')
        : requestError.status === 409 ? `${requestError.message} · ${t('customNodes.ui.staleConfirmation')}` : requestError.message
      return
    }
    unreceived.value = error instanceof ApiError && error.status === 404
    setResult(id, 'pending')
  }
}

function applyResult(id: string, key: string, result: NodePackOperation): void {
  if (operation.value?.id !== id) return
  operation.value.checkedAt = result.changed_at
  operation.value.currentVersion = result.current_version ?? undefined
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
function openPack(packId: string): void {
  close()
  emit('pack', packId)
}
function displayPack(id: string): string { return props.packNames[id] ?? id }
</script>

<style scoped>
.pack-change { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; overflow-wrap: anywhere; }
.pack-change h3, .pack-change h4, .pack-change p, .pack-change ul { margin: 0; }
.pack-change__check, .pack-change__actions, .pack-change__target { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pack-change__actions { width: 100%; justify-content: flex-end; }
.pack-change__target, .pack-change__card, .pack-change__technical, .pack-change__result { padding: 12px 14px; border: 1px solid var(--am-border); border-radius: 8px; }
.pack-change__card { display: grid; gap: 10px; min-inline-size: 0; margin: 0; }
.pack-change__target span, .pack-change__checks span, .pack-change__facts dt { color: var(--am-text-muted); }
.pack-change__result { display: flex; align-items: flex-start; gap: 12px; }
.pack-change__result > svg { flex: none; }
.pack-change__result h3 + p { margin-top: 4px; }
.pack-change__result[data-tone="success"] { color: var(--am-success-text); background: var(--am-success-surface); }
.pack-change__result[data-tone="danger"] { color: var(--am-danger-text); background: var(--am-danger-surface); }
.pack-change__steps { list-style: none; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; margin: 0; padding: 2px 0 6px; }
.pack-change__steps li { position: relative; display: grid; justify-items: center; align-content: start; gap: 6px; text-align: center; color: var(--am-text-muted); }
.pack-change__steps li:not(:last-child)::after { position: absolute; inset: 13px -50% auto calc(50% + 16px); height: 1px; width: calc(100% - 27px); background: var(--am-border); content: ""; }
.pack-change__steps li span { display: grid; place-items: center; width: 26px; height: 26px; border: 1px solid var(--am-border); border-radius: 50%; }
.pack-change__steps li.is-reached span { color: var(--am-success-text); background: var(--am-success-surface); border-color: currentColor; }
.pack-change__steps li[aria-current="step"] { font-weight: 650; color: var(--am-text); }
.pack-change__facts { display: grid; gap: 8px; margin: 0; }
.pack-change__facts > div { display: grid; grid-template-columns: minmax(7rem, 1fr) minmax(0, 2fr); gap: 12px; }
.pack-change__facts dd { margin: 0; }
.pack-change__checks { display: grid; gap: 8px; padding: 0; list-style: none; }
.pack-change__checks li { display: grid; grid-template-columns: 16px auto minmax(0, 1fr); align-items: start; gap: 8px; }
.pack-change__checks svg { color: var(--am-success-text); }
.pack-change__technical { padding: 0; }
.pack-change__technical summary { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 12px; cursor: pointer; }
.pack-change__technical[open] summary svg { transform: rotate(180deg); }
.pack-change__technical > div { padding: 0 12px 12px; }
</style>
