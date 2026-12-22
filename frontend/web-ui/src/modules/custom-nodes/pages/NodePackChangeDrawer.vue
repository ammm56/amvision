<template>
  <SideDrawer plain :open="open" :title="operation ? t('customNodes.ui.operationResult') : t(labelKey(action))"
    :close-label="t('common.close')" panel-class="node-management-drawer" @close="close">
    <div class="change">
      <InlineError :message="error" />
      <template v-if="operation">
        <h3 role="status">{{ t(receipt?.status === 'succeeded' ? 'customNodes.ui.success' : receipt?.status === 'failed' ? 'customNodes.ui.failed' : 'customNodes.ui.pending') }}</h3>
        <p>{{ t('customNodes.managed.operation') }} · {{ operation }}</p>
        <template v-if="receipt">
          <p>{{ t(labelKey(receipt.change.action)) }} · {{ receipt.change.node_pack_id }} · {{ receipt.actor }}</p>
          <p>{{ t('customNodes.managed.generation') }} {{ receipt.generation ?? '—' }} · {{ formatSystemDateTime(receipt.completed_at || receipt.started_at) }}</p>
          <p v-for="part in parts" :key="part">{{ t('customNodes.managed.' + part) }} · {{ receipt.versions[part] || '—' }}</p>
          <p v-if="receipt.registration === 'deferred'">{{ t('customNodes.managed.deferred') }}</p>
          <details><summary>{{ t('customNodes.ui.technical') }}</summary><pre>{{ JSON.stringify(receipt, null, 2) }}</pre></details>
        </template>
        <p v-if="pending" class="muted-note">{{ t('customNodes.ui.pendingHint') }}</p>
        <Button v-if="missing && !busy" @click="forget">{{ t('customNodes.managed.discard') }}</Button>
      </template>
      <template v-else-if="intent">
        <div v-if="action === 'upgrade' && (hasHistory || history)" class="choice">
          <label><input v-model="history" type="radio" :value="false" /> {{ t('customNodes.ui.selectedZip') }}</label>
          <label><input v-model="history" type="radio" :value="true" :disabled="!hasHistory" /> {{ t('customNodes.managed.history') }}</label>
        </div>
        <template v-if="upload">
          <FilePicker :model-value="file" :label="t('customNodes.ui.selectedZip')" accept=".zip"
            :description="t('customNodes.ui.zipDropHint')" @update:model-value="selectFile" />
          <p v-if="distribution && !preview" class="muted-note">{{ t('customNodes.managed.publisher') }} · {{ distribution.publisherId }} / {{ distribution.releaseId }}</p>
          <p v-if="reading">{{ t('customNodes.ui.checking') }}</p>
        </template>
        <template v-if="id && (!upload || distribution)">
          <h3>{{ id }}</h3>
          <div v-for="side in visibleOptions" :key="side.part" class="side">
            <label>
              <input v-model="selected" :data-testid="'pack-' + side.part" type="checkbox" :value="side.part" :disabled="!side.available" />
              {{ t('customNodes.managed.' + side.part) }}
            </label>
            <span>{{ t('customNodes.ui.currentVersion') }} · {{ pack?.[side.part].version || '—' }}</span>
            <span v-if="upload">→ {{ distribution?.[side.part]?.version ?? '—' }}</span>
            <SelectField v-else-if="history && selected.includes(side.part)" :options="side.versions"
              :aria-label="t('customNodes.managed.' + side.part)" :model-value="versions[side.part]"
              @update:model-value="versions[side.part] = String($event)" />
          </div>
          <template v-if="action === 'install'">
            <label><input v-model="enabled" type="checkbox" data-testid="pack-enable-after" /> {{ t('customNodes.ui.enableAfterInstall') }}</label>
            <p v-if="!enabled && selected.some(part => pack?.[part].version)" class="muted-note">{{ t('customNodes.managed.stage') }}</p>
          </template>
          <p v-if="action === 'uninstall'">{{ t('customNodes.managed.uninstallHint') }}</p>
          <p v-if="['uninstall','disable'].includes(action) && selected.includes('backend')">{{ t('customNodes.managed.stopHint') }}</p>
        </template>
        <template v-if="preview">
          <div class="check-heading">
            <h3>{{ t('customNodes.ui.checks') }}</h3>
            <StatusBadge v-if="!preview.blockers.length && !preview.impact.blocked && !preview.warnings.length && !preview.dependency_issues?.length" tone="success">{{ t('customNodes.managed.passed') }}</StatusBadge>
          </div>
          <p v-if="preview.versions.ui && !preview.ui_bound && pairingLabel === 'customNodes.managed.waiting'">{{ t(pairingLabel) }}</p>
          <NodePackImpactDetails :preview="preview" />
          <details class="muted-note technical">
            <summary>{{ t('customNodes.ui.technical') }}</summary>
            <p v-if="distribution">{{ t('customNodes.managed.publisher') }} · {{ distribution.publisherId }} / {{ distribution.releaseId }}</p>
            <p>{{ t('customNodes.managed.generation') }} {{ preview.generation }} · {{ t('customNodes.managed.expires') }} {{ formatSystemDateTime(new Date(preview.expires_at * 1000).toISOString()) }}</p>
            <p>{{ t('customNodes.managed.selectedAfter') }} · {{ t('customNodes.managed.backend') }} {{ preview.versions.backend ?? '—' }} /
              {{ t('customNodes.managed.ui') }} {{ preview.versions.ui ?? '—' }}
              <template v-if="preview.versions.ui"> · {{ t(pairingLabel) }}</template>
            </p>
            <p v-if="preview.archive_sha256">ZIP SHA-256 · {{ preview.archive_sha256 }}</p>
          </details>
          <p v-if="upload && !preview.blockers.length && !preview.impact.blocked" class="muted-note">{{ t('customNodes.managed.trust') }}</p>
        </template>
      </template>
    </div>
    <template #footer>
      <Button @click="close">{{ t('common.close') }}</Button>
      <Button v-if="operation" :loading="busy" @click="query()">{{ t('customNodes.ui.checkResult') }}</Button>
      <template v-else>
        <Button data-testid="pack-preview" :variant="preview ? 'secondary' : 'primary'" :loading="checking" :disabled="!request || !canWrite" @click="check">
          {{ t(preview ? 'customNodes.ui.reviewAgain' : 'customNodes.managed.preview') }}
        </Button>
        <Button v-if="preview" data-testid="pack-confirm" :variant="action === 'uninstall' ? 'danger' : 'primary'" :disabled="!canConfirm" @click="submit">
          {{ t(action === 'install' ? 'customNodes.ui.confirmInstall' : 'customNodes.ui.confirmChange') }}
        </Button>
      </template>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ApiError } from '@/shared/api/error'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import NodePackImpactDetails from './NodePackImpactDetails.vue'
import { inspectArchive, labelKey, operationId, parts, selectable, type Distribution } from '../services/node-pack-change'
import {
  commitNodePackChange, getNodePackOperation, previewNodePackChange,
  type ChangeIntent, type NodePackChange, type NodePackOperation, type NodePackStatusResponse, type Part, type Preview,
} from '../services/node-pack-status.service'

const props = defineProps<{ intent: ChangeIntent | null; status: NodePackStatusResponse | null; canWrite: boolean; storageKey: string }>()
const emit = defineEmits<{ close: []; changed: []; pending: [boolean]; available: [boolean] }>()
const { t } = useI18n()
const open = ref(false)
const history = ref(false)
const file = shallowRef<File>()
const distribution = shallowRef<Distribution>()
const enabled = ref(false)
const selected = ref<Part[]>([])
const versions = ref<Partial<Record<Part, string>>>({})
const preview = shallowRef<Preview>()
const reading = ref(false)
const checking = ref(false)
const busy = ref(false)
const error = ref('')
const operation = ref('')
const receipt = shallowRef<NodePackOperation>()
const missing = ref(false)
const pending = computed(() => !!operation.value && (!receipt.value || receipt.value.status === 'preparing'))
const action = computed(() => props.intent?.action ?? 'install')
const id = computed(() => props.intent?.node_pack_id || distribution.value?.id)
const pack = computed(() => id.value && props.status && Object.hasOwn(props.status.packages, id.value) ? props.status.packages[id.value] : undefined)
const hasHistory = computed(() => parts.some(part => selectable(part, 'upgrade', pack.value)))
const upload = computed(() => action.value === 'install' || (action.value === 'upgrade' && !history.value))
const options = computed(() => parts.map(part => ({
  part,
  available: selectable(part, action.value, pack.value, upload.value ? distribution.value : undefined)
    && (!upload.value || !!distribution.value),
  versions: (action.value === 'upgrade' ? pack.value?.[part].upgrade_versions ?? []
    : Object.keys(pack.value?.[part].versions ?? {}).filter(version => version !== pack.value?.[part].version))
    .map(value => ({ label: value, value })),
})))
const visibleOptions = computed(() => options.value.filter(side =>
  pack.value?.[side.part].version || distribution.value?.[side.part]))
const request = computed<NodePackChange | null>(() => {
  if (!props.intent || !id.value || !selected.value.length || (upload.value && !distribution.value)) return null
  const change: NodePackChange = { node_pack_id: id.value, action: action.value, parts: [...selected.value] }
  if (action.value === 'install') change.enabled = enabled.value
  if (history.value) {
    if (!selected.value.every(part => versions.value[part])) return null
    change.versions = Object.fromEntries(selected.value.map(part => [part, versions.value[part]]))
  }
  return change
})
const canConfirm = computed(() => props.canWrite && !!request.value && !busy.value && !checking.value && !!preview.value
  && !preview.value.blockers.length && !preview.value.impact.blocked)
const pairingLabel = computed(() => {
  if (preview.value?.ui_bound) return 'customNodes.managed.paired'
  const affected = selected.value.includes('ui')
  const disabled = affected && (action.value === 'disable' || (action.value === 'install' && !enabled.value && !pack.value?.ui.version))
  const enabling = affected && (action.value === 'enable' || (action.value === 'install' && enabled.value))
  return disabled || (!enabling && !pack.value?.ui.enabled) ? 'customNodes.status.disabled' : 'customNodes.managed.waiting'
})

let attempt = 0
let fileRead = 0
let expiry: ReturnType<typeof setTimeout> | undefined
let preflight: AbortController | undefined
let disposed = false
function invalidate() {
  attempt++
  // 只取消已作废的预检，提交必须保留操作编号查回执。
  preflight?.abort()
  preflight = undefined
  clearTimeout(expiry)
  checking.value = false
  preview.value = undefined
  error.value = ''
}
function defaults() {
  selected.value = options.value.filter(option => option.available).map(option => option.part)
  versions.value = Object.fromEntries(options.value.map(option => [option.part, option.versions[0]?.value]))
}
watch(request, () => { if (!operation.value) invalidate() }, { flush: 'sync' })
watch(history, useHistory => {
  if (!operation.value && props.intent) {
    // 已切到安装库时，迟到的 ZIP 解析结果不能重置勾选项和预检。
    if (useHistory && reading.value) {
      fileRead++
      reading.value = false
      file.value = undefined
    }
    invalidate()
    defaults()
  }
})
watch(() => props.status?.generation, () => {
  if (operation.value || !props.intent) return
  // 其他工作台切版时，撤销预检但不得扩大用户已选的变更范围。
  invalidate()
  selected.value = selected.value.filter(part => {
    const option = options.value.find(item => item.part === part)
    return option?.available && (!history.value || option.versions.some(item => item.value === versions.value[part]))
  })
  for (const { part, versions: available } of options.value) {
    if (!available.some(item => item.value === versions.value[part])) delete versions.value[part]
  }
  error.value = t('customNodes.ui.staleConfirmation')
})
watch(() => props.intent, intent => {
  if (!intent) return
  open.value = true
  if (pending.value) return
  operation.value = ''
  receipt.value = undefined
  missing.value = false
  history.value = intent.action === 'rollback'
  enabled.value = false
  void selectFile(null)
})
watch(pending, value => emit('pending', value), { immediate: true })
watch(operation, value => emit('available', !!value), { immediate: true })
onBeforeUnmount(() => {
  disposed = true
  fileRead++
  invalidate()
})
function close() {
  open.value = false
  fileRead++
  file.value = undefined
  distribution.value = undefined
  if (!operation.value) invalidate()
  emit('close')
}
function reopen() {
  open.value = true
  if (pending.value && !busy.value) void query()
}
defineExpose({ reopen })

async function selectFile(value: File | File[] | null) {
  const current = ++fileRead
  invalidate()
  file.value = Array.isArray(value) ? value[0] : value ?? undefined
  distribution.value = undefined
  reading.value = !!file.value
  defaults()
  if (!file.value) return
  try {
    const parsed = await inspectArchive(file.value)
    if (disposed || fileRead !== current) return
    if (props.intent?.node_pack_id && props.intent.node_pack_id !== parsed.id) throw new Error()
    distribution.value = parsed
    defaults()
  } catch {
    if (fileRead === current) error.value = t('customNodes.managed.invalidZip')
  } finally {
    if (fileRead === current) reading.value = false
  }
}

async function check() {
  if (!props.canWrite || !request.value || checking.value) return
  invalidate()
  const current = attempt
  checking.value = true
  const controller = preflight = new AbortController()
  try {
    const result = await previewNodePackChange(request.value, upload.value ? file.value : undefined, controller.signal)
    if (disposed || attempt !== current) return
    if (result.generation !== props.status?.generation) {
      error.value = t('customNodes.ui.staleConfirmation')
      emit('changed')
      return
    }
    preview.value = result
    expiry = setTimeout(() => {
      invalidate()
      error.value = t('customNodes.ui.staleConfirmation')
    }, Math.max(0, result.expires_at * 1000 - Date.now()))
  } catch (cause) {
    if (attempt === current) error.value = message(cause)
  } finally {
    if (attempt === current) checking.value = false
    if (preflight === controller) preflight = undefined
  }
}

function message(cause: unknown) {
  if (cause instanceof ApiError) {
    const details = cause.details as Record<string, unknown> | undefined
    const reason = details?.reason
    if (reason === 'revision_changed') return t('customNodes.ui.staleConfirmation')
    if (typeof reason === 'string' && ['incomplete_dependency', 'selection_integrity', 'immutable_version',
      'registration_failed', 'registration_timeout'].includes(reason)) {
      return [t('customNodes.' + reason), details?.provider, details?.node_pack_id,
        details?.part === 'ui' || details?.part === 'backend' ? t('customNodes.managed.' + details.part) : '',
        details?.version].filter(value => typeof value === 'string' && value).join(' · ')
    }
    if (reason === 'invalid_distribution' && typeof details?.issue === 'string') {
      return [cause.message, details.issue].join(' · ')
    }
  }
  return cause instanceof Error ? cause.message : t('customNodes.ui.failed')
}
function persist(id: string) {
  if (!props.storageKey) return
  try {
    if (id) localStorage.setItem(props.storageKey, id)
    else if (localStorage.getItem(props.storageKey) === operation.value) localStorage.removeItem(props.storageKey)
  } catch { /* 禁用本地存储时仅保留本页内的操作编号。 */ }
}
function forget() {
  persist('')
  operation.value = ''
  close()
  emit('changed')
}
function apply(result: NodePackOperation) {
  if (disposed || result.operation_id !== operation.value) return
  const wasPending = pending.value
  receipt.value = result
  missing.value = false
  if (wasPending && !pending.value) {
    // 保留本页回执，避免每次重新打开管理页都广播一次已经完成的变更。
    persist('')
    emit('changed')
  }
}

async function query(submitError?: unknown) {
  if (!operation.value || disposed || busy.value) return
  busy.value = true
  missing.value = false
  try {
    apply(await getNodePackOperation(operation.value))
    if (receipt.value?.status === 'succeeded') error.value = ''
  } catch (cause) {
    if (disposed) return
    missing.value = cause instanceof ApiError && cause.status === 404
    if (missing.value && submitError instanceof ApiError && [400,401,403,404,409,413,422].includes(submitError.status)) {
      persist('')
      operation.value = ''
      invalidate()
      error.value = message(submitError)
      if (submitError.status === 409) emit('changed')
    } else error.value = message(cause)
  } finally {
    busy.value = false
  }
}
async function submit() {
  if (!request.value || !preview.value || !canConfirm.value || operation.value) return
  if (Date.now() >= preview.value.expires_at * 1000) {
    invalidate()
    error.value = t('customNodes.ui.staleConfirmation')
    return
  }
  clearTimeout(expiry)
  operation.value = operationId()
  persist(operation.value)
  busy.value = true
  try {
    apply(await commitNodePackChange(request.value, operation.value, preview.value.expected_revision, upload.value ? file.value : undefined))
  } catch (cause) {
    error.value = message(cause)
    busy.value = false
    await query(cause)
  } finally {
    busy.value = false
  }
}

try {
  const id = props.storageKey && localStorage.getItem(props.storageKey)
  if (id && /^[a-f0-9-]{36}$/i.test(id)) {
    operation.value = id
    void query()
  }
} catch { /* 存储不可用不影响本次操作。 */ }
</script>

<style scoped>
.change { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; overflow-wrap: anywhere; }
.check-heading { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; }
.change :is(h3, p) { margin: 0; }
.change summary { cursor: pointer; }
.technical p { margin-top: 6px; }
.change pre { white-space: pre-wrap; }
.choice, .side, .change label { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.side { justify-content: space-between; border-bottom: 1px solid var(--am-border); padding-bottom: 10px; }
.side label { min-width: 7rem; }
.side span { color: var(--am-text-muted); }
</style>
