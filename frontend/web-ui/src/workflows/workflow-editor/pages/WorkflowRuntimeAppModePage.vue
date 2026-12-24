<template>
  <section class="runtime-app-mode">
    <header class="runtime-app-mode__toolbar">
      <div>
        <strong :title="appMode?.title || snapshot?.display_name">{{ appMode?.title || snapshot?.display_name || t('workflowEditor.appMode.title') }}</strong>
      </div>
      <span class="runtime-app-mode__connection" role="status" aria-live="polite">
        {{ t(`workflowEditor.runtimePreview.${status}`) }}
      </span>
      <span v-if="lastRun" class="runtime-app-mode__result">
        <strong>{{ t('workflowEditor.appMode.runtimeResult') }}</strong>
        <span>{{ runStateLabel }}</span>
        <time :datetime="lastRun.finished_at">{{ formatSystemDateTime(lastRun.finished_at) }}</time>
      </span>
      <div class="runtime-app-mode__actions">
        <WorkflowAppModeInputPanel v-if="snapshot && appMode && canInvoke && !inputs.length" v-bind="inputPanel" @run="invoke" />
        <PreviewGroupSelect :groups="snapshot?.execution_groups" :model-value="groupId" @select="switchGroup" />
        <Button variant="secondary" :disabled="loading" @click="load(runtimeId)">{{ t('common.refresh') }}</Button>
        <Button v-if="snapshot && canAccessPage(sessionStore.currentUser, 'workflow-monitor')" variant="secondary" @click="router.push(`/workflows/runtime/${encodeURIComponent(runtimeId)}/monitor`)">{{ t('workflowEditor.runtimePreview.title') }}</Button>
        <Button v-if="snapshot && canAccessPage(sessionStore.currentUser, 'workflow-apps')" variant="secondary" @click="router.push(`/workflows/apps/${snapshot.application_id}`)">{{ t('workflowEditor.runtimePreview.back') }}</Button>
      </div>
    </header>
    <PageLoading v-if="loading && !snapshot" />

    <p v-if="error || invokeError" role="alert" class="runtime-app-mode__error">{{ invokeError || error }}</p>
    <small v-else-if="appMode && canInvoke && connected && !invokeReady" role="status">{{ unavailable(invokeStatus) }}</small>
    <small v-else-if="appMode && canInvoke && missingInputs.length" role="status">
      {{ t('workflowEditor.editor.missingInputs') }} · {{ missingInputs.join('、') }}
    </small>
    <p v-if="snapshot && !appMode" class="runtime-app-mode__empty">{{ t('workflowEditor.appMode.notConfigured') }}</p>

    <div
      v-if="snapshot && appMode"
      class="runtime-app-mode__body"
      :class="{
        'runtime-app-mode__body--without-inputs': inputs.length === 0,
        'runtime-app-mode__body--read-only': !canInvoke,
      }"
    >
      <WorkflowAppModeInputPanel v-if="canInvoke && inputs.length" v-bind="inputPanel" @run="invoke" />
      <main>
        <WorkflowAppModeDisplayGrid
          :key="widgetSession"
          :config="appMode"
          :widgets="widgets"
          :current-runs="currentRuns"
          :enabled-entries="enabledEntries"
          :disabled-reasons="disabledReasons"
          :pending="pending"
          :sent="sent"
          @send="send"
          :displays="displays.previewNodeDisplays.value"
          :node-titles="displayNodeTitles"
          :has-run="Boolean(lastRun)"
          @open-display="displays.openPreviewDisplayViewer"
          @open-image="displays.openImageViewer"
        />
      </main>
    </div>

    <WorkflowPreviewViewers
      :image="displays.activeImageViewer.value"
      :table="displays.activePreviewTable.value"
      :json="displays.activePreviewJson.value"
      preview-disabled
      @close-image="displays.closeImageViewer"
      @close-table="displays.closePreviewTableViewer"
      @close-json="displays.closePreviewJsonViewer"
    />
  </section>
</template>

<script setup lang='ts'>
import { displayRole } from '../node-roles'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '@/shared/api/error'
import { useSessionStore } from '@/app/stores/session.store'
import { canAccessPage, canInvokeWorkflow } from '@/platform/auth/page-access'
import { hasScope } from '@/platform/auth/permissions'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'

import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import { resolveContribution } from '@/platform/extensions/runtime'
import WorkflowAppModeDisplayGrid from '../components/WorkflowAppModeDisplayGrid.vue'
import WorkflowAppModeInputPanel from '../components/WorkflowAppModeInputPanel.vue'
import WorkflowPreviewViewers from '../components/WorkflowPreviewViewers.vue'
import { useWorkflowAppModeInputs } from '../app-mode/useWorkflowAppModeInputs'
import PreviewGroupSelect from '../project/PreviewGroupSelect.vue'
import { useRuntimePreview } from '../preview/useRuntimePreview'
import { readWorkflowInputLabel } from '../preview/workflow-input-labels'
import { admissionMessages } from '../project/admission-messages'
import { getWorkflowRuntimeStatus, type EntryAdmission, invokeWorkflowAppRuntime, sendWorkflowWidgetEvent } from '../services/workflow-runtime.service'
import { buildWorkflowAppModeDisplayCandidates, orderWorkflowAppContractInputs, type RuntimeWidget } from '../app-mode/workflow-app-mode'
import type { WorkflowGraphNode } from '../types'

const sessionStore = useSessionStore()
const route = useRoute()
const router = useRouter()
const { t } = useI18n()


const PREVIEW_NODE_LABELS: Record<string, { key: string; defaultTitle: string }> = {
  'image-preview': { key: 'workflowEditor.appMode.previewImage', defaultTitle: 'Image Preview' },
  'value-preview': { key: 'workflowEditor.appMode.previewValue', defaultTitle: 'Value Preview' },
  'table-preview': { key: 'workflowEditor.appMode.previewTable', defaultTitle: 'Table Preview' },
  'frame-window-preview': { key: 'workflowEditor.appMode.previewFrameWindow', defaultTitle: 'Frame Window Preview' },
}

const LOCALIZED_RUN_STATES = new Set(['queued', 'running', 'paused', 'succeeded', 'failed', 'timed_out', 'cancelled'])

const runtimeId = computed(() => String(route.params.workflowRuntimeId || ''))
const { snapshot, error, loading, status, lastRun, displays, load, groupId, switchGroup } = useRuntimePreview()
const appMode = computed(() => {
  const config = snapshot.value?.app_mode
  if (!config || !groupId.value || !routes.value?.length) return config ?? null
  const visible = new Set(routes.value.filter(r => r.group_id === groupId.value).flatMap(r => r.node_ids))
  return { ...config, displays: config.displays.filter(d => visible.has(d.node_id)) }
})
const routes = computed(() => snapshot.value?.contract.entry_routes_v2)
const invokeRoute = computed(() => routes.value?.find(row => row.kind === 'invoke'))
const canInvoke = computed(() => canInvokeWorkflow(sessionStore.currentUser) && (!routes.value
  || Boolean(invokeRoute.value && (!groupId.value || invokeRoute.value.group_id === groupId.value))))
const inputs = computed(() => orderWorkflowAppContractInputs(
  snapshot.value?.application,
  snapshot.value?.contract,
).filter(input => !routes.value || invokeRoute.value?.inputs.includes(input.binding_id)))
const inputLabels = computed<Record<string, string>>(() => Object.fromEntries(
  inputs.value.map((input) => [input.binding_id, resolveInputLabel(input.binding_id, input.template_port_id)]),
))
const displayNodeTitles = computed<Record<string, string>>(() => Object.fromEntries(
  (snapshot.value?.template.nodes ?? []).map((node) => [node.node_id, resolveNodeTitle(node)]),
))
const runStateLabel = computed(() => {
  const state = lastRun.value?.state ?? ''
  return LOCALIZED_RUN_STATES.has(state) ? t(`tasks.status.${state}`) : humanizeIdentifier(state)
})
const inputForm = useWorkflowAppModeInputs()
const inputStates = inputForm.states
const missingInputs = computed(() => inputs.value
  .filter(input => input.required && !inputForm.hasValue(input))
  .map(input => inputLabels.value[input.binding_id] || input.binding_id))
const invoking = ref(false)
const invokeError = ref('')
let invocationGeneration = 0
let inputIdentity = ''
let disposed = false

const widgets = computed(() => {
  const target = snapshot.value
  const result: Record<string, RuntimeWidget> = Object.create(null)
  if (!target) return result
  const definitions = new Map(target.node_definitions?.map(d => [d.node_type_id, d]))
  for (const item of buildWorkflowAppModeDisplayCandidates(target.template.nodes, definitions, target.template.edges)) {
    if (!item.widget || !item.node_type_id) continue
    const widget: RuntimeWidget = item.widget
    const binding = resolveContribution('appWidget', item.node_type_id)
    if (binding && binding.packId === definitions.get(item.node_type_id)?.node_pack_id
      && target.package_digests?.[binding.packId] === binding.backendDigest) {
      widget.extension = { binding, projectId: target.project_id, nodeId: item.node_id,
        send: value => send(item.node_id, value) }
    }
    result[item.node_id] = widget
  }
  return result
})
const pending = ref('')
const inputPanel = computed(() => ({
  inputs: inputs.value,
  labels: inputLabels.value,
  states: inputStates.value,
  running: invoking.value,
  disabled: !invokeReady.value || Boolean(pending.value) || missingInputs.value.length > 0
    || snapshot.value?.observed_state !== 'running' || !snapshot.value.active,
}))
const sent = ref('')
const connected = computed(() => ['waiting', 'live'].includes(status.value))
const widgetSession = computed(() => JSON.stringify([runtimeId.value, snapshot.value?.workflow_app_version_id,
  snapshot.value?.runtime_generation, snapshot.value?.worker_instance_id, groupId.value, connected.value]))
// 每个可见操作页只读一份入口快照，最终准入仍由服务端判断。
const { t: label, te: known } = useI18n({ useScope: 'local', messages: admissionMessages })
const entries = ref<EntryAdmission[]>([])
const interruptedRuns = ref(new Map<string, string | undefined>())
const invokeStatus = computed(() => entries.value.find(e => e.kind === 'invoke'
  && (!invokeRoute.value || e.entry_id === invokeRoute.value.entry_id)))
const invokeReady = computed(() => accepts(invokeStatus.value))
function accepts(entry?: EntryAdmission) {
  return Boolean(entry?.can_accept && entry.ready && !entry.busy)
}
function unavailable(entry?: EntryAdmission) {
  return label(entry?.reason && known(entry.reason) ? entry.reason : 'unavailable')
}
const disabledReasons = computed(() => {
  const reasons = new Map<string, string>()
  for (const route of routes.value ?? []) {
    if (route.kind !== 'sdk') continue
    const entry = entries.value.find(e => e.kind === 'sdk' && e.entry_id === route.entry_id)
    if (!accepts(entry)) reasons.set(route.entry_id, unavailable(entry))
  }
  return reasons
})
watch([widgetSession, () => snapshot.value?.active, () => snapshot.value?.observed_state,
  () => hasScope(sessionStore.currentUser, 'workflows:read'), () => canInvokeWorkflow(sessionStore.currentUser)], (_, __, cleanup) => {
  entries.value = []
  const target = snapshot.value
  if (!connected.value || !target?.active || target.observed_state !== 'running'
    || target.workflow_runtime_id !== runtimeId.value || !hasScope(sessionStore.currentUser, 'workflows:read')) return
  const controller = new AbortController()
  let timer: number | undefined
  let sequence = 0
  async function refresh() {
    const ticket = ++sequence
    window.clearTimeout(timer)
    if (document.hidden) { entries.value = []; return }
    try {
      const result = await getWorkflowRuntimeStatus(target!.project_id, target!.workflow_runtime_id,
        AbortSignal.any([controller.signal, AbortSignal.timeout(3000)]))
      if (ticket !== sequence || controller.signal.aborted) return
      entries.value = result.runtime_generation === target!.runtime_generation
        && result.workflow_runtime_revision_id === target!.workflow_runtime_revision_id ? result.entries : []
    } catch {
      if (ticket === sequence && !controller.signal.aborted) entries.value = []
    }
    if (ticket === sequence && !controller.signal.aborted) timer = window.setTimeout(refresh, 1500)
  }
  document.addEventListener('visibilitychange', refresh)
  cleanup(() => {
    controller.abort()
    window.clearTimeout(timer)
    document.removeEventListener('visibilitychange', refresh)
  })
  void refresh()
}, { immediate: true, flush: 'sync' })
let actionGeneration = 0
watch(widgetSession, () => {
  actionGeneration++
  interruptedRuns.value.clear()
  pending.value = sent.value = ''
}, { flush: 'sync' })
// 设备断开后可能不再产生执行帧。按入口清除读数，恢复就绪本身不能让旧帧再次生效。
watch([entries, lastRun], ([states, frame]) => {
  for (const route of routes.value ?? []) {
    const entry = states.find(e => e.kind === route.kind && e.entry_id === route.entry_id)
    // 刚切入已掉线的组时还没有执行帧。等待首次状态响应期间不误报中断。
    if (entry?.ready || (!entry && !frame)) continue
    for (const id of route.node_ids) {
      // 交互控件也可能显示计算结果。只废弃回传值，保留控件内未提交的输入。
      if (widgets.value[id]) interruptedRuns.value.set(id, frame?.workflow_run_id)
      if (sent.value === id) sent.value = ''
    }
  }
})
// 同一入口无输出时清空旧值，其他独立入口的读数保留采样时间。
const currentRuns = computed(() => {
  const frame = lastRun.value
  const result = new Map<string, string>()
  if (!connected.value) return result
  if (frame) {
    const route = routes.value?.find(r =>
      (['start', 'stop', 'invoke'].includes(r.kind) ? r.kind : `${r.kind}:${r.entry_id}`) === frame.entry_key)
    for (const id of route?.node_ids ?? Object.keys(widgets.value)) {
      result.set(id, frame.state === 'succeeded' && !frame.display_error ? frame.workflow_run_id : 'failed')
    }
  }
  for (const [id, invalidated] of interruptedRuns.value) {
    if (invalidated === frame?.workflow_run_id) result.set(id, 'failed')
  }
  return result
})
const enabledEntries = computed(() => {
  const target = snapshot.value
  const enabled = new Set<string>()
  if (invoking.value || !connected.value || loading.value || !target?.active || target.observed_state !== 'running'
    || !target.worker_instance_id || target.workflow_runtime_id !== runtimeId.value
    || !canInvokeWorkflow(sessionStore.currentUser)) return enabled
  for (const route of routes.value ?? []) {
    if (route.kind === 'sdk' && !disabledReasons.value.has(route.entry_id) && (!groupId.value || route.group_id === groupId.value)
      && route.node_ids.some(id => widgets.value[id]?.entryId === route.entry_id)) enabled.add(route.entry_id)
  }
  return enabled
})

async function send(nodeId: string, value: string | number | boolean): Promise<boolean> {
  const target = snapshot.value
  const entry = widgets.value[nodeId]?.entryId
  if (disposed || !target || pending.value || !entry || !enabledEntries.value.has(entry)
    || !appMode.value?.displays.some(d => d.node_id === nodeId)) return false
  const current = ++actionGeneration
  pending.value = nodeId
  sent.value = invokeError.value = ''
  try {
    const run = await sendWorkflowWidgetEvent(runtimeId.value, target, entry, value)
    if (disposed || current !== actionGeneration || !canInvokeWorkflow(sessionStore.currentUser)) return false
    if (run.state === 'succeeded') {
      sent.value = nodeId
      return true
    }
    invokeError.value = run.error?.message || t(`tasks.status.${run.state}`)
  } catch (cause) {
    if (disposed || current !== actionGeneration) return false
    invokeError.value = cause instanceof Error ? cause.message : String(cause)
    if (cause instanceof ApiError && cause.status === 403) await sessionStore.refreshPermissions()
  } finally {
    if (current === actionGeneration) pending.value = ''
  }
  return false
}

function invalidateInvocation(): void {
  invocationGeneration += 1
  invoking.value = false
  invokeError.value = ''
}

// 切组后旧请求仍由原组执行，不能让迟到的回执阻塞新组或覆盖新组错误。
watch(groupId, invalidateInvocation, { flush: 'sync' })
watch(runtimeId, (id) => {
  invalidateInvocation()
  inputIdentity = ''
  inputForm.initialize([])
  void load(id)
}, { immediate: true, flush: 'sync' })
watch(
  snapshot,
  (value) => {
    if (!value || value.workflow_runtime_id !== runtimeId.value) return
    const identity = JSON.stringify([value.workflow_runtime_id, value.workflow_runtime_revision_id, value.workflow_app_version_id])
    if (identity === inputIdentity) return
    inputIdentity = identity
    invalidateInvocation()
    inputForm.initialize(inputs.value)
  },
  { immediate: true, flush: 'sync' },
)
onBeforeUnmount(() => { disposed = true; invocationGeneration += 1 })

function resolveInputLabel(bindingId: string, templatePortId: string): string {
  const templateInput = snapshot.value?.template.template_inputs.find((input) => input.input_id === templatePortId)
  return readWorkflowInputLabel(bindingId, templateInput?.display_name, (key) => t(key))
}

function resolveNodeTitle(node: WorkflowGraphNode): string {
  const definition = snapshot.value?.node_definitions?.find(item => item.node_type_id === node.node_type_id)
  if (widgets.value[node.node_id]) return readText(node.ui_state?.title) || readText(node.parameters.title) || definition?.display_name || node.node_id
  const localized = PREVIEW_NODE_LABELS[displayRole(node.node_type_id, definition)]
  const definitionTitle = readText(definition?.display_name)
  const configuredTitle = readText(node.ui_state.title) || readText(node.parameters.title)
  if (configuredTitle && configuredTitle !== localized?.defaultTitle && configuredTitle !== definitionTitle) {
    return configuredTitle
  }
  if (localized) return t(localized.key)
  return configuredTitle || definitionTitle || humanizeIdentifier(node.node_type_id)
}

function readText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function humanizeIdentifier(value: string): string {
  const leaf = value.split('.').filter(Boolean).at(-1) || value
  return leaf.replace(/[_-]+/g, ' ').replace(/\b\w/g, (character) => character.toUpperCase()).trim()
}

async function invoke(): Promise<void> {
  const target = snapshot.value
  if (disposed || inputPanel.value.disabled || !canInvoke.value || !target || target.workflow_runtime_id !== runtimeId.value || !appMode.value || invoking.value) return
  const generation = ++invocationGeneration
  const isCurrent = () => !disposed && invocationGeneration === generation && runtimeId.value === target.workflow_runtime_id
  invoking.value = true
  invokeError.value = ''
  try {
    const payload = await inputForm.build(inputs.value)
    if (!isCurrent() || !invokeReady.value || !canInvoke.value || !snapshot.value?.active || snapshot.value.observed_state !== 'running'
      || snapshot.value.runtime_generation !== target.runtime_generation || snapshot.value.worker_instance_id !== target.worker_instance_id) return
    const run = await invokeWorkflowAppRuntime(target.workflow_runtime_id, {
      ...payload,
      target,
      executionMetadata: { workflow_run_record_mode: 'none' },
    })
    // 调用回执独立于有界预览，进程恢复或显示失败不能吞掉执行错误。
    if (isCurrent() && ['failed', 'timed_out', 'cancelled'].includes(run.state)) {
      invokeError.value = run.error?.message || t(`tasks.status.${run.state}`)
    }
  } catch (cause) {
    if (!isCurrent()) return
    invokeError.value = cause instanceof Error ? cause.message : String(cause)
    if (cause instanceof ApiError && cause.status === 403) await sessionStore.refreshPermissions()
  } finally {
    if (isCurrent()) invoking.value = false
  }
}
</script>

<style scoped>
.runtime-app-mode {
  --graph-node-padding-x: 0;
  --graph-line: var(--am-graph-node-border);
  --graph-panel: var(--am-graph-panel);
  --graph-panel-soft: var(--am-graph-panel-soft);
  --graph-text: var(--am-graph-text);
  --graph-text-strong: var(--am-graph-text-strong);
  --graph-muted: var(--am-graph-text-muted);
  --graph-accent: var(--am-graph-selected);

  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  gap: var(--am-space-md);
  padding: var(--am-space-lg);
  overflow: hidden;
  background: var(--am-page);
  color: var(--am-text);
}

.runtime-app-mode__toolbar {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--am-space-xl);
  min-height: 58px;
  padding: var(--am-space-md) var(--am-space-lg);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}

.runtime-app-mode__toolbar > div:first-child { min-width: 0; flex: 1 1 130px; }
.runtime-app-mode__toolbar > div:first-child > strong {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--am-text-strong);
  font-size: 17px;
}

.runtime-app-mode__result {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--am-space-sm);
  color: var(--am-text-muted);
  font-size: 13px;
}

.runtime-app-mode__result strong {
  color: var(--am-text);
}

.runtime-app-mode__result span::after {
  content: '\00b7';
  margin-left: var(--am-space-sm);
  color: var(--am-text-disabled);
}

.runtime-app-mode__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--am-space-sm);
  margin-left: auto;
}

.runtime-app-mode__body {
  display: grid;
  flex: 1 1 auto;
  grid-template-columns: clamp(280px, 26vw, 360px) minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
  gap: var(--am-space-lg);
  min-height: 0;
  overflow: hidden;
}

.runtime-app-mode__connection {
  color: var(--am-text-muted);
  font-size: 13px;
}

.runtime-app-mode__body--without-inputs,
.runtime-app-mode__body--read-only {
  grid-template-columns: minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
}

.runtime-app-mode__body > main {
  display: grid;
  gap: var(--am-space-md);
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.runtime-app-mode__error,
.runtime-app-mode__empty {
  margin: 0;
  padding: var(--am-space-md) var(--am-space-lg);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}

.runtime-app-mode__empty {
  color: var(--am-text-muted);
}

.runtime-app-mode__error {
  border-color: var(--am-danger-border);
  background: var(--am-danger-surface);
  color: var(--am-danger-text);
}

@media (max-height: 800px), (max-width: 1280px) {
  .runtime-app-mode { padding: var(--am-space-md); }
  .runtime-app-mode__toolbar { gap: 8px 14px; padding: 8px 12px; }
  .runtime-app-mode__body { gap: var(--am-space-md); }
}
@media (max-width: 780px), (max-width: 960px) and (orientation: portrait) {
  .runtime-app-mode__body {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(160px, auto) minmax(320px, 1fr);
    overflow-y: auto;
  }

  .runtime-app-mode__body--without-inputs,
  .runtime-app-mode__body--read-only {
    grid-template-rows: minmax(320px, 1fr);
  }

  .runtime-app-mode__body:not(.runtime-app-mode__body--without-inputs):not(.runtime-app-mode__body--read-only) > .app-mode-inputs {
    max-height: min(32dvh, 280px);
  }
}
</style>
