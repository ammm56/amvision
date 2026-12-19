<template>
  <SideDrawer
    :open="source !== null" :title="t('triggerSources.detailTitle')" :close-label="t('common.close')" size="compact"
    panel-class="trigger-source-detail-panel" plain @close="$emit('close')"
  >
    <template v-if="source">
      <header class="trigger-detail__identity">
        <h3>{{ source.display_name || source.trigger_source_id }}</h3>
        <StatusBadge :tone="stateTone" with-dot>{{ stateLabel }}</StatusBadge>
      </header>
      <p v-if="previousState" class="trigger-detail__previous">{{ label('previousState', { state: previousState }) }}</p>
      <InlineError :message="error" />

      <TabsRoot :model-value="tab" @update:model-value="selectTab">
        <TabsList class="trigger-detail__tabs" :aria-label="t('triggerSources.detailTitle')">
          <TabsTrigger value="overview">{{ label('overview') }}</TabsTrigger>
          <TabsTrigger value="configuration">{{ label('configuration') }}</TabsTrigger>
          <TabsTrigger value="diagnostics">{{ label('diagnostics') }}</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" class="trigger-detail__sections">
          <StartupPolicyField kind="triggers" :project-id="source.project_id" :resource-id="source.trigger_source_id" />
          <section>
            <h4>{{ label('basic') }}</h4>
            <dl class="trigger-detail__fields">
              <dt>{{ t('triggerSources.fields.kind') }}</dt><dd>{{ kindLabel }}</dd>
              <dt>{{ label('application') }}</dt>
              <dd><RouterLink v-if="appPath && source.application_summary?.display_name" class="trigger-detail__link" :to="appPath">{{ source.application_summary.display_name }}</RouterLink><span v-else>{{ label('unavailable') }}</span></dd>
              <dt>{{ t('triggerSources.fields.runtimeInstance') }}</dt>
              <dd>
                <RouterLink v-if="appPath && source.runtime_summary?.display_name" class="trigger-detail__link" :to="appPath">{{ source.runtime_summary.display_name }}</RouterLink>
                <span v-else>{{ label('unavailable') }}</span>
                <StatusBadge v-if="source.runtime_summary?.observed_state === 'stopped'" class="trigger-detail__runtime-status">{{ label('stopped') }}</StatusBadge>
              </dd>
              <dt>{{ label('version') }}</dt><dd>{{ version || label('unavailable') }}</dd>
              <dt>{{ t('triggerSources.fields.triggeredAt') }}</dt><dd>{{ triggerTime }}</dd>
              <dt>{{ label('checkedAt') }}</dt><dd>{{ checkedAt ? formatSystemDateTime(checkedAt) : label('unavailable') }}</dd>
            </dl>
          </section>
          <section>
            <h4>{{ label('counters') }}</h4>
            <dl class="trigger-detail__counters">
              <div v-for="item in counters" :key="item.field"><dt>{{ label(item.label) }}</dt><dd :class="{ 'is-warning': item.highlight }">{{ item.value }}</dd></div>
            </dl>
          </section>
          <section>
            <h4>{{ t('triggerSources.fields.lastError') }}</h4>
            <p>{{ diagnostic ? extra(diagnostic.key) : checkedAt && !error ? label('none') : label('unavailable') }}</p>
          </section>
          <IntegrationDisclosure :title="label('technical')">
            <dl class="trigger-detail__fields">
              <dt>{{ t('triggerSources.fields.triggerSourceId') }}</dt>
              <dd>{{ source.trigger_source_id }} <button type="button" class="trigger-detail__copy" :aria-label="label('copyId')" @click="copy(source.trigger_source_id)"><Copy :size="14" /></button></dd>
              <dt>{{ label('runtimeId') }}</dt>
              <dd>{{ source.workflow_runtime_id }} <button type="button" class="trigger-detail__copy" :aria-label="label('copyRuntimeId')" @click="copy(source.workflow_runtime_id)"><Copy :size="14" /></button></dd>
              <dt>{{ t('workflowEditor.appDetail.fields.updatedAt') }}</dt><dd>{{ formatSystemDateTime(source.updated_at) }}</dd>
            </dl>
          </IntegrationDisclosure>
        </TabsContent>

        <TabsContent value="configuration" class="trigger-detail__sections">
          <section>
            <div class="trigger-detail__section-heading">
              <h4>{{ label('access') }}</h4>
              <Button v-if="canEdit" size="sm" :disabled="stateBlocked || loading" @click="emit('edit')"><Pencil :size="14" />{{ t('triggerSources.configuration.edit') }}</Button>
            </div>
            <dl class="trigger-detail__fields">
              <dt>{{ t('triggerSources.fields.kind') }}</dt><dd>{{ kindLabel }}</dd>
              <template v-for="field in transportFields" :key="field.name">
                <dt>{{ field.name }}</dt>
                <dd>{{ field.value }} <button v-if="field.copy" type="button" class="trigger-detail__copy" :aria-label="label('copyField', { field: field.name })" @click="copy(field.value)"><Copy :size="14" /></button></dd>
              </template>
            </dl>
          </section>
          <IntegrationDisclosure :title="label('inputMapping')" :count="Object.keys(source.input_binding_mapping).length" :group="configurationGroup">
            <dl v-if="Object.keys(source.input_binding_mapping).length" class="trigger-detail__fields">
              <template v-for="(mapping, name) in source.input_binding_mapping" :key="name">
                <dt>{{ name }}</dt><dd>{{ mapping.source || formatValue(mapping.value) || label('unavailable') }}</dd>
              </template>
            </dl>
            <p v-else>{{ label('none') }}</p>
          </IntegrationDisclosure>
          <IntegrationDisclosure v-if="source.result_mode !== 'event-only'" :title="t('triggerSources.fields.resultBindings')" :count="source.result_mapping.result_bindings.length" :group="configurationGroup">
            <p>{{ source.result_mapping.result_bindings.join(' · ') || label('none') }}</p>
          </IntegrationDisclosure>
          <IntegrationDisclosure :title="extra('otherConfig')" :group="configurationGroup">
            <dl class="trigger-detail__fields">
              <template v-for="field in extraFields" :key="field.name">
                <dt>{{ field.name }}</dt><dd>{{ field.value }}</dd>
              </template>
            </dl>
          </IntegrationDisclosure>
          <IntegrationDisclosure :title="label('technical')" :group="configurationGroup">
            <dl class="trigger-detail__fields">
              <dt>{{ t('triggerSources.fields.triggerSourceId') }}</dt><dd>{{ source.trigger_source_id }} <button type="button" class="trigger-detail__copy" :aria-label="label('copyId')" @click="copy(source.trigger_source_id)"><Copy :size="14" /></button></dd>
              <dt>{{ label('runtimeId') }}</dt><dd>{{ source.workflow_runtime_id }} <button type="button" class="trigger-detail__copy" :aria-label="label('copyRuntimeId')" @click="copy(source.workflow_runtime_id)"><Copy :size="14" /></button></dd>
            </dl>
            <div class="trigger-detail__raw">
              <Button size="sm" variant="ghost" @click="copy(rawConfig)"><Copy :size="14" />{{ label('copy') }}</Button>
              <pre class="json-view">{{ rawConfig }}</pre>
            </div>
          </IntegrationDisclosure>
          <p v-if="usesSdk" class="trigger-detail__guide">{{ extra('sdkPackage') }} <RouterLink class="trigger-detail__link" :to="`/projects/${encodeURIComponent(source.project_id)}`">{{ extra('openProject') }}</RouterLink></p>
          <p v-else-if="isDirectory" class="trigger-detail__guide">{{ extra('directoryNoSdk') }}</p>
        </TabsContent>

        <TabsContent value="diagnostics" class="trigger-detail__sections">
          <section v-if="diagnostic" class="trigger-detail__finding">
            <InlineMessage :tone="diagnostic.tone" :title="extra(diagnostic.key)" :message="extra(`${diagnostic.key}Hint`)" />
            <dl class="trigger-detail__fields">
              <template v-if="diagnostic.path && directoryPath">
                <dt>{{ t('triggerSources.fields.directoryPath') }}</dt>
                <dd>{{ directoryPath }} <button type="button" class="trigger-detail__copy" :aria-label="label('copyField', { field: t('triggerSources.fields.directoryPath') })" @click="copy(directoryPath)"><Copy :size="14" /></button></dd>
              </template>
              <dt>{{ t('triggerSources.fields.runtimeInstance') }}</dt>
              <dd><RouterLink v-if="appPath && runtimeName" class="trigger-detail__link" :to="appPath">{{ runtimeName }}</RouterLink><span v-else>{{ runtimeName || label('unavailable') }}</span></dd>
              <template v-if="diagnostic.key === 'runtimeStopped' || diagnostic.key === 'runtimeMissing'">
                <dt>{{ label('version') }}</dt><dd>{{ version || label('unavailable') }}</dd>
                <dt>{{ label('configuration') }}</dt><dd>{{ source.enabled ? extra('enabledConfig') : label('disabled') }}</dd>
              </template>
              <dt v-if="checkedAt">{{ label('checkedAt') }}</dt><dd v-if="checkedAt">{{ formatSystemDateTime(checkedAt) }}</dd>
            </dl>
          </section>
          <DirectoryPollScanProgress
            v-if="source.trigger_kind === 'directory-poll' && tab === 'diagnostics'"
            ref="scanProgress"
            :key="source.trigger_source_id" :source-id="source.trigger_source_id" :checked-at="checkedAt"
            :can-write="canWrite" :blocked="stateBlocked || loading" :known-error="rawError"
            @changed="emit('refresh')" @copy="copy"
          />
          <section v-if="!diagnostic || diagnostic.key === 'capacity' || source.trigger_kind === 'directory-poll'">
            <h4>{{ label('counters') }}</h4>
            <dl class="trigger-detail__counters">
              <div v-for="item in diagnostics" :key="item.field"><dt>{{ label(item.label) }}</dt><dd :class="{ 'is-warning': item.highlight }">{{ item.value }}</dd></div>
            </dl>
          </section>
          <IntegrationDisclosure v-if="rawError" :title="label('errorDetails')">
            <div class="trigger-detail__raw">
              <Button size="sm" variant="ghost" @click="copy(rawError)"><Copy :size="14" />{{ label('copy') }}</Button>
              <pre class="json-view">{{ rawError }}</pre>
            </div>
          </IntegrationDisclosure>
          <IntegrationDisclosure :title="label('technical')">
            <div v-if="rawHealth" class="trigger-detail__raw">
              <Button size="sm" variant="ghost" @click="copy(rawHealth)"><Copy :size="14" />{{ label('copy') }}</Button>
              <pre class="json-view">{{ rawHealth }}</pre>
            </div>
            <p v-else>{{ label('unavailable') }}</p>
          </IntegrationDisclosure>
        </TabsContent>
      </TabsRoot>
      <p v-if="copyFeedback" role="status" class="trigger-detail__feedback">{{ copyFeedback }}</p>
    </template>

    <template #footer>
      <Button :loading="loading" @click="$emit('refresh')"><RefreshCw :size="16" />{{ t('common.refresh') }}</Button>
      <div class="trigger-detail__footer-actions">
        <Button v-if="canWrite && source && (!canEnable || (source.protocol_available !== false && source.runtime_reference_state !== 'missing' && source.runtime_reference_state !== 'unavailable' && (!source.runtime_summary || source.runtime_summary.observed_state === 'running')))" :disabled="stateBlocked || loading || (canEnable && scanProgress?.enableBlocked)" @click="$emit('change-state')">
          {{ t(canEnable ? 'triggerSources.actions.enable' : 'triggerSources.actions.disable') }}
        </Button>
        <Button v-if="canRebind" variant="primary" :disabled="stateBlocked || loading" @click="emit('rebind')">{{ extra('rebind') }}</Button>
        <Button
          v-else-if="tab === 'diagnostics' && canWrite && scanProgress?.actionLabel"
          variant="primary" :disabled="scanProgress?.actionDisabled" @click="scanProgress?.runProgressAction()"
        >{{ scanProgress?.actionLabel }}</Button>
        <Button v-else-if="tab === 'configuration'" variant="primary" @click="copy(connectionSummary)">{{ extra('copyAccess') }}</Button>
        <ButtonLink v-else-if="source?.protocol_available === false && canViewExtensions" variant="primary" to="/custom-nodes">{{ extra('viewExtensions') }}</ButtonLink>
        <ButtonLink v-else-if="appPath" variant="primary" :to="appPath">{{ label('viewRuntime') }}</ButtonLink>
        <Button v-else @click="$emit('close')">{{ t('common.close') }}</Button>
      </div>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import StartupPolicyField from '@/shared/ui/components/StartupPolicyField.vue'
import { computed, ref, useId, watch } from 'vue'
import { Copy, Pencil, RefreshCw } from '@lucide/vue'
import { TabsContent, TabsList, TabsRoot, TabsTrigger } from 'reka-ui'
import { useI18n } from 'vue-i18n'

import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { useSessionStore } from '@/app/stores/session.store'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'
import Button from '@/shared/ui/components/Button.vue'
import ButtonLink from '@/shared/ui/components/ButtonLink.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import { getWorkflowAppVersion } from '@/workflows/workflow-editor/services/workflow-application.service'
import { getWorkflowAppRuntime, getWorkflowRuntimeRevision } from '@/workflows/workflow-editor/services/workflow-runtime.service'
import type { WorkflowTriggerSource, WorkflowTriggerSourceHealth } from '../services/trigger-source.service'
import IntegrationDisclosure from '../components/IntegrationDisclosure.vue'
import DirectoryPollScanProgress from './DirectoryPollScanProgress.vue'

type DetailTab = 'overview' | 'configuration' | 'diagnostics'

const props = defineProps<{
  source: WorkflowTriggerSource | null
  health: WorkflowTriggerSourceHealth | null
  checkedAt: string | null
  tab: DetailTab
  stateLabel: string
  stateTone: StatusBadgeTone
  previousState: string
  triggerTime: string
  kindLabel: string
  error: string | null
  loading: boolean
  canWrite: boolean
  canEnable: boolean
  canEdit: boolean
  canRebind: boolean
  stateBlocked: boolean
}>()
const emit = defineEmits<{ 'update:tab': [tab: DetailTab]; close: []; refresh: []; 'change-state': []; edit: []; rebind: [] }>()

const { t, locale } = useI18n()
const configurationGroup = useId()
const scanProgress = ref<InstanceType<typeof DirectoryPollScanProgress> | null>(null)
const session = useSessionStore()
const canViewExtensions = computed(() => getRuntimeConfig().features.customNodeManagement && session.hasScopes(['workflows:read']))
const copyFeedback = ref('')
const version = ref('')
const appId = computed(() => props.source?.application_summary?.application_id ?? props.source?.runtime_summary?.application_id)
const appPath = computed(() => appId.value && props.source?.runtime_summary
  ? `/workflows/apps/${encodeURIComponent(appId.value)}?runtime_id=${encodeURIComponent(props.source.workflow_runtime_id)}`
  : '')

const counterSpecs = [
  { field: 'request_count', label: 'requests' },
  { field: 'success_count', label: 'successes' },
  { field: 'error_count', label: 'errors' },
  { field: 'timeout_count', label: 'timeouts' },
  { field: 'busy_count', label: 'busy', warning: true },
  { field: 'cancel_count', label: 'cancellations' },
]
const healthData = computed(() => props.health?.health_summary ?? props.source?.health_summary)
const counters = computed(() => counterSpecs.map(metric))
const diagnostics = computed(() => [...counters.value, metric({ field: 'capacity_reject_count', label: 'capacityRejects', warning: true })])
const runtimeName = computed(() => props.source?.runtime_summary?.display_name || formatValue(props.source?.metadata.runtime_display_name))
const isDirectory = computed(() => ['directory-watch', 'directory-poll'].includes(props.source?.trigger_kind ?? ''))
const usesSdk = computed(() => ['zeromq-topic', 'local-shared-memory'].includes(props.source?.trigger_kind ?? ''))
const directoryPath = computed(() => formatValue(props.source?.transport_config.directory_path))
const transportFields = computed(() => {
  const source = props.source
  if (!source) return []
  const config = source.transport_config
  const field = (name: string, value: unknown, copy = false) => ({ name, value: formatValue(value) || label('unavailable'), copy: copy && Boolean(formatValue(value)) })
  if (isDirectory.value) return [
    field(t('triggerSources.fields.directoryPath'), directoryPath.value, true),
    field(t('triggerSources.fields.globPattern'), [config.glob_pattern ?? '*', formatValue(config.extensions)].filter(Boolean).join(' · ')),
    field(t('triggerSources.wizard.recursive'), extra(config.recursive === true ? 'yes' : 'no')),
    ...(source.trigger_kind === 'directory-watch'
      ? [field(t('triggerSources.wizard.events'), (Array.isArray(config.event_types) ? config.event_types : ['created', 'modified', 'deleted']).map(item => typeof item === 'string' && ['created', 'modified', 'deleted'].includes(item) ? t(`triggerSources.wizard.${item}`) : String(item)).join(' · ')),
         field(t('triggerSources.wizard.watchInterval'), config.min_trigger_interval_seconds ?? 3)]
      : [field(t('triggerSources.wizard.scanInterval'), config.scan_interval_seconds ?? 1)]),
  ]
  const reply = [field(t('triggerSources.fields.resultMode'), resultMode.value), field(t('triggerSources.wizard.timeout'), source.reply_timeout_seconds)]
  if (source.trigger_kind === 'local-shared-memory') return [
    field(extra('location'), extra('local')), field(extra('client'), '64-bit'), ...reply,
  ]
  if (source.trigger_kind === 'zeromq-topic') return [field(t('triggerSources.fields.bindEndpoint'), config.bind_endpoint, true), ...reply]
  return [field(t('triggerSources.fields.resultMode'), resultMode.value)]
})
const extraFields = computed(() => {
  const source = props.source
  if (!source) return []
  const config = source.transport_config
  const record = source.default_execution_metadata.workflow_run_record_mode
  const diagnosticsEnabled = source.default_execution_metadata.return_timing_metadata_enabled === true
    || source.default_execution_metadata.return_node_timings_enabled === true
  const watchMethod = config.force_polling === true ? 'polling' : config.force_polling === false ? 'native' : 'auto'
  return [
    { name: t('triggerSources.fields.submitMode'), value: label(source.submit_mode === 'sync' ? 'sync' : 'async') },
    ...(usesSdk.value ? [] : [{ name: t('triggerSources.fields.resultMode'), value: resultMode.value }]),
    { name: t('triggerSources.wizard.records'), value: record === 'none' || record === 'minimal' || record === 'full' ? t(`triggerSources.wizard.${record}`) : label('unavailable') },
    ...(usesSdk.value ? [
      { name: t('triggerSources.wizard.returnDiagnostics'), value: extra(diagnosticsEnabled ? 'yes' : 'no') },
      ...(config.default_input_binding ? [{ name: t('triggerSources.wizard.defaultImageInput'), value: formatValue(config.default_input_binding) }] : []),
    ] : []),
    ...(source.trigger_kind === 'directory-watch' ? [
      { name: t('triggerSources.wizard.eventSamples'), value: String(config.event_sample_limit ?? 10) },
      { name: t('triggerSources.wizard.watchMethod'), value: t(`triggerSources.wizard.watchMethod_${watchMethod}`) },
      ...(watchMethod === 'native' ? [] : [{ name: t('triggerSources.wizard.pollDelay'), value: String(config.poll_delay_ms ?? 300) }]),
      { name: t('triggerSources.wizard.ignorePermissionDenied'), value: extra(config.ignore_permission_denied === true ? 'yes' : 'no') },
    ] : []),
    ...(isDirectory.value ? [{ name: t('triggerSources.wizard.hidden'), value: extra(config.include_hidden === true ? 'yes' : 'no') }] : []),
  ]
})
const connectionSummary = computed(() => [
  props.source?.display_name,
  `${t('triggerSources.fields.kind')} · ${props.kindLabel}`,
  ...transportFields.value.map(field => `${field.name} · ${field.value}`),
].filter(Boolean).join('\n'))
const resultMode = computed(() => {
  const mode = props.source?.result_mode
  return mode && ['sync-reply', 'accepted-then-query', 'event-only'].includes(mode) ? label(mode) : (mode || label('unavailable'))
})
const recentError = computed(() => props.health
  ? props.health.last_error || props.health.health_summary.recent_error
  : props.source?.last_error || props.source?.health_summary.recent_error,
)
const rawError = computed(() => {
  const healthError = healthData.value?.recent_error
  return formatValue(healthError && typeof healthError === 'object' ? healthError : recentError.value)
})
const diagnostic = computed<{ key: string; tone: 'danger' | 'warning'; path?: boolean } | null>(() => {
  const source = props.source
  if (!source || !props.checkedAt) return null
  if (source.runtime_reference_state === 'missing') return { key: 'runtimeMissing', tone: 'danger' }
  if (source.runtime_reference_state === 'unavailable') return { key: 'runtimeUnknown', tone: 'warning' }
  if (source.protocol_available === false) return { key: 'protocolUnavailable', tone: 'danger' }
  if (isDirectory.value && /permissionerror|permission denied|access is denied|拒绝访问|无访问权限/i.test(rawError.value)) return { key: 'directoryDenied', tone: 'danger', path: true }
  if (isDirectory.value && /目录不存在|no such file|not a directory/i.test(rawError.value)) return { key: 'directoryMissing', tone: 'danger', path: true }
  if (/bind_endpoint.*已被|address already in use|address in use|eaddrinuse/i.test(rawError.value)) return { key: 'addressUsed', tone: 'danger' }
  if (rawError.value) return { key: 'triggerError', tone: 'danger' }
  if (Number(healthData.value?.capacity_reject_count || 0) > 0) return { key: 'capacity', tone: 'warning' }
  const runtimeState = source.runtime_summary?.observed_state
  if (runtimeState && runtimeState !== 'running') return { key: runtimeState === 'stopped' ? 'runtimeStopped' : 'runtimeUnknown', tone: 'warning' }
  return null
})
const rawHealth = computed(() => healthData.value ? JSON.stringify(healthData.value, null, 2) : '')
const rawConfig = computed(() => JSON.stringify({
  transport_config: props.source?.transport_config,
  match_rule: props.source?.match_rule,
  input_binding_mapping: props.source?.input_binding_mapping,
  result_mapping: props.source?.result_mapping,
  default_execution_metadata: props.source?.default_execution_metadata,
}, null, 2))

function label(key: string, values: Record<string, string> = {}): string {
  return t(`triggerSources.workspace.${key}`, values)
}

function extra(key: string): string {
  return t(`triggerSources.aftercare.${key}`)
}

function metric(spec: { field: string; label: string; warning?: boolean }) {
  const value = (healthData.value as Record<string, unknown> | undefined)?.[spec.field]
  return {
    ...spec,
    highlight: spec.warning && typeof value === 'number' && value > 0,
    value: typeof value === 'number' ? value.toLocaleString(locale.value) : '—',
  }
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (Array.isArray(value) && value.every((item) => typeof item === 'string')) return value.join(' · ')
  return JSON.stringify(value, null, 2)
}

function selectTab(value: unknown): void {
  if (value === 'overview' || value === 'configuration' || value === 'diagnostics') emit('update:tab', value)
  copyFeedback.value = ''
}

async function copy(value: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value)
    copyFeedback.value = label('copied')
  } catch {
    copyFeedback.value = label('copyFailed')
  }
}

watch(
  [() => props.source?.project_id, () => props.source?.workflow_runtime_id, appId, () => props.source?.runtime_summary?.observed_state],
  async ([project, runtimeId, applicationId], _, onCleanup) => {
    version.value = ''
    copyFeedback.value = ''
    if (!project || !runtimeId) return
    let current = true
    onCleanup(() => { current = false })
    try {
      if (props.source?.runtime_reference_state === 'missing') {
        const previousApp = props.source.metadata.application_id
        const previousVersion = props.source.metadata.validated_workflow_app_version_id
        if (typeof previousApp === 'string' && typeof previousVersion === 'string') {
          const detail = await getWorkflowAppVersion(project, previousApp, previousVersion)
          if (current) version.value = detail.display_version
        }
        return
      }
      if (!applicationId) return
      const runtime = await getWorkflowAppRuntime(runtimeId)
      if (!current) return
      const revisionId = runtime.active_revision_id ?? runtime.desired_revision_id
      if (!revisionId) return
      const revision = await getWorkflowRuntimeRevision(runtimeId, revisionId)
      if (!current) return
      const appVersion = await getWorkflowAppVersion(project, applicationId, revision.workflow_app_version_id)
      if (current) version.value = appVersion.display_version
    } catch {
      // 版本查询不可用时保留入口详情，版本栏显示暂无。
    }
  },
  { immediate: true },
)
</script>

<style scoped>
.trigger-detail__section-heading { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.trigger-detail__identity,
.trigger-detail__footer-actions { display: flex; align-items: center; gap: 10px; }
.trigger-detail__identity > h3 { margin: 0; min-width: 0; overflow-wrap: anywhere; font-size: 16px; }
.trigger-detail__identity { margin-bottom: 12px; }
.trigger-detail__identity :deep(.status-badge) { flex: none; }
.trigger-detail__previous { margin: -4px 0 10px; color: var(--am-text-muted); font-size: 13px; }
.trigger-detail__tabs { display: flex; gap: 6px; border-bottom: 1px solid var(--am-border); }
.trigger-detail__tabs button { margin-bottom: -1px; min-width: 64px; padding: 9px 12px; border: 0; border-bottom: 2px solid transparent; background: transparent; color: var(--am-text-muted); cursor: pointer; }
.trigger-detail__tabs button[data-state="active"] { border-bottom-color: var(--am-brand-primary); color: var(--am-brand-primary); font-weight: 600; }
.trigger-detail__tabs button:hover { background: var(--am-hover-surface); }
.trigger-detail__sections { display: grid; min-width: 0; }
.trigger-detail__sections[hidden] { display: none; }
.trigger-detail__sections > section { padding: 14px 0; border-bottom: 1px solid var(--am-border); }
.trigger-detail__finding { display: grid; gap: 12px; }
.trigger-detail__sections > .trigger-detail__guide { padding-top: 12px; color: var(--am-text-muted); }
.trigger-detail__sections > .integration-disclosure { margin-block-start: 8px; }
.trigger-detail__sections > section:has(+ .integration-disclosure) { padding-block-end: 4px; border-block-end: 0; }
.trigger-detail__sections h4 { margin: 0 0 10px; color: var(--am-text-strong); font-size: 14px; }
.trigger-detail__fields { display: grid; grid-template-columns: minmax(88px, max-content) minmax(0, 1fr); gap: 8px 14px; margin: 0; overflow-wrap: anywhere; }
.trigger-detail__fields dt, .trigger-detail__counters dt, .trigger-detail__feedback { color: var(--am-text-muted); }
.trigger-detail__fields dt { max-width: 135px; }
.trigger-detail__fields dd, .trigger-detail__counters dd, .trigger-detail__sections p { margin: 0; overflow-wrap: anywhere; }
.trigger-detail__link { color: var(--am-brand-primary); }
.trigger-detail__runtime-status { margin-inline-start: 6px; }
.trigger-detail__counters { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); row-gap: 14px; margin: 0; }
.trigger-detail__counters > div { min-width: 0; padding-inline-end: 12px; overflow-wrap: anywhere; }
.trigger-detail__counters > div:not(:nth-child(3n + 1)) { padding-inline-start: 12px; border-inline-start: 1px solid var(--am-border); }
.trigger-detail__counters dd { font-size: 18px; font-weight: 600; font-variant-numeric: tabular-nums; }
.trigger-detail__counters .is-warning { color: var(--am-warning-text); }
.trigger-detail__raw { display: grid; gap: 6px; }
.trigger-detail__raw > button { justify-self: end; }
.trigger-detail__raw .json-view { max-height: 300px; margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.trigger-detail__copy { display: inline-flex; align-items: center; vertical-align: middle; min-height: 24px; padding: 3px; border: 0; border-radius: var(--am-radius-sm); color: var(--am-text-muted); background: transparent; cursor: pointer; }
.trigger-detail__copy:hover { background: var(--am-hover-surface); }
.trigger-detail__feedback { margin: 10px 0 0; }
.trigger-detail__footer-actions { flex-wrap: wrap; justify-content: flex-end; }
</style>
