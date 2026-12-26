<template>
  <section class="admission" :aria-label="t('title')">
    <header>
      <strong>{{ t('title') }}</strong>
      <span v-if="status" :class="status.ready ? 'ok' : 'fault'">
        {{ status.ready ? t('healthy') : reason(status.reason) }}
      </span>
      <span v-else>{{ pending ? '…' : t('missing') }}</span>
    </header>
    <div v-for="group in groups" :key="group.id" class="group">
      <div v-if="groups.length > 1" class="row">
        <strong :title="group.name">{{ group.name }}</strong>
        <small>{{ t(group.required ? 'required' : 'optional') }}</small>
      </div>
      <details v-for="entry in group.rows" :key="entry.entry_id" @toggle="toggleInterval($event, entry)">
        <summary>
          <span :title="entry.display_name">{{ entry.display_name }}</span>
          <small :class="{ ok: entry.ready && !entry.busy, fault: !entry.ready }">{{ describe(entry) }}</small>
        </summary>
        <code>{{ entry.entry_id }} · {{ entry.group_id }}</code>
        <small v-if="entry.kind === 'interval' || entry.kind === 'daily'">{{ timing(entry) }}</small>
        <small v-if="entry.allow_when_degraded">{{ t('isolate') }}</small>
        <div v-for="binding in entry.bindings" :key="binding.trigger_source_id" class="row">
          <span :title="binding.trigger_source_id">{{ binding.trigger_kind }} · {{ binding.trigger_source_id }}</span>
          <small :class="binding.ready ? 'ok' : 'fault'">{{ binding.ready ? t('healthy') : t('unavailable') }}</small>
        </div>
      </details>
      <small v-if="group.error" class="fault">{{ group.error }}</small>
    </div>
    <div v-for="{ step, entry, original, recordId } in visibleSteps" :key="step.id" class="group">
      <div class="row">
        <span :title="step.task_id">{{ entry?.display_name || step.entry_id }} · {{ step.task_id }}</span>
        <small>{{ t('step.' + (step.state === 'missing' ? 'task_missing' : step.state)) }}</small>
        <Button v-if="step.state === 'confirm' && entry" size="sm" variant="secondary"
          :disabled="!!confirming || !entry.ready || entry.busy" @click="resume(step)">
          {{ t('step.resume') }}
        </Button>
      </div>
      <div v-if="recordId" class="row">
        <code>{{ recordId }}</code>
        <Button size="sm" variant="ghost" @click="inspect(recordId)">{{ t(original ? 'step.inspect_submission' : 'step.inspect') }}</Button>
        <Button v-if="reviewed === recordId && (original || ['dispatching', 'check_result'].includes(step.state))"
          size="sm" variant="secondary" :disabled="!!confirming" @click="resume(step, 'reconcile')">
          {{ t('step.reconcile') }}
        </Button>
      </div>
    </div>
    <small v-if="stepsError || submitError" class="fault">{{ submitError || t('step.load_steps_error') }}</small>
  </section>
</template>

<script setup lang="ts">
import { computed, shallowRef, ref, watch } from 'vue'
import Button from '@/shared/ui/components/Button.vue'
import { apiRequest } from '@/shared/api/http-client'
import { useI18n } from 'vue-i18n'
import type { WorkflowAppRuntime, WorkflowRun } from '../types'
import { getWorkflowRun, getWorkflowRuntimeStatus, type RuntimeAdmission, type EntryAdmission } from '../services/workflow-runtime.service'
import { admissionMessages } from './admission-messages'

const { t, te } = useI18n({ useScope: 'local', messages: admissionMessages })
const props = defineProps<{ runtime: WorkflowAppRuntime }>()
const status = shallowRef<RuntimeAdmission | null>(null)
const pending = ref(true)
type Step = { id: string; entry_id: string; task_id: string; state: string; run_id?: string; submission_id?: string }
const steps = ref<Step[]>([])
const confirming = ref('')
const reviewed = ref('')
const submitError = ref('')
const stepsError = ref(false)
const stepsUrl = computed(() => '/workflows/app-runtimes/' + encodeURIComponent(props.runtime.workflow_runtime_id) + '/continuations')
async function resume(step: Step, action: 'confirm' | 'reconcile' = 'confirm') {
  if (confirming.value) return
  const url = stepsUrl.value
  confirming.value = step.id
  submitError.value = ''
  try {
    const result = await apiRequest<{ state: string }>(url + '/' + encodeURIComponent(step.id) + '/' + action, { method: 'POST' })
    if (stepsUrl.value === url) {
      if (result.state === 'completed') steps.value = steps.value.filter(s => s.id !== step.id)
      else submitError.value = t('step.check_result')
    }
  } catch (error) {
    if (stepsUrl.value === url) submitError.value = error instanceof Error ? error.message : t('step.check_result')
  } finally {
    confirming.value = ''
  }
}
const visibleSteps = computed(() => steps.value.map(step => {
  const original = ['pending_submission', 'paused_submission', 'submission_review'].includes(step.state)
  return {
    step, original, recordId: original ? step.submission_id : step.run_id,
    entry: status.value?.entries.find(e => e.kind === 'task' && e.entry_id === step.entry_id),
  }
}))
async function inspect(id: string) {
  const runtimeId = props.runtime.workflow_runtime_id
  reviewed.value = ''
  submitError.value = ''
  try {
    const run = await getWorkflowRun(id)
    if (runtimeId !== props.runtime.workflow_runtime_id || run.workflow_runtime_id !== runtimeId || run.workflow_run_id !== id) return
    if (['succeeded', 'failed', 'cancelled', 'timed_out'].includes(run.state)) reviewed.value = id
    emit('inspect-run', run)
  } catch (error) {
    if (runtimeId === props.runtime.workflow_runtime_id) submitError.value = error instanceof Error ? error.message : t('step.check_result')
  }
}
const emit = defineEmits<{ 'inspect-run': [run: WorkflowRun]; 'refresh-intervals': [scheduled: boolean] }>()
const expanded = new Set<string>()
let refreshAfter = 0

function toggleInterval(event: Event, entry: EntryAdmission) {
  if (entry.kind !== 'interval' && entry.kind !== 'daily') return
  if ((event.currentTarget as HTMLDetailsElement).open) {
    if (!expanded.size) refreshIntervals(false)
    expanded.add(entry.entry_id)
  } else expanded.delete(entry.entry_id)
}

function refreshIntervals(scheduled: boolean) {
  refreshAfter = Date.now() + Math.max(2, props.runtime.heartbeat_interval_seconds || 2) * 1000
  emit('refresh-intervals', scheduled)
}

const groups = computed(() => {
  const map = new Map<string, { id: string; name: string; required: boolean; error?: string; rows: EntryAdmission[] }>()
  const current = props.runtime.health_summary?.execution_groups
  for (const entry of status.value?.entries ?? []) {
    const group = map.get(entry.group_id) ?? {
      id: entry.group_id, name: entry.group_name, required: entry.required, rows: [] as EntryAdmission[],
      error: Array.isArray(current) ? current.find(g => g?.group_id === entry.group_id
        && g.worker_instance_id === entry.worker_instance_id && !g.ready)?.last_error : undefined,
    }
    group.rows.push(entry)
    map.set(entry.group_id, group)
  }
  return [...map.values()]
})

function reason(code?: string | null) {
  return t(code && te(code) ? code : 'unavailable')
}

function timing(entry: EntryAdmission) {
  const health = props.runtime.health_summary
  const group = Array.isArray(health?.execution_groups)
    ? health.execution_groups.find(g => g?.group_id === entry.group_id)
    : props.runtime
  if (!entry.worker_instance_id || group?.worker_instance_id !== entry.worker_instance_id) return ''
  const counters = (group === props.runtime ? health.interval_stats : group.interval_stats) as
    Record<string, Record<string, unknown>> | undefined
  const row = counters?.[`${entry.kind}:${entry.entry_id}`]
  if (!row || !['succeeded', 'failed', 'skipped', 'busy'].every(key => Number.isSafeInteger(row[key]))) return ''
  const message = t('counts', row)
  const code = row.last_reason
  return typeof code === 'string' && code
    ? message + ' · ' + t('last', { reason: te('cause.' + code) ? t('cause.' + code) : te(code) ? t(code) : code })
    : message
}

function describe(entry: EntryAdmission) {
  if (!entry.ready || entry.busy) return reason(entry.reason)
  if (entry.allow_when_degraded && !status.value?.ready) return t('independent')
  return t(entry.can_accept ? 'ready' : 'healthy')
}

watch([() => props.runtime.project_id, () => props.runtime.workflow_runtime_id,
  () => props.runtime.active_revision_id, () => props.runtime.revision_generation], ([project, id, revision, generation], _, cleanup) => {
  status.value = null
  expanded.clear()
  pending.value = true
  steps.value = []
  reviewed.value = ''
  submitError.value = ''
  stepsError.value = false
  const request = new AbortController()
  let timer: number | undefined
  let checkedSteps = false
  async function refresh() {
    if (request.signal.aborted) return
    if (!document.hidden) {
      try {
        const result = await getWorkflowRuntimeStatus(project, id, AbortSignal.any([request.signal, AbortSignal.timeout(4500)]))
        if (!request.signal.aborted) status.value = result.workflow_runtime_revision_id === revision
          && result.runtime_generation === generation ? result : null
        if (!request.signal.aborted && (!checkedSteps || steps.value.length || status.value?.entries.some(e => e.kind === 'task')) && !confirming.value) {
          try {
            const data = await apiRequest<{ steps: Step[] }>(stepsUrl.value, {
              signal: AbortSignal.any([request.signal, AbortSignal.timeout(4500)]),
            })
            if (!request.signal.aborted) {
              checkedSteps = true
              steps.value = data.steps
              stepsError.value = false
            }
          } catch {
            if (!request.signal.aborted) {
              steps.value = []
              stepsError.value = true
            }
          }
        }
      } catch {
        if (!request.signal.aborted) status.value = null
      } finally {
        if (!request.signal.aborted) {
          pending.value = false
          if (!status.value) expanded.clear()
          else if (expanded.size && Date.now() >= refreshAfter && !document.hidden) refreshIntervals(true)
        }
      }
    } else {
      expanded.clear()
      status.value = null
    }
    if (!request.signal.aborted) timer = window.setTimeout(refresh, 2000)
  }
  cleanup(() => { request.abort(); window.clearTimeout(timer) })
  void refresh()
}, { immediate: true })
</script>

<style scoped>
.admission { padding: 10px 12px; display: grid; gap: 6px; border: 1px solid var(--am-border); border-radius: 8px; font-size: 13px; }
.group { min-width: 0; border-top: 1px solid var(--am-border); padding-top: 6px; }
header, summary, .row { display: flex; align-items: center; justify-content: space-between; gap: 10px; min-height: 28px; }
summary { cursor: pointer; }
summary::before { content: '›'; color: var(--am-text-muted); }
details[open] summary::before { transform: rotate(90deg); }
summary span { flex: 1; }
code, small { color: var(--am-text-muted); font-size: 12px; display: block; overflow-wrap: anywhere; }
.row code { flex: 1; min-width: 0; }
.row span, .row strong, summary span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; min-width: 0; }
.row small, summary small { flex-shrink: 0; }
.ok { color: var(--am-brand-primary); }
.fault { color: var(--am-danger, var(--am-text-muted)); }
</style>
