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
            <p class="trigger-detail__error-summary">{{ errorSummary || (checkedAt && !error ? label('none') : label('unavailable')) }}</p>
          </section>
          <details class="trigger-detail__technical">
            <summary>{{ label('technical') }}<ChevronDown :size="16" aria-hidden="true" /></summary>
            <dl class="trigger-detail__fields">
              <dt>{{ t('triggerSources.fields.triggerSourceId') }}</dt>
              <dd>{{ source.trigger_source_id }} <button type="button" class="trigger-detail__copy" :aria-label="label('copyId')" @click="copy(source.trigger_source_id)"><Copy :size="14" /></button></dd>
              <dt>{{ label('runtimeId') }}</dt>
              <dd>{{ source.workflow_runtime_id }} <button type="button" class="trigger-detail__copy" :aria-label="label('copyRuntimeId')" @click="copy(source.workflow_runtime_id)"><Copy :size="14" /></button></dd>
              <dt>{{ t('workflowEditor.appDetail.fields.updatedAt') }}</dt><dd>{{ formatSystemDateTime(source.updated_at) }}</dd>
            </dl>
          </details>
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
                <dd>{{ field.value }} <button type="button" class="trigger-detail__copy" :aria-label="label('copyField', { field: field.name })" @click="copy(field.value)"><Copy :size="14" /></button></dd>
              </template>
              <dt>{{ t('triggerSources.fields.submitMode') }}</dt><dd>{{ label(source.submit_mode === 'sync' ? 'sync' : 'async') }}</dd>
              <dt>{{ t('triggerSources.fields.resultMode') }}</dt><dd>{{ resultMode }}</dd>
            </dl>
          </section>
          <section>
            <h4>{{ label('inputMapping') }}</h4>
            <dl v-if="Object.keys(source.input_binding_mapping).length" class="trigger-detail__fields">
              <template v-for="(mapping, name) in source.input_binding_mapping" :key="name">
                <dt>{{ name }}</dt><dd>{{ mapping.source || formatValue(mapping.value) || label('unavailable') }}</dd>
              </template>
            </dl>
            <p v-else>{{ label('none') }}</p>
          </section>
          <section>
            <h4>{{ t('triggerSources.fields.resultBindings') }}</h4>
            <p>{{ source.result_mapping.result_bindings.join(' · ') || label('none') }}</p>
          </section>
          <details class="trigger-detail__technical">
            <summary>{{ label('technical') }}<ChevronDown :size="16" aria-hidden="true" /></summary>
            <div class="trigger-detail__raw">
              <Button size="sm" variant="ghost" @click="copy(rawConfig)"><Copy :size="14" />{{ label('copy') }}</Button>
              <pre class="json-view">{{ rawConfig }}</pre>
            </div>
          </details>
        </TabsContent>

        <TabsContent value="diagnostics" class="trigger-detail__sections">
          <DirectoryPollScanProgress
            v-if="source.trigger_kind === 'directory-poll' && tab === 'diagnostics'"
            :key="source.trigger_source_id" :source-id="source.trigger_source_id" :checked-at="checkedAt"
            :can-write="canWrite" :blocked="stateBlocked || loading" @changed="emit('refresh')"
          />
          <section>
            <h4>{{ label('counters') }}</h4>
            <dl class="trigger-detail__counters">
              <div v-for="item in diagnostics" :key="item.field"><dt>{{ label(item.label) }}</dt><dd :class="{ 'is-warning': item.highlight }">{{ item.value }}</dd></div>
            </dl>
          </section>
          <section>
            <h4>{{ t('triggerSources.fields.lastError') }}</h4>
            <p class="trigger-detail__error-summary">{{ errorSummary || (checkedAt && !error ? label('none') : label('unavailable')) }}</p>
            <details v-if="errorSummary" class="trigger-detail__technical">
              <summary>{{ label('errorDetails') }}<ChevronDown :size="16" aria-hidden="true" /></summary>
              <div class="trigger-detail__raw">
                <Button size="sm" variant="ghost" @click="copy(rawError)"><Copy :size="14" />{{ label('copy') }}</Button>
                <pre class="json-view">{{ rawError }}</pre>
              </div>
            </details>
          </section>
          <details class="trigger-detail__technical">
            <summary>{{ label('technical') }}<ChevronDown :size="16" aria-hidden="true" /></summary>
            <div v-if="rawHealth" class="trigger-detail__raw">
              <Button size="sm" variant="ghost" @click="copy(rawHealth)"><Copy :size="14" />{{ label('copy') }}</Button>
              <pre class="json-view">{{ rawHealth }}</pre>
            </div>
            <p v-else>{{ label('unavailable') }}</p>
          </details>
        </TabsContent>
      </TabsRoot>
      <p v-if="copyFeedback" role="status" class="trigger-detail__feedback">{{ copyFeedback }}</p>
    </template>

    <template #footer>
      <Button :loading="loading" @click="$emit('refresh')"><RefreshCw :size="16" />{{ t('common.refresh') }}</Button>
      <div class="trigger-detail__footer-actions">
        <Button v-if="canWrite && source" :disabled="stateBlocked" @click="$emit('change-state')">
          {{ t(canEnable ? 'triggerSources.actions.enable' : 'triggerSources.actions.disable') }}
        </Button>
        <ButtonLink v-if="appPath" variant="primary" :to="appPath">{{ label('viewRuntime') }}</ButtonLink>
        <Button v-else @click="$emit('close')">{{ t('common.close') }}</Button>
      </div>
    </template>
  </SideDrawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, Copy, Pencil, RefreshCw } from '@lucide/vue'
import { TabsContent, TabsList, TabsRoot, TabsTrigger } from 'reka-ui'
import { useI18n } from 'vue-i18n'

import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ButtonLink from '@/shared/ui/components/ButtonLink.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { getWorkflowAppVersion } from '@/workflows/workflow-editor/services/workflow-application.service'
import { getWorkflowAppRuntime, getWorkflowRuntimeRevision } from '@/workflows/workflow-editor/services/workflow-runtime.service'
import type { WorkflowTriggerSource, WorkflowTriggerSourceHealth } from '../services/trigger-source.service'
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
  stateBlocked: boolean
}>()
const emit = defineEmits<{ 'update:tab': [tab: DetailTab]; close: []; refresh: []; 'change-state': []; edit: [] }>()

const { t, locale } = useI18n()
const copyFeedback = ref('')
const version = ref('')
const appId = computed(() => props.source?.application_summary?.application_id ?? props.source?.runtime_summary?.application_id)
const appPath = computed(() => appId.value && props.source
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
const transportFields = computed(() => {
  const config = props.source?.transport_config
  if (!config) return []
  const candidates = [
    { name: t('triggerSources.fields.bindEndpoint'), value: config.bind_endpoint },
    { name: t('triggerSources.fields.webhookPath'), value: config.path },
    { name: t('triggerSources.fields.directoryPath'), value: config.directory_path },
    { name: t('triggerSources.fields.globPattern'), value: config.glob_pattern },
    { name: t('triggerSources.fields.extensions'), value: config.extensions },
    { name: label('mailbox'), value: config.mailbox_name },
  ]
  return candidates.map((field) => ({ ...field, value: formatValue(field.value) })).filter((field) => field.value)
})
const resultMode = computed(() => {
  const mode = props.source?.result_mode
  return mode && ['sync-reply', 'accepted-then-query', 'event-only'].includes(mode) ? label(mode) : (mode || label('unavailable'))
})
const recentError = computed(() => props.health
  ? props.health.last_error || props.health.health_summary.recent_error
  : props.source?.last_error || props.source?.health_summary.recent_error,
)
const rawError = computed(() => formatValue(recentError.value))
const errorSummary = computed(() => {
  const error = recentError.value
  if (error && typeof error === 'object' && 'message' in error && typeof error.message === 'string') return error.message
  return rawError.value
})
const rawHealth = computed(() => healthData.value ? JSON.stringify(healthData.value, null, 2) : '')
const rawConfig = computed(() => JSON.stringify({
  transport_config: props.source?.transport_config,
  match_rule: props.source?.match_rule,
  input_binding_mapping: props.source?.input_binding_mapping,
  result_mapping: props.source?.result_mapping,
}, null, 2))

function label(key: string, values: Record<string, string> = {}): string {
  return t(`triggerSources.workspace.${key}`, values)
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
    if (!project || !runtimeId || !applicationId) return
    let current = true
    onCleanup(() => { current = false })
    try {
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
.trigger-detail__sections h4 { margin: 0 0 10px; color: var(--am-text-strong); font-size: 14px; }
.trigger-detail__fields { display: grid; grid-template-columns: minmax(88px, max-content) minmax(0, 1fr); gap: 8px 14px; margin: 0; overflow-wrap: anywhere; }
.trigger-detail__fields dt, .trigger-detail__counters dt, .trigger-detail__feedback { color: var(--am-text-muted); }
.trigger-detail__fields dt { max-width: 135px; }
.trigger-detail__fields dd, .trigger-detail__counters dd, .trigger-detail__sections p { margin: 0; overflow-wrap: anywhere; }
.trigger-detail__link { color: var(--am-brand-primary); }
.trigger-detail__runtime-status { margin-inline-start: 6px; }
.trigger-detail__counters { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); row-gap: 14px; margin: 0; }
.trigger-detail__counters > div { padding-inline-start: 12px; border-inline-start: 1px solid var(--am-border); }
.trigger-detail__counters dd { font-size: 18px; font-weight: 600; font-variant-numeric: tabular-nums; }
.trigger-detail__counters .is-warning { color: var(--am-warning-text); }
.trigger-detail__error-summary { display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 3; white-space: pre-wrap; }
.trigger-detail__technical { min-width: 0; }
.trigger-detail__technical > summary { display: flex; align-items: center; justify-content: space-between; min-height: 36px; padding-block: 8px; list-style: none; font-weight: 600; cursor: pointer; }
.trigger-detail__technical > summary::-webkit-details-marker { display: none; }
.trigger-detail__technical[open] > summary svg { transform: rotate(180deg); }
.trigger-detail__raw { display: grid; gap: 6px; }
.trigger-detail__raw > button { justify-self: end; }
.trigger-detail__raw .json-view { max-height: 300px; margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.trigger-detail__copy { display: inline-flex; align-items: center; vertical-align: middle; min-height: 24px; padding: 3px; border: 0; border-radius: var(--am-radius-sm); color: var(--am-text-muted); background: transparent; cursor: pointer; }
.trigger-detail__copy:hover { background: var(--am-hover-surface); }
.trigger-detail__feedback { margin: 10px 0 0; }
.trigger-detail__footer-actions { flex-wrap: wrap; justify-content: flex-end; }
</style>
