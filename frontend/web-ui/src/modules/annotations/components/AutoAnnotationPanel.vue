<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowLeftRight,
  BookmarkPlus,
  CheckCircle2,
  ExternalLink,
  Info,
  Lock,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Square,
  Trash2,
} from '@lucide/vue'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Select from '@/shared/ui/components/Select.vue'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AnnotationJob } from '../services/annotation.service'
import * as api from '../services/auto-annotation.service'
import {
  formatWorkflowModelSessionBadge,
  formatWorkflowSessionsSummary,
  isCpuWorkflowSession,
} from '../services/auto-annotation.service'
import AutoAnnotationTrialCompareDialog from './AutoAnnotationTrialCompareDialog.vue'

const props = defineProps<{
  job: AnnotationJob
  selectedSamples: string[]
  canRun: boolean
  canWrite: boolean
}>()

const emit = defineEmits<{
  changed: []
}>()

const router = useRouter()
const session = useSessionStore()
const { text, status } = useAnnotationText()

const sourceKind = ref<'deployment' | 'workflow-app'>(
  props.job.task_type === 'segmentation' ? 'workflow-app' : 'deployment',
)
const sources = ref<api.AutoAnnotationSource[]>([])
const sourceOffset = ref(0)
const sourceId = ref('')
const source = computed(() =>
  sources.value.find(item => item.deployment_instance_id === sourceId.value),
)

const workflowSources = ref<api.WorkflowAutoAnnotationSource[]>([])
const workflowSourceOffset = ref(0)
const workflowRuntimeId = ref('')
const workflowSource = computed(() =>
  workflowSources.value.find(item => item.workflow_runtime_id === workflowRuntimeId.value),
)
const workflowImageInput = ref('')
const workflowOutputBinding = ref('')
const workflowTextInputs = ref<Record<string, string>>({})
const workflowCategoryField = ref<'class_name' | 'class_id' | 'prompt_id'>('class_name')
const workflowThresholdInput = ref('')
let nextMappingRowId = 1
const workflowMappings = ref<Array<{ id: number; outputKey: string; target: string }>>([])

const mapping = ref<Record<number, string>>({})
const threshold = ref(0.3)
const applyMode = ref<'review_candidates' | 'auto_write_draft'>('review_candidates')
const templates = ref<api.AutoAnnotationTemplate[]>([])
const selectedTemplateId = ref('')
const templateDialogOpen = ref(false)
const templateName = ref('')
const compareIds = ref<string[]>([])
const compareOpen = ref(false)
const limitToSelection = ref(props.selectedSamples.length > 0)
const unannotatedOnly = ref(true)
const history = ref<api.AutoAnnotationRun[]>([])
const historyOffset = ref(0)
const trial = ref<api.AutoAnnotationRun | null>(null)
const configTainted = ref(false)
const error = ref('')
const busy = ref(false)
const loading = ref(false)

let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let pendingSubmission: { signature: string; id: string } | undefined

const supportedTask = computed(() =>
  ['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(props.job.task_type),
)
const workflowSupportedTask = computed(() =>
  ['classification', 'detection', 'segmentation'].includes(props.job.task_type),
)
const categories = computed(() =>
  props.job.rules.categories.filter(category => category.enabled),
)
const activeRun = computed(
  () => history.value.find(run => isWorking(run.state)) ?? null,
)
const latestRun = computed(() => activeRun.value ?? history.value[0] ?? null)

const sourceOptions = computed(() => [
  { value: '', label: text('请选择训练模型部署', 'Select a model deployment') },
  ...sources.value.map(item => ({
    value: item.deployment_instance_id ?? '',
    label: `${item.name} · ${item.device ?? ''} (${item.ready ? text('就绪', 'Ready') : text('未启动', 'Stopped')})`,
    description: `${item.model_version_id ?? ''} · ${item.backend ?? ''}`,
  })),
])

const workflowSourceOptions = computed(() => [
  { value: '', label: text('请选择本地 Workflow 应用', 'Select a Workflow app') },
  ...workflowSources.value.map(item => {
    const versionText = item.display_version || item.workflow_app_version_id || item.application_id
    const sessionSummary = formatWorkflowSessionsSummary(item.model_sessions)
    return {
      value: item.workflow_runtime_id,
      label: `${item.name} (${item.ready ? text('运行中', 'Running') : text('未启动', 'Stopped')})`,
      description: sessionSummary ? `${versionText} · ${sessionSummary}` : versionText,
    }
  }),
])

const workflowHasCpuSession = computed(() =>
  Boolean(workflowSource.value?.ready && workflowSource.value.model_sessions?.some(isCpuWorkflowSession)),
)

const workflowImageOptions = computed(() => [
  { value: '', label: text('请选择图像输入', 'Select image input') },
  ...(workflowSource.value?.image_inputs ?? []).map(item => ({
    value: item.binding_id,
    label: item.label || item.binding_id,
    description: item.payload_type_id,
  })),
])

const workflowOutputOptions = computed(() => [
  { value: '', label: text('请选择输出结果', 'Select output') },
  ...(workflowSource.value?.outputs ?? []).map(item => ({
    value: item.binding_id,
    label: item.label || item.binding_id,
    description: item.payload_type_id,
  })),
])

const categoryFieldOptions = computed(() => [
  { value: 'class_name', label: text('类别名称 (class_name)', 'Class name (class_name)') },
  { value: 'class_id', label: text('类别编号 (class_id)', 'Class ID (class_id)') },
  { value: 'prompt_id', label: text('提示词标识 (prompt_id)', 'Prompt ID (prompt_id)') },
])

const targetCategoryOptions = computed(() => [
  { value: '', label: text('请选择目标类别', 'Select target class') },
  ...categories.value.map(category => ({
    value: String(category.id),
    label: category.name,
  })),
  { value: 'ignore', label: text('忽略此类别', 'Ignore class') },
])

const templateOptions = computed(() => [
  { value: '', label: text('加载已保存配置模板…', 'Load saved template…') },
  ...templates.value.map(tpl => ({
    value: tpl.id,
    label: tpl.name,
    description: tpl.source_kind === 'workflow-app' ? text('本地 Workflow 应用', 'Workflow App') : text('已部署训练模型', 'Deployment'),
  })),
])

const applyModeOptions = computed(() => [
  { value: 'review_candidates', label: text('生成候选后人工审阅（默认）', 'Generate candidates for review') },
  { value: 'auto_write_draft', label: text('批量运行自动写入草稿（仍需复核）', 'Auto-write batch results to draft') },
])

const parsedWorkflowThreshold = computed<{ valid: boolean; value: number | null }>(() => {
  const raw = workflowThresholdInput.value.trim()
  if (!raw) return { valid: true, value: null }
  const parsed = Number(raw)
  if (!Number.isFinite(parsed) || parsed < 0 || parsed > 1) {
    return { valid: false, value: null }
  }
  return { valid: true, value: parsed }
})

const workflowMappingValid = computed(() => {
  if (!workflowMappings.value.length) return false
  const seen = new Set<string>()
  let hasTarget = false
  for (const row of workflowMappings.value) {
    const key = row.outputKey.trim()
    if (!key || !row.target || seen.has(key)) return false
    seen.add(key)
    if (row.target !== 'ignore') hasTarget = true
  }
  return hasTarget
})

const deploymentValid = computed(
  () =>
    supportedTask.value &&
    Boolean(source.value?.ready) &&
    Boolean(source.value?.labels?.length) &&
    Boolean(source.value?.labels?.every((_, id) => mapping.value[id])) &&
    Boolean(source.value?.labels?.some((_, id) => mapping.value[id] !== 'ignore')) &&
    Number.isFinite(threshold.value) &&
    threshold.value >= 0 &&
    threshold.value <= 1 &&
    (!limitToSelection.value || props.selectedSamples.length > 0),
)

const workflowValid = computed(
  () =>
    workflowSupportedTask.value &&
    Boolean(workflowSource.value?.ready) &&
    Boolean(workflowImageInput.value) &&
    Boolean(workflowOutputBinding.value) &&
    Boolean(
      workflowSource.value?.text_inputs.every(
        item => !item.required || (workflowTextInputs.value[item.binding_id] ?? '').trim().length > 0,
      ),
    ) &&
    parsedWorkflowThreshold.value.valid &&
    workflowMappingValid.value &&
    (!limitToSelection.value || props.selectedSamples.length > 0),
)

const valid = computed(() =>
  sourceKind.value === 'workflow-app' ? workflowValid.value : deploymentValid.value,
)

const eligible = computed(
  () =>
    Boolean(trial.value) &&
    !configTainted.value &&
    trial.value?.state === 'succeeded' &&
    trial.value?.mode === 'trial',
)

const trialStatus = computed(() => {
  if (eligible.value) {
    return {
      tone: 'is-ok',
      label: text('试跑已通过，可启动批量运行', 'Trial passed, ready for batch'),
    }
  }
  if (trial.value && isWorking(trial.value.state)) {
    return {
      tone: 'is-info',
      label: text('试跑执行中…', 'Trial running…'),
    }
  }
  if (configTainted.value && trial.value) {
    return {
      tone: 'is-warn',
      label: text('配置已变更，需重新试跑', 'Config changed, re-run trial'),
    }
  }
  return {
    tone: 'is-neutral',
    label: text('需先完成小批试跑（最多 12 张）', 'Run trial first (up to 12 images)'),
  }
})

function isWorking(state: string) {
  return ['queued', 'running', 'waiting', 'paused'].includes(state)
}

function runStateLabel(state: string) {
  const names: Record<string, string> = {
    partial: text('部分成功', 'Partial'),
    waiting: text('等待推理空闲', 'Waiting'),
    queued: text('排队中', 'Queued'),
    running: text('运行中', 'Running'),
    paused: text('已暂停', 'Paused'),
    succeeded: text('已完成', 'Succeeded'),
    cancelled: text('已取消', 'Cancelled'),
    failed: text('失败', 'Failed'),
  }
  return names[state] ?? status(state)
}

function runStateTone(state: string) {
  if (state === 'succeeded') return 'is-ok'
  if (state === 'partial' || state === 'waiting' || state === 'cancelled') return 'is-warn'
  if (state === 'failed') return 'is-bad'
  return 'is-info'
}

function runProgressPercent(run: api.AutoAnnotationRun) {
  if (typeof run.percent === 'number') return run.percent
  const done = run.counts.succeeded + run.counts.failed
  return Math.round((100 * done) / Math.max(1, run.counts.total))
}

function mappingSummaryLabel(value: string | undefined) {
  if (!value) return text('待配置', 'Unmapped')
  if (value === 'ignore') return text('忽略', 'Ignore')
  return text('映射', 'Mapped')
}

function resetAutoMapping() {
  mapping.value = {}
  for (const [id, name] of source.value?.labels?.entries() ?? []) {
    const exact = categories.value.find(
      category => category.name.trim().toLowerCase() === name.trim().toLowerCase(),
    )
    mapping.value[id] = exact ? String(exact.id) : ''
  }
  markConfigChanged()
}

function seedWorkflowMappings(reset = false) {
  if (!reset && workflowMappings.value.length) return
  workflowMappings.value = categories.value.map(category => ({
    id: nextMappingRowId++,
    outputKey: category.name,
    target: String(category.id),
  }))
  if (reset) markConfigChanged()
}

function addWorkflowMappingRow() {
  workflowMappings.value = [
    ...workflowMappings.value,
    { id: nextMappingRowId++, outputKey: '', target: '' },
  ]
  markConfigChanged()
}

function removeWorkflowMappingRow(rowId: number) {
  if (workflowMappings.value.length <= 1) return
  workflowMappings.value = workflowMappings.value.filter(row => row.id !== rowId)
  markConfigChanged()
}

function setWorkflowTextInput(bindingId: string, nextValue: string) {
  workflowTextInputs.value = { ...workflowTextInputs.value, [bindingId]: nextValue }
  markConfigChanged()
}

function fillPromptsAndMappingsFromCategories() {
  const inputs = workflowSource.value?.text_inputs ?? []
  const primaryInput =
    inputs.find(item => item.binding_id.toLowerCase().includes('prompt')) ?? inputs[0]
  if (primaryInput) {
    const joined = categories.value
      .map(category => category.name.trim())
      .filter(Boolean)
      .join(', ')
    workflowTextInputs.value = {
      ...workflowTextInputs.value,
      [primaryInput.binding_id]: joined,
    }
  }
  seedWorkflowMappings(true)
}

function selectSource(nextId: string) {
  sourceId.value = nextId
  resetAutoMapping()
}

function selectWorkflowSource(nextId: string) {
  workflowRuntimeId.value = nextId
  const selected = workflowSource.value
  workflowImageInput.value = selected?.image_inputs[0]?.binding_id ?? ''
  workflowOutputBinding.value =
    selected?.outputs.find(item => item.payload_type_id === 'regions.v1')?.binding_id ??
    selected?.outputs[0]?.binding_id ??
    ''
  const nextTexts: Record<string, string> = {}
  for (const item of selected?.text_inputs ?? []) {
    nextTexts[item.binding_id] = workflowTextInputs.value[item.binding_id] ?? ''
  }
  workflowTextInputs.value = nextTexts
  seedWorkflowMappings(false)
  markConfigChanged()
}

function switchSourceKind(nextKind: 'deployment' | 'workflow-app') {
  if (sourceKind.value === nextKind) return
  sourceKind.value = nextKind
  markConfigChanged()
}

function markConfigChanged() {
  if (trial.value) configTainted.value = true
  trial.value = null
}

async function loadSources() {
  const canReadModels = !session.currentUser || session.hasScopes(['models:read'])
  if (!props.canRun || !supportedTask.value || !canReadModels) {
    sources.value = []
    return
  }
  const response = await api.listSources(props.job.id, sourceOffset.value)
  if (!disposed) sources.value = response.items
}

async function loadWorkflowSources() {
  const canReadWorkflows = !session.currentUser || session.hasScopes(['workflows:read'])
  if (!props.canRun || !workflowSupportedTask.value || !canReadWorkflows || !api.listWorkflowSources) {
    workflowSources.value = []
    return
  }
  const response = await api.listWorkflowSources(props.job.id, workflowSourceOffset.value)
  if (!disposed) workflowSources.value = response.items
}

async function loadTemplates() {
  if (!props.canRun || !api.listTemplates) {
    templates.value = []
    return
  }
  const response = await api.listTemplates(props.job.project_id, props.job.task_type)
  if (!disposed) templates.value = response.items
}

async function loadHistory() {
  clearTimeout(timer)
  const response = await api.listRuns(props.job.id, historyOffset.value)
  if (disposed) return
  history.value = response.items
  if (trial.value) {
    const updatedTrial = response.items.find(item => item.id === trial.value?.id)
    if (updatedTrial) trial.value = updatedTrial
  }
  if (response.items.some(item => isWorking(item.state))) {
    timer = setTimeout(() => void loadHistory(), 1500)
  }
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    await Promise.all([loadSources(), loadWorkflowSources(), loadTemplates(), loadHistory()])
  } catch (cause) {
    if (!disposed) error.value = (cause as Error).message
  } finally {
    if (!disposed) loading.value = false
  }
}

function applyTemplate(templateId: string) {
  selectedTemplateId.value = templateId
  const tpl = templates.value.find(item => item.id === templateId)
  if (!tpl) return
  const cfg = tpl.config
  if (tpl.source_kind === 'workflow-app') {
    sourceKind.value = 'workflow-app'
    workflowRuntimeId.value = String(cfg.workflow_runtime_id ?? '')
    workflowImageInput.value = String(cfg.image_input ?? '')
    workflowOutputBinding.value = String(cfg.output_binding ?? '')
    workflowCategoryField.value = (cfg.category_field as 'class_name' | 'class_id' | 'prompt_id') ?? 'class_name'
    workflowTextInputs.value = { ...((cfg.text_inputs as Record<string, string>) ?? {}) }
    workflowThresholdInput.value = cfg.score_threshold === null || cfg.score_threshold === undefined ? '' : String(cfg.score_threshold)
    const rawMap = (cfg.category_mapping as Record<string, number | null>) ?? {}
    workflowMappings.value = Object.entries(rawMap).map(([outputKey, target]) => ({
      id: nextMappingRowId++,
      outputKey,
      target: target === null ? 'ignore' : String(target),
    }))
  } else {
    sourceKind.value = 'deployment'
    sourceId.value = String(cfg.deployment_instance_id ?? '')
    threshold.value = typeof cfg.score_threshold === 'number' ? cfg.score_threshold : 0.3
    const rawMap = (cfg.category_mapping as Record<string, number | null>) ?? {}
    mapping.value = Object.fromEntries(
      Object.entries(rawMap).map(([k, target]) => [k, target === null ? 'ignore' : String(target)]),
    )
  }
  applyMode.value = cfg.apply_mode === 'auto_write_draft' ? 'auto_write_draft' : 'review_candidates'
  markConfigChanged()
}

function openSaveTemplate() {
  const baseName =
    sourceKind.value === 'workflow-app'
      ? workflowSource.value?.name || text('Workflow 模板', 'Workflow template')
      : source.value?.name || text('部署模板', 'Deployment template')
  templateName.value = `${baseName} · ${props.job.name}`.slice(0, 80)
  templateDialogOpen.value = true
}

async function confirmSaveTemplate() {
  const trimmed = templateName.value.trim()
  if (!trimmed || !valid.value || busy.value || !api.createTemplate) return
  templateDialogOpen.value = false
  const config: Record<string, unknown> =
    sourceKind.value === 'workflow-app'
      ? {
          workflow_runtime_id: workflowRuntimeId.value,
          image_input: workflowImageInput.value,
          text_inputs: { ...workflowTextInputs.value },
          output_binding: workflowOutputBinding.value,
          category_field: workflowCategoryField.value,
          category_mapping: Object.fromEntries(
            workflowMappings.value.map(row => [row.outputKey.trim(), row.target === 'ignore' ? null : Number(row.target)]),
          ),
          score_threshold: parsedWorkflowThreshold.value.value,
          apply_mode: applyMode.value,
        }
      : {
          deployment_instance_id: sourceId.value,
          category_mapping: Object.fromEntries(
            Object.entries(mapping.value).map(([id, target]) => [id, target === 'ignore' ? null : Number(target)]),
          ),
          score_threshold: threshold.value,
          apply_mode: applyMode.value,
        }
  await mutate(async () => {
    const created = await api.createTemplate({
      project_id: props.job.project_id,
      task_type: props.job.task_type,
      name: trimmed,
      source_kind: sourceKind.value,
      config,
    })
    selectedTemplateId.value = created.id
    await loadTemplates()
  })
}

function removeSelectedTemplate() {
  if (!selectedTemplateId.value || busy.value || !api.deleteTemplate) return
  const targetId = selectedTemplateId.value
  void mutate(async () => {
    await api.deleteTemplate(targetId)
    selectedTemplateId.value = ''
    await loadTemplates()
  })
}

function toggleCompareRun(runId: string) {
  if (compareIds.value.includes(runId)) {
    compareIds.value = compareIds.value.filter(id => id !== runId)
  } else if (compareIds.value.length < 2) {
    compareIds.value = [...compareIds.value, runId]
  } else {
    compareIds.value = [compareIds.value[1]!, runId]
  }
}

async function reuseTrial(run: api.AutoAnnotationRun) {
  if (run.source.kind === 'workflow-app') {
    const app = workflowSources.value.find(
      item => item.workflow_runtime_id === run.source.workflow_runtime_id,
    )
    if (!app || app.revision !== run.source.revision || !app.ready) {
      error.value = text(
        '当前应用实例已停止、不可用或版本已变化，请重新试跑确认。',
        'The workflow app is unavailable or changed. Please run a new trial.',
      )
      return
    }
    sourceKind.value = 'workflow-app'
    workflowRuntimeId.value = app.workflow_runtime_id
    workflowImageInput.value = run.image_input ?? app.image_inputs[0]?.binding_id ?? ''
    workflowOutputBinding.value =
      run.output_binding ??
      app.outputs.find(item => item.payload_type_id === 'regions.v1')?.binding_id ??
      app.outputs[0]?.binding_id ??
      ''
    workflowTextInputs.value = { ...(run.text_inputs ?? {}) }
    workflowCategoryField.value = run.category_field ?? 'class_name'
    workflowThresholdInput.value =
      run.score_threshold === null || run.score_threshold === undefined
        ? ''
        : String(run.score_threshold)
    workflowMappings.value = Object.entries(run.category_mapping).map(([outputKey, target]) => ({
      id: nextMappingRowId++,
      outputKey,
      target: target === null ? 'ignore' : String(target),
    }))
    await nextTick()
    trial.value = run
    configTainted.value = false
    return
  }

  const deployment = sources.value.find(
    item => item.deployment_instance_id === run.source.deployment_instance_id,
  )
  if (!deployment || deployment.revision !== run.source.revision || !deployment.ready) {
    error.value = text(
      '当前部署已停止、不可用或版本已变化，请重新试跑确认。',
      'The deployment is unavailable or changed. Please run a new trial.',
    )
    return
  }
  sourceKind.value = 'deployment'
  sourceId.value = deployment.deployment_instance_id ?? ''
  mapping.value = Object.fromEntries(
    Object.entries(run.category_mapping).map(([id, target]) => [
      id,
      target === null ? 'ignore' : String(target),
    ]),
  )
  threshold.value = run.score_threshold ?? 0.3
  await nextTick()
  trial.value = run
  configTainted.value = false
}

async function mutate(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await action()
    emit('changed')
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}

async function submit(mode: 'trial' | 'batch') {
  if (!valid.value || busy.value) return
  const chosen = limitToSelection.value ? props.selectedSamples : []
  const ids = mode === 'trial' ? chosen.slice(0, 12) : chosen
  let body:
    | Omit<api.StartDeploymentAutoAnnotation, 'request_id'>
    | Omit<api.StartWorkflowAutoAnnotation, 'request_id'>
  if (sourceKind.value === 'workflow-app') {
    if (!workflowSource.value) return
    const app = workflowSource.value
    const cleanedTexts = Object.fromEntries(
      app.text_inputs.map(item => [item.binding_id, workflowTextInputs.value[item.binding_id] ?? '']),
    )
    body = {
      source_kind: 'workflow-app',
      workflow_runtime_id: app.workflow_runtime_id,
      source_revision: app.revision,
      mode,
      sample_ids: ids,
      unannotated_only: unannotatedOnly.value,
      image_input: workflowImageInput.value,
      text_inputs: cleanedTexts,
      output_binding: workflowOutputBinding.value,
      category_field: workflowCategoryField.value,
      category_mapping: Object.fromEntries(
        workflowMappings.value.map(row => [
          row.outputKey.trim(),
          row.target === 'ignore' ? null : Number(row.target),
        ]),
      ),
      score_threshold: parsedWorkflowThreshold.value.value,
      apply_mode: mode === 'batch' ? applyMode.value : 'review_candidates',
      expected_rules_revision: props.job.rules_revision,
      trial_run_id: mode === 'batch' ? trial.value?.id ?? null : null,
    }
  } else {
    if (!source.value) return
    const deployment = source.value
    body = {
      source_kind: 'deployment',
      deployment_instance_id: deployment.deployment_instance_id ?? '',
      source_revision: deployment.revision,
      mode,
      sample_ids: ids,
      unannotated_only: unannotatedOnly.value,
      category_mapping: Object.fromEntries(
        Object.entries(mapping.value).map(([id, target]) => [
          id,
          target === 'ignore' ? null : Number(target),
        ]),
      ),
      score_threshold: threshold.value,
      apply_mode: mode === 'batch' ? applyMode.value : 'review_candidates',
      expected_rules_revision: props.job.rules_revision,
      trial_run_id: mode === 'batch' ? trial.value?.id ?? null : null,
    }
  }
  const signature = JSON.stringify(body)
  const requestId =
    pendingSubmission?.signature === signature
      ? pendingSubmission.id
      : crypto.randomUUID()
  pendingSubmission = { signature, id: requestId }
  await mutate(async () => {
    const run = await api.startRun(props.job.id, { ...body, request_id: requestId })
    pendingSubmission = undefined
    if (mode === 'trial') {
      trial.value = run
      configTainted.value = false
    }
    await loadHistory()
  })
}

function cancelRun(runId: string) {
  void mutate(async () => {
    await api.cancelRun(props.job.id, runId)
    await loadHistory()
  })
}

function retryRun(runId: string, scope: 'failed' | 'unfinished') {
  void mutate(async () => {
    const nextRun = await api.retryRun(props.job.id, runId, scope)
    if (nextRun.mode === 'trial') {
      trial.value = nextRun
      configTainted.value = false
    }
    await loadHistory()
  })
}

function openRunDetail(runId: string) {
  void router.push(
    `/annotations/${encodeURIComponent(props.job.id)}/auto-label/runs/${encodeURIComponent(runId)}`,
  )
}

function openRunReview(runId: string) {
  void router.push(
    `/annotations/${encodeURIComponent(props.job.id)}/auto-label/runs/${encodeURIComponent(runId)}/review`,
  )
}

watch(
  [
    threshold,
    workflowThresholdInput,
    workflowImageInput,
    workflowOutputBinding,
    workflowCategoryField,
    limitToSelection,
    unannotatedOnly,
    () => props.job.rules_revision,
  ],
  () => {
    markConfigChanged()
  },
)
watch(sourceOffset, () => void refresh())
watch(workflowSourceOffset, () => void refresh())
watch(historyOffset, () => void refresh())
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(timer)
})
void refresh()
</script>

<template>
  <section class="ann-auto-panel">
    <div v-if="error" class="annotation-error" role="alert">{{ error }}</div>

    <!-- 配置区域（仅可运行且作业处于 available 时开放新建配置） -->
    <section
      v-if="canRun && job.state === 'available'"
      class="annotation-panel ann-auto-card"
      :aria-label="text('自动标注配置', 'Auto annotation configuration')"
    >
      <div class="ann-auto-card__head">
        <div class="ann-source-switch" role="tablist" :aria-label="text('自动标注来源', 'Auto-label source kind')">
          <button
            type="button"
            role="tab"
            :aria-selected="sourceKind === 'deployment'"
            class="ann-source-switch__tab"
            :class="{ 'is-active': sourceKind === 'deployment' }"
            @click="switchSourceKind('deployment')"
          >
            {{ text('已部署训练模型', 'Trained Deployment') }}
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="sourceKind === 'workflow-app'"
            class="ann-source-switch__tab"
            :class="{ 'is-active': sourceKind === 'workflow-app' }"
            @click="switchSourceKind('workflow-app')"
          >
            {{ text('本地 Workflow 应用', 'Workflow App') }}
          </button>
        </div>

        <div class="ann-row-actions">
          <div class="ann-template-bar">
            <Select
              :model-value="selectedTemplateId"
              floating
              :options="templateOptions"
              :aria-label="text('配置模板', 'Configuration template')"
              @update:model-value="applyTemplate(String($event))"
            />
            <Button size="sm" variant="secondary" :disabled="!valid || busy" @click="openSaveTemplate">
              <BookmarkPlus :size="14" />
              {{ text('保存为模板', 'Save template') }}
            </Button>
            <Button
              v-if="selectedTemplateId"
              size="sm"
              variant="ghost"
              :disabled="busy"
              :title="text('删除所选模板', 'Delete template')"
              @click="removeSelectedTemplate"
            >
              <Trash2 :size="14" />
            </Button>
          </div>
          <Button size="sm" variant="secondary" :disabled="loading" @click="refresh">
            <RefreshCw :size="14" />
            {{ text('刷新', 'Refresh') }}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            @click="router.push(sourceKind === 'workflow-app' ? '/workflows/apps' : '/deployments')"
          >
            <ExternalLink :size="14" />
            {{ sourceKind === 'workflow-app' ? text('前往应用', 'Workflow Apps') : text('查看部署', 'Deployments') }}
          </Button>
        </div>
      </div>

      <template v-if="sourceKind === 'workflow-app'">
        <div v-if="!workflowSupportedTask" class="ann-callout is-warn">
          <Info :size="16" />
          <div class="ann-callout__content">
            <strong>{{ text('当前任务类型暂不支持本地 Workflow 应用自动预标注', 'Task type not supported yet') }}</strong>
            <p class="annotation-muted">
              {{ text('本地 Workflow 应用自动标注支持图像分类、目标检测与实例分割任务。', 'Workflow apps currently support classification, detection, and segmentation jobs.') }}
            </p>
          </div>
        </div>

        <template v-else>
          <div class="ann-auto-grid">
            <label class="ann-field">
              <span class="ann-field__label">{{ text('本地 Workflow 应用实例', 'Workflow app instance') }}</span>
              <div class="ann-select-row">
                <Select
                  :model-value="workflowRuntimeId"
                  floating
                  :options="workflowSourceOptions"
                  :aria-label="text('本地 Workflow 应用', 'Workflow app instance')"
                  @update:model-value="selectWorkflowSource(String($event))"
                />
                <Button v-if="workflowSourceOffset > 0" size="sm" variant="ghost" @click="workflowSourceOffset = Math.max(0, workflowSourceOffset - 20)">
                  {{ text('上一页', 'Prev') }}
                </Button>
                <Button v-if="workflowSources.length === 20" size="sm" variant="ghost" @click="workflowSourceOffset += 20">
                  {{ text('下一页', 'Next') }}
                </Button>
              </div>
            </label>

            <label class="ann-field">
              <span class="ann-field__label">{{ text('最低分数阈值（可选）', 'Score threshold (optional)') }}</span>
              <input
                v-model="workflowThresholdInput"
                type="number"
                min="0"
                max="1"
                step="0.05"
                :placeholder="text('留空表示不过滤无分候选', 'Blank to keep unscored results')"
                :aria-label="text('Workflow 最低分数', 'Workflow minimum score')"
              />
            </label>
          </div>

          <div v-if="!workflowSources.length && !loading" class="ann-callout is-warn">
            <Info :size="16" />
            <div class="ann-callout__content">
              <strong>{{ text('暂无可用的本地 Workflow 应用实例', 'No Workflow app instances') }}</strong>
              <p class="annotation-muted">
                {{ text('请先在应用页面为当前项目发布并手动启动一个本地 Workflow 应用实例。', 'Create and manually start a local Workflow app instance for this project first.') }}
              </p>
            </div>
            <Button size="sm" variant="secondary" @click="router.push('/workflows/apps')">
              {{ text('前往应用', 'Open apps') }}
            </Button>
          </div>

          <div v-if="workflowSource" class="ann-source-summary">
            <span>{{ text('应用名称', 'App') }}: <strong>{{ workflowSource.name }}</strong></span>
            <span>{{ text('应用版本', 'Version') }}: <strong>{{ workflowSource.display_version || workflowSource.workflow_app_version_id || '—' }}</strong></span>
            <span class="ann-check-pill" :class="workflowSource.ready ? 'is-ok' : 'is-bad'">
              {{ workflowSource.ready ? text('运行中 · 可用', 'Running · Ready') : text('未启动', 'Stopped') }}
            </span>
            <span
              v-for="sess in workflowSource.model_sessions ?? []"
              :key="`${sess.loader_node_id}:${sess.model_asset_id}`"
              class="ann-check-pill"
              :class="isCpuWorkflowSession(sess) ? 'is-warn' : 'is-info'"
            >
              {{ formatWorkflowModelSessionBadge(sess) }}
            </span>
          </div>

          <div v-if="workflowHasCpuSession" class="ann-callout is-warn">
            <Info :size="16" />
            <div class="ann-callout__content">
              <span>{{ text('检测到部分模型当前运行在 CPU 模式，单图推理耗时较 GPU 明显偏慢；如需加速可在应用参数启用 NF4 或释放显存后重启。', 'One or more sessions are running on CPU; per-image inference will be slower than GPU/NF4.') }}</span>
            </div>
          </div>

          <div v-if="workflowSource && !workflowSource.ready" class="ann-callout is-warn">
            <Info :size="16" />
            <div class="ann-callout__content">
              <span>{{ text('当前应用未处于运行中状态；系统不会自动启停应用，请先在应用页面手动启动后再试跑。', 'This app is stopped. Auto-annotation never auto-starts apps; start it manually in Workflow Apps first.') }}</span>
            </div>
            <Button size="sm" variant="secondary" @click="router.push('/workflows/apps')">
              {{ text('前往应用', 'Open apps') }}
            </Button>
          </div>

          <div v-if="workflowSource" class="ann-wf-bindings-grid">
            <label class="ann-field">
              <span class="ann-field__label">{{ text('图像输入接口', 'Image input') }}</span>
              <Select
                :model-value="workflowImageInput"
                floating
                :options="workflowImageOptions"
                :aria-label="text('图像输入', 'Image input')"
                @update:model-value="workflowImageInput = String($event)"
              />
            </label>

            <label class="ann-field">
              <span class="ann-field__label">{{ text('输出结果接口', 'Output binding') }}</span>
              <Select
                :model-value="workflowOutputBinding"
                floating
                :options="workflowOutputOptions"
                :aria-label="text('输出结果', 'Output binding')"
                @update:model-value="workflowOutputBinding = String($event)"
              />
            </label>

            <label class="ann-field">
              <span class="ann-field__label">{{ text('类别归属字段', 'Category field') }}</span>
              <Select
                :model-value="workflowCategoryField"
                floating
                :options="categoryFieldOptions"
                :aria-label="text('类别归属字段', 'Category field')"
                @update:model-value="workflowCategoryField = String($event) as 'class_name' | 'class_id' | 'prompt_id'"
              />
            </label>
          </div>

          <div v-if="workflowSource?.text_inputs.length" class="ann-wf-prompts">
            <div class="ann-panel-heading">
              <strong>{{ text('文本 / 提示输入（全批次共用）', 'Text / prompt inputs') }}</strong>
              <Button
                v-if="categories.length"
                size="sm"
                variant="ghost"
                @click="fillPromptsAndMappingsFromCategories"
              >
                <Sparkles :size="14" />
                {{ text('从作业类别填充提示与映射', 'Fill prompts & mappings') }}
              </Button>
            </div>
            <div class="ann-wf-bindings-grid">
              <label v-for="item in workflowSource.text_inputs" :key="item.binding_id" class="ann-field">
                <span class="ann-field__label">
                  {{ item.label || item.binding_id }}
                  <span v-if="item.required" class="annotation-muted">({{ text('必填', 'Required') }})</span>
                </span>
                <input
                  :value="workflowTextInputs[item.binding_id] ?? ''"
                  type="text"
                  :placeholder="text('输入提示词或分类文本', 'Enter prompt or text')"
                  :aria-label="`${text('文本输入', 'Text input')} ${item.label || item.binding_id}`"
                  @input="setWorkflowTextInput(item.binding_id, ($event.target as HTMLInputElement).value)"
                />
              </label>
            </div>
          </div>

          <!-- Workflow 应用输出类别映射表 -->
          <div v-if="workflowSource" class="ann-mapping-section">
            <div class="ann-panel-heading">
              <strong>{{ text('类别映射', 'Class mapping') }}</strong>
              <div class="ann-row-actions">
                <Button size="sm" variant="ghost" @click="seedWorkflowMappings(true)">
                  <Sparkles :size="14" />
                  {{ text('重置为作业类别', 'Reset to job classes') }}
                </Button>
                <Button size="sm" variant="secondary" @click="addWorkflowMappingRow">
                  <Plus :size="14" />
                  {{ text('添加映射', 'Add mapping') }}
                </Button>
              </div>
            </div>
            <div class="ann-table-wrap">
              <table class="ann-table" :aria-label="text('Workflow 类别映射表', 'Workflow category mapping table')">
                <colgroup>
                  <col style="width: 36%" />
                  <col style="width: 40%" />
                  <col style="width: 14%" />
                  <col style="width: 10%" />
                </colgroup>
                <thead>
                  <tr>
                    <th>{{ text('应用输出类别值', 'Output value') }}</th>
                    <th>{{ text('目标标注类别', 'Target class') }}</th>
                    <th>{{ text('状态', 'Status') }}</th>
                    <th>{{ text('操作', 'Action') }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in workflowMappings" :key="row.id">
                    <td>
                      <input
                        v-model="row.outputKey"
                        type="text"
                        class="ann-inline-input"
                        :placeholder="text('与输出字段值一致，如 bolt', 'Output value, e.g. bolt')"
                        :aria-label="text('应用输出类别值', 'Output category value')"
                        @input="markConfigChanged"
                      />
                    </td>
                    <td>
                      <Select
                        :model-value="row.target"
                        floating
                        :options="targetCategoryOptions"
                        :aria-label="`${text('目标类别', 'Target class')} ${row.outputKey || row.id}`"
                        @update:model-value="row.target = String($event); markConfigChanged()"
                      />
                    </td>
                    <td>
                      <span
                        class="ann-check-pill"
                        :class="row.target === 'ignore' ? 'is-neutral' : row.target ? 'is-ok' : 'is-warn'"
                      >
                        {{ mappingSummaryLabel(row.target) }}
                      </span>
                    </td>
                    <td class="ann-actions-cell">
                      <Button
                        size="sm"
                        variant="ghost"
                        :disabled="workflowMappings.length <= 1"
                        :title="text('删除映射行', 'Remove row')"
                        @click="removeWorkflowMappingRow(row.id)"
                      >
                        <Trash2 :size="14" />
                      </Button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </template>
      </template>

      <div v-else-if="!supportedTask" class="ann-callout is-warn">
        <Info :size="16" />
        <div class="ann-callout__content">
          <strong>{{ text('当前任务类型暂不支持训练部署自动预标注', 'Task type not supported yet') }}</strong>
          <p class="annotation-muted">
            {{ text('已部署训练模型自动标注支持分类、检测、实例分割、旋转框与关键点任务；语义分割与异常标注请直接进入编辑器标注。', 'Trained deployments support classification, detection, segmentation, OBB, and pose jobs.') }}
          </p>
        </div>
      </div>

      <template v-else>
        <!-- 来源选择与模型元数据 -->
        <div class="ann-auto-grid">
          <label class="ann-field">
            <span class="ann-field__label">{{ text('训练部署实例', 'Deployment instance') }}</span>
            <div class="ann-select-row">
              <Select
                :model-value="sourceId"
                floating
                :options="sourceOptions"
                :aria-label="text('训练部署', 'Training deployment')"
                @update:model-value="selectSource(String($event))"
              />
              <Button v-if="sourceOffset > 0" size="sm" variant="ghost" @click="sourceOffset = Math.max(0, sourceOffset - 20)">
                {{ text('上一页', 'Prev') }}
              </Button>
              <Button v-if="sources.length === 20" size="sm" variant="ghost" @click="sourceOffset += 20">
                {{ text('下一页', 'Next') }}
              </Button>
            </div>
          </label>

          <label class="ann-field">
            <span class="ann-field__label">{{ text('最低置信度阈值', 'Score threshold') }}</span>
            <input
              v-model.number="threshold"
              type="number"
              min="0"
              max="1"
              step="0.05"
              :aria-label="text('最低分数', 'Minimum score')"
            />
          </label>
        </div>

        <div v-if="!sources.length && !loading" class="ann-callout is-warn">
          <Info :size="16" />
          <div class="ann-callout__content">
            <strong>{{ text('暂无匹配的训练部署', 'No matching deployments') }}</strong>
            <p class="annotation-muted">
              {{ text('请先在部署页面为当前项目创建一个同任务类型的训练模型部署并启动异步推理通道。', 'Create an active training deployment for this project and task type first.') }}
            </p>
          </div>
          <Button size="sm" variant="secondary" @click="router.push('/deployments')">
            {{ text('前往部署', 'Go to deployments') }}
          </Button>
        </div>

        <div v-if="source" class="ann-source-summary">
          <span>{{ text('模型版本', 'Model version') }}: <strong>{{ source.model_version_id }}</strong></span>
          <span>{{ text('推理后端', 'Backend') }}: <strong>{{ source.backend }}</strong></span>
          <span>{{ text('设备', 'Device') }}: <strong>{{ source.device }}</strong></span>
          <span class="ann-check-pill" :class="source.ready ? 'is-ok' : 'is-bad'">
            {{ source.ready ? text('已就绪', 'Ready') : text('未启动', 'Unavailable') }}
          </span>
        </div>

        <div v-if="source && !source.ready" class="ann-callout is-warn">
          <Info :size="16" />
          <span>{{ text('该部署需要启动异步推理通道并提供明确的类别列表后才能试跑。', 'Start asynchronous inference and ensure labels are defined before running.') }}</span>
        </div>

        <!-- 类别映射表 -->
        <div v-if="source" class="ann-mapping-section">
          <div class="ann-panel-heading">
            <strong>{{ text('类别映射', 'Class mapping') }}</strong>
            <Button size="sm" variant="ghost" @click="resetAutoMapping">
              <Sparkles :size="14" />
              {{ text('按同名自动匹配', 'Auto-match names') }}
            </Button>
          </div>
          <div class="ann-table-wrap">
            <table class="ann-table" :aria-label="text('模型类别映射表', 'Category mapping table')">
              <colgroup>
                <col style="width: 34%" />
                <col style="width: 48%" />
                <col style="width: 18%" />
              </colgroup>
              <thead>
                <tr>
                  <th>{{ text('模型输出类别', 'Model class') }}</th>
                  <th>{{ text('目标标注类别', 'Target class') }}</th>
                  <th>{{ text('映射状态', 'Status') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(name, id) in source.labels" :key="id">
                  <td :title="name"><strong class="ann-ellipsis">{{ name }}</strong></td>
                  <td>
                    <Select
                      :model-value="mapping[id] ?? ''"
                      floating
                      :options="targetCategoryOptions"
                      :aria-label="`${text('映射类别', 'Map class')} ${name}`"
                      @update:model-value="mapping[id] = String($event); markConfigChanged()"
                    />
                  </td>
                  <td>
                    <span
                      class="ann-check-pill"
                      :class="mapping[id] === 'ignore' ? 'is-neutral' : mapping[id] ? 'is-ok' : 'is-warn'"
                    >
                      {{ mappingSummaryLabel(mapping[id]) }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>

      <!-- 范围、保护策略与执行按钮（两种来源共用） -->
      <div
        v-if="(sourceKind === 'workflow-app' && workflowSupportedTask) || (sourceKind === 'deployment' && supportedTask)"
        class="ann-auto-footer"
      >
        <div class="ann-auto-options">
          <label class="ann-check-inline">
            <input v-model="limitToSelection" type="checkbox" />
            <span>{{ text('仅选中样本', 'Selected only') }} ({{ selectedSamples.length }})</span>
          </label>
          <label class="ann-check-inline">
            <input v-model="unannotatedOnly" type="checkbox" />
            <span>{{ text('仅未标注样本', 'Unannotated only') }}</span>
          </label>
          <div class="ann-apply-mode">
            <Select
              :model-value="applyMode"
              floating
              :options="applyModeOptions"
              :aria-label="text('批量结果应用方式', 'Batch apply mode')"
              @update:model-value="applyMode = $event as 'review_candidates' | 'auto_write_draft'"
            />
          </div>
          <span
            class="ann-protection-badge"
            tabindex="0"
            :title="text('自动标注仅写入待审阅候选或未编辑草稿；绝不会覆盖人工修改或自动设为已通过。', 'Auto-annotation never overwrites manual annotations or auto-approves drafts.')"
          >
            <Lock :size="13" />
            {{ text('人工标注保护：已固定开启', 'Manual edits protected') }}
            <Info :size="13" />
          </span>
        </div>

        <div class="ann-row-actions">
          <span class="ann-check-pill" :class="trialStatus.tone">
            <CheckCircle2 v-if="eligible" :size="13" />
            {{ trialStatus.label }}
          </span>
          <Button size="sm" variant="primary" :disabled="!valid || busy" @click="submit('trial')">
            <Play :size="14" />
            {{ text('试跑（最多 12 张）', 'Run trial (max 12)') }}
          </Button>
          <Button
            size="sm"
            :variant="eligible ? 'primary' : 'secondary'"
            :disabled="!valid || !eligible || busy"
            @click="submit('batch')"
          >
            {{ text('开始批量运行', 'Start batch run') }}
          </Button>
        </div>
      </div>
    </section>

    <!-- 当前活跃 / 最近一次运行实时摘要卡 -->
    <section
      v-if="latestRun"
      class="annotation-panel ann-auto-card"
      :aria-label="text('当前运行摘要', 'Latest run summary')"
    >
      <div class="ann-auto-card__head">
        <div class="ann-row-actions">
          <span class="annotation-badge">
            {{ latestRun.mode === 'trial' ? text('试跑', 'Trial') : text('批量', 'Batch') }}
          </span>
          <strong>{{ latestRun.source.name }}</strong>
          <span class="ann-check-pill" :class="runStateTone(latestRun.state)">
            {{ runStateLabel(latestRun.state) }}
          </span>
          <span class="annotation-muted">{{ formatSystemDateTime(latestRun.created_at, 'minutes') }}</span>
        </div>

        <div class="ann-row-actions">
          <Button
            v-if="isWorking(latestRun.state) && canRun"
            size="sm"
            variant="danger"
            :disabled="busy"
            @click="cancelRun(latestRun.id)"
          >
            <Square :size="13" />
            {{ text('取消运行', 'Cancel') }}
          </Button>
          <Button
            v-if="latestRun.counts.succeeded > 0"
            size="sm"
            variant="primary"
            @click="openRunReview(latestRun.id)"
          >
            {{ text('审阅候选', 'Review candidates') }}
          </Button>
          <Button size="sm" variant="secondary" @click="openRunDetail(latestRun.id)">
            {{ text('查看详情', 'Run details') }}
          </Button>
        </div>
      </div>

      <TaskProgress
        v-if="isWorking(latestRun.state)"
        :percent="runProgressPercent(latestRun)"
        :label="text('自动标注执行进度', 'Auto-annotation progress')"
      />

      <div class="ann-run-metrics">
        <span>{{ text('总样本', 'Total') }} <strong>{{ latestRun.counts.total }}</strong></span>
        <span>{{ text('成功', 'Succeeded') }} <strong>{{ latestRun.counts.succeeded }}</strong></span>
        <span v-if="latestRun.zero_candidates">{{ text('零候选', 'Zero candidates') }} <strong>{{ latestRun.zero_candidates }}</strong></span>
        <span>{{ text('失败', 'Failed') }} <strong>{{ latestRun.counts.failed }}</strong></span>
        <span v-if="latestRun.counts.cancelled">{{ text('已取消', 'Cancelled') }} <strong>{{ latestRun.counts.cancelled }}</strong></span>
        <span v-if="latestRun.candidate_counts">{{ text('待审候选', 'Pending candidates') }} <strong>{{ latestRun.candidate_counts.pending }}</strong></span>
        <span v-if="latestRun.candidate_counts">{{ text('已转草稿', 'Accepted') }} <strong>{{ latestRun.candidate_counts.accepted }}</strong></span>
      </div>

      <div v-if="latestRun.error" class="annotation-error" role="status">{{ latestRun.error }}</div>
    </section>

    <!-- 运行历史表格 -->
    <section class="annotation-panel ann-auto-card" :aria-label="text('自动标注运行记录', 'Auto annotation runs')">
      <div class="ann-auto-card__head">
        <strong>{{ text('运行历史', 'Run history') }} ({{ history.length }})</strong>
        <div class="ann-row-actions">
          <Button
            size="sm"
            variant="secondary"
            :disabled="compareIds.length !== 2"
            @click="compareOpen = true"
          >
            <ArrowLeftRight :size="14" />
            {{ text(`A/B 对比 (${compareIds.length}/2)`, `Compare (${compareIds.length}/2)`) }}
          </Button>
          <Button v-if="historyOffset > 0" size="sm" variant="secondary" @click="historyOffset = Math.max(0, historyOffset - 20)">
            {{ text('较新运行', 'Newer') }}
          </Button>
          <Button v-if="history.length === 20" size="sm" variant="secondary" @click="historyOffset += 20">
            {{ text('更早运行', 'Older') }}
          </Button>
        </div>
      </div>

      <div class="ann-table-wrap">
        <table class="ann-table" style="min-width: 880px" :aria-label="text('自动标注运行列表', 'Auto-annotation runs table')">
          <colgroup>
            <col style="width: 40px" />
            <col style="width: 58px" />
            <col />
            <col style="width: 138px" />
            <col style="width: 96px" />
            <col style="width: 108px" />
            <col style="width: 144px" />
            <col style="width: 192px" />
          </colgroup>
          <thead>
            <tr>
              <th>{{ text('比', 'AB') }}</th>
              <th>{{ text('模式', 'Mode') }}</th>
              <th>{{ text('模型来源', 'Source') }}</th>
              <th>{{ text('样本进度', 'Progress') }}</th>
              <th>{{ text('状态', 'Status') }}</th>
              <th>{{ text('候选统计', 'Candidates') }}</th>
              <th>{{ text('创建时间', 'Created') }}</th>
              <th>{{ text('操作', 'Actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!history.length">
              <td colspan="8" class="annotation-muted">{{ text('暂无自动标注运行记录', 'No auto-annotation runs yet') }}</td>
            </tr>
            <tr v-for="run in history" :key="run.id">
              <td>
                <input
                  type="checkbox"
                  :checked="compareIds.includes(run.id)"
                  :disabled="run.counts.succeeded === 0"
                  :aria-label="text(`选择运行 ${run.id} 参与对比`, `Select run ${run.id} for comparison`)"
                  @change="toggleCompareRun(run.id)"
                />
              </td>
              <td>
                <span class="annotation-badge">
                  {{ run.mode === 'trial' ? text('试跑', 'Trial') : text('批量', 'Batch') }}
                </span>
              </td>
              <td
                :title="`${run.source.name} (${run.source.kind === 'workflow-app' ? (run.source.display_version || text('Workflow 应用', 'Workflow app')) : `${run.source.backend ?? ''} · ${run.source.device ?? ''}`})`"
              >
                <strong class="ann-ellipsis">{{ run.source.name }}</strong>
                <div class="annotation-muted ann-ellipsis" style="font-size: 12px">
                  {{
                    run.source.kind === 'workflow-app'
                      ? `${text('Workflow 应用', 'Workflow app')} · ${run.source.display_version || run.source.workflow_app_version_id || '—'}`
                      : `${run.source.backend ?? ''} · ${run.source.device ?? ''}`
                  }}
                </div>
              </td>
              <td>
                <TaskProgress compact :percent="runProgressPercent(run)" :failed="run.state === 'failed'" />
                <small class="annotation-muted">
                  {{ run.counts.succeeded }}/{{ run.counts.total }}
                  <template v-if="run.counts.failed"> · {{ text(`失败 ${run.counts.failed}`, `failed ${run.counts.failed}`) }}</template>
                </small>
              </td>
              <td>
                <span class="ann-check-pill" :class="runStateTone(run.state)">{{ runStateLabel(run.state) }}</span>
              </td>
              <td class="ann-num">
                <template v-if="run.candidate_counts">
                  {{ text('待审', 'Pending') }} {{ run.candidate_counts.pending }} / {{ run.candidate_counts.total }}
                </template>
                <template v-else>-</template>
              </td>
              <td class="ann-ellipsis" :title="formatSystemDateTime(run.created_at, 'minutes')">
                {{ formatSystemDateTime(run.created_at, 'minutes') }}
              </td>
              <td class="ann-actions-cell">
                <div class="ann-row-actions">
                  <Button size="sm" variant="ghost" @click="openRunDetail(run.id)">
                    {{ text('详情', 'Details') }}
                  </Button>
                  <Button
                    v-if="run.counts.succeeded > 0"
                    size="sm"
                    variant="ghost"
                    @click="openRunReview(run.id)"
                  >
                    {{ text('审阅', 'Review') }}
                  </Button>
                  <Button
                    v-if="canRun && job.state === 'available' && run.mode === 'trial' && run.state === 'succeeded'"
                    size="sm"
                    variant="ghost"
                    @click="reuseTrial(run)"
                  >
                    {{ text('复用配置', 'Reuse') }}
                  </Button>
                  <Button
                    v-if="canRun && job.state === 'available' && !isWorking(run.state) && run.counts.failed > 0"
                    size="sm"
                    variant="ghost"
                    :disabled="busy"
                    @click="retryRun(run.id, 'failed')"
                  >
                    <RotateCcw :size="13" />
                    {{ text('重试失败', 'Retry failed') }}
                  </Button>
                  <Button
                    v-if="canRun && job.state === 'available' && !isWorking(run.state) && (run.counts.unfinished > 0 || run.counts.cancelled > 0)"
                    size="sm"
                    variant="ghost"
                    :disabled="busy"
                    @click="retryRun(run.id, 'unfinished')"
                  >
                    {{ text('继续剩余', 'Resume') }}
                  </Button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <ConfirmDialog
      v-if="templateDialogOpen"
      :title="text('保存为自动标注模板', 'Save as template')"
      :confirm-label="text('保存模板', 'Save template')"
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="primary"
      :confirm-disabled="!templateName.trim()"
      @confirm="confirmSaveTemplate"
      @cancel="templateDialogOpen = false"
    >
      <label class="ann-field">
        <span class="ann-field__label">{{ text('模板名称', 'Template name') }}</span>
        <input
          v-model="templateName"
          type="text"
          maxlength="255"
          :aria-label="text('模板名称输入框', 'Template name input')"
        />
      </label>
    </ConfirmDialog>

    <AutoAnnotationTrialCompareDialog
      v-if="compareOpen && compareIds.length === 2"
      :job="job"
      :left-run-id="compareIds[0]!"
      :right-run-id="compareIds[1]!"
      @close="compareOpen = false"
    />
  </section>
</template>

<style scoped>
.ann-auto-panel {
  display: grid;
  gap: 14px;
}
.ann-auto-card {
  display: grid;
  gap: 14px;
}
.ann-auto-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.ann-source-switch {
  display: inline-flex;
  gap: 6px;
  padding: 3px;
  border: 1px solid var(--am-border);
  border-radius: 8px;
  background: var(--am-surface-muted);
}
.ann-source-switch__tab {
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--am-text-muted);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  padding: 6px 12px;
  cursor: pointer;
}
.ann-source-switch__tab.is-active {
  background: var(--am-surface);
  color: var(--am-brand-primary);
  font-weight: 600;
  box-shadow: 0 1px 2px rgb(0 0 0 / 0.06);
}
.ann-callout {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: 8px;
  background: var(--am-surface-muted);
  font-size: 13px;
}
.ann-callout.is-warn {
  background: color-mix(in srgb, #f59e0b 10%, var(--am-surface));
  border-color: color-mix(in srgb, #f59e0b 32%, var(--am-border));
}
.ann-callout.is-info {
  background: color-mix(in srgb, #3b82f6 8%, var(--am-surface));
  border-color: color-mix(in srgb, #3b82f6 28%, var(--am-border));
}
.ann-callout__content {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 2px;
}
.ann-callout__content p {
  margin: 0;
  font-size: 12px;
}
.ann-auto-grid {
  display: grid;
  grid-template-columns: minmax(260px, 1fr) 180px;
  gap: 12px;
  align-items: end;
}
.ann-field {
  display: grid;
  gap: 6px;
}
.ann-field__label {
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-select-row {
  display: flex;
  gap: 8px;
  align-items: center;
}
.ann-select-row :deep(.ui-select) {
  flex: 1;
  min-width: 0;
}
.ann-template-bar {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.ann-template-bar :deep(.ui-select) {
  min-width: 185px;
}
.ann-apply-mode :deep(.ui-select) {
  min-width: 220px;
}
.ann-wf-bindings-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px;
}
.ann-wf-prompts {
  display: grid;
  gap: 8px;
}
.ann-inline-input {
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.ann-source-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 18px;
  padding: 8px 12px;
  border: 1px solid var(--am-border);
  border-radius: 8px;
  background: var(--am-surface-muted);
  font-size: 13px;
}
.ann-mapping-section {
  display: grid;
  gap: 8px;
}
.ann-panel-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ann-auto-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding-top: 8px;
  border-top: 1px solid var(--am-border);
}
.ann-auto-options {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
  font-size: 13px;
}
.ann-check-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}
.ann-protection-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--am-border);
  background: var(--am-surface-muted);
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-run-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 20px;
  font-size: 13px;
  color: var(--am-text-muted);
}
.ann-run-metrics strong {
  color: var(--am-text-strong);
  margin-left: 4px;
}
@media (max-width: 720px) {
  .ann-auto-grid {
    grid-template-columns: 1fr;
  }
}
</style>
