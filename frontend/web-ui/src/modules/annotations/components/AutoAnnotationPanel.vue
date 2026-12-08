<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Info, Lock, Play, Square } from '@lucide/vue'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Select from '@/shared/ui/components/Select.vue'
import WizardFooter from '@/shared/ui/components/WizardFooter.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import type { AnnotationJob } from '../services/annotation.service'
import * as api from '../services/auto-annotation.service'
import {
  formatWorkflowSessionsSummary,
  isCpuWorkflowSession,
} from '../services/auto-annotation.service'
import AutoAnnotationHistoryTable from './AutoAnnotationHistoryTable.vue'
import AutoAnnotationMappingSection, {
  type WorkflowMappingRow,
} from './AutoAnnotationMappingSection.vue'
import AutoAnnotationTargetBar from './AutoAnnotationTargetBar.vue'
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
const workflowMappings = ref<WorkflowMappingRow[]>([])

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

const sourceTabs = computed(() => [
  { id: 'deployment', label: text('已部署训练模型', 'Trained Deployment') },
  { id: 'workflow-app', label: text('本地 Workflow 应用', 'Workflow App') },
])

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

const trialStatus = computed<{ tone: StatusBadgeTone; label: string }>(() => {
  if (eligible.value) {
    return {
      tone: 'success',
      label: text('试跑已通过，可启动批量运行', 'Trial passed, ready for batch'),
    }
  }
  if (trial.value && isWorking(trial.value.state)) {
    return {
      tone: 'info',
      label: text('试跑执行中…', 'Trial running…'),
    }
  }
  if (configTainted.value && trial.value) {
    return {
      tone: 'warning',
      label: text('配置已变更，需重新试跑', 'Config changed, re-run trial'),
    }
  }
  return {
    tone: 'neutral',
    label: text('需先完成小批试跑（最多 12 张）', 'Run trial first (up to 12 images)'),
  }
})

const showWorkbenchColumns = computed(() => {
  if (sourceKind.value === 'workflow-app') {
    return workflowSupportedTask.value && workflowSources.value.length > 0
  }
  return supportedTask.value && sources.value.length > 0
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

function stateBadgeTone(state: string): StatusBadgeTone {
  if (state === 'succeeded') return 'success'
  if (state === 'partial' || state === 'waiting' || state === 'cancelled') return 'warning'
  if (state === 'failed') return 'danger'
  return 'info'
}

function runProgressPercent(run: api.AutoAnnotationRun) {
  if (typeof run.percent === 'number') return run.percent
  const done = run.counts.succeeded + run.counts.failed
  return Math.round((100 * done) / Math.max(1, run.counts.total))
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

function updateDeploymentMapping(modelClassId: number, target: string) {
  mapping.value[modelClassId] = target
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
    <InlineError v-if="error" :message="error" />

    <!-- 最近一次 / 活跃运行摘要卡 -->
    <section
      v-if="latestRun"
      class="annotation-panel ann-auto-status-card"
      :aria-label="text('当前运行摘要', 'Latest run summary')"
    >
      <div class="ann-auto-status-card__head">
        <div class="ann-row-actions">
          <span class="annotation-badge">
            {{ latestRun.mode === 'trial' ? text('试跑', 'Trial') : text('批量', 'Batch') }}
          </span>
          <strong>{{ latestRun.source.name }}</strong>
          <StatusBadge
            with-dot
            :tone="stateBadgeTone(latestRun.state)"
            :label="runStateLabel(latestRun.state)"
          />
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

      <InlineError v-if="latestRun.error" :message="latestRun.error" />
    </section>

    <!-- 自动标注配置工作台（TargetBar + 左右双栏 + WizardFooter） -->
    <section
      v-if="canRun && job.state === 'available'"
      class="annotation-panel ann-auto-card"
      :aria-label="text('自动标注配置', 'Auto annotation configuration')"
    >
      <AutoAnnotationTargetBar
        :source-kind="sourceKind"
        :source-tabs="sourceTabs"
        :selected-template-id="selectedTemplateId"
        :template-options="templateOptions"
        :valid="valid"
        :busy="busy"
        :loading="loading"
        :workflow-supported-task="workflowSupportedTask"
        :supported-task="supportedTask"
        :workflow-runtime-id="workflowRuntimeId"
        :workflow-source="workflowSource"
        :workflow-source-options="workflowSourceOptions"
        :workflow-source-offset="workflowSourceOffset"
        :workflow-sources-count="workflowSources.length"
        :source-id="sourceId"
        :source="source"
        :source-options="sourceOptions"
        :source-offset="sourceOffset"
        :sources-count="sources.length"
        @update:source-kind="switchSourceKind"
        @update:workflow-runtime-id="selectWorkflowSource"
        @update:source-id="selectSource"
        @update:workflow-source-offset="workflowSourceOffset = $event"
        @update:source-offset="sourceOffset = $event"
        @apply-template="applyTemplate"
        @open-save-template="openSaveTemplate"
        @remove-selected-template="removeSelectedTemplate"
        @refresh="refresh"
        @open-external="router.push(sourceKind === 'workflow-app' ? '/workflows/apps' : '/deployments')"
      />

      <!-- 来源不支持 / 空状态 / 未启动提醒 -->
      <InlineMessage
        v-if="sourceKind === 'workflow-app' && !workflowSupportedTask"
        tone="warning"
        :message="text('当前任务类型暂不支持本地 Workflow 应用自动预标注：支持图像分类、目标检测与实例分割任务。', 'Workflow apps currently support classification, detection, and segmentation jobs.')"
      />
      <InlineMessage
        v-else-if="sourceKind === 'workflow-app' && !workflowSources.length && !loading"
        tone="warning"
        :message="text('暂无可用的本地 Workflow 应用实例：请先在应用页面为当前项目发布并手动启动一个本地 Workflow 应用实例。', 'No Workflow app instances. Create and manually start one on Workflow Apps first.')"
      >
        <template #actions>
          <Button size="sm" variant="secondary" @click="router.push('/workflows/apps')">
            {{ text('前往应用', 'Open apps') }}
          </Button>
        </template>
      </InlineMessage>
      <InlineMessage
        v-else-if="sourceKind === 'deployment' && !supportedTask"
        tone="warning"
        :message="text('当前任务类型暂不支持训练部署自动预标注：支持分类、检测、实例分割、旋转框与关键点任务。', 'Trained deployments support classification, detection, segmentation, OBB, and pose jobs.')"
      />
      <InlineMessage
        v-else-if="sourceKind === 'deployment' && !sources.length && !loading"
        tone="warning"
        :message="text('暂无匹配的训练部署：请先在部署页面为当前项目创建一个同任务类型的训练模型部署并启动异步推理通道。', 'No matching deployments. Start an active training deployment for this project and task type first.')"
      >
        <template #actions>
          <Button size="sm" variant="secondary" @click="router.push('/deployments')">
            {{ text('前往部署', 'Go to deployments') }}
          </Button>
        </template>
      </InlineMessage>

      <InlineMessage
        v-if="sourceKind === 'workflow-app' && workflowSource && !workflowSource.ready"
        tone="warning"
        :message="text('当前应用未处于运行中状态；系统不会自动启停应用，请先在应用页面手动启动后再试跑。', 'This app is stopped. Auto-annotation never auto-starts apps; start it manually in Workflow Apps first.')"
      >
        <template #actions>
          <Button size="sm" variant="secondary" @click="router.push('/workflows/apps')">
            {{ text('前往应用', 'Open apps') }}
          </Button>
        </template>
      </InlineMessage>
      <InlineMessage
        v-else-if="sourceKind === 'workflow-app' && workflowHasCpuSession"
        tone="warning"
        :message="text('检测到部分模型当前运行在 CPU 模式，单图推理耗时较 GPU 明显偏慢；如需加速可在应用参数启用 NF4 或释放显存后重启。', 'One or more sessions are running on CPU; per-image inference will be slower than GPU/NF4.')"
      />
      <InlineMessage
        v-if="sourceKind === 'deployment' && source && !source.ready"
        tone="warning"
        :message="text('该部署需要启动异步推理通道并提供明确的类别列表后才能试跑。', 'Start asynchronous inference and ensure labels are defined before running.')"
      />

      <!-- 左右双栏工作区：左栏执行策略与接口参数 · 右栏提示词与类别映射 -->
      <div v-if="showWorkbenchColumns" class="ann-auto-workbench">
        <aside class="ann-auto-policy">
          <div class="ann-auto-policy__title">{{ text('执行范围与策略', 'Scope & policy') }}</div>

          <label v-if="sourceKind === 'workflow-app'" class="field">
            <span>{{ text('最低分数阈值（可选）', 'Score threshold (optional)') }}</span>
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
          <label v-else class="field">
            <span>{{ text('最低置信度阈值', 'Score threshold') }}</span>
            <input
              v-model.number="threshold"
              type="number"
              min="0"
              max="1"
              step="0.05"
              :aria-label="text('最低分数', 'Minimum score')"
            />
          </label>

          <template v-if="sourceKind === 'workflow-app' && workflowSource">
            <label class="field">
              <span>{{ text('图像输入接口', 'Image input') }}</span>
              <Select
                :model-value="workflowImageInput"
                floating
                :options="workflowImageOptions"
                :aria-label="text('图像输入', 'Image input')"
                @update:model-value="workflowImageInput = String($event)"
              />
            </label>
            <label class="field">
              <span>{{ text('输出结果接口', 'Output binding') }}</span>
              <Select
                :model-value="workflowOutputBinding"
                floating
                :options="workflowOutputOptions"
                :aria-label="text('输出结果', 'Output binding')"
                @update:model-value="workflowOutputBinding = String($event)"
              />
            </label>
            <label class="field">
              <span>{{ text('类别归属字段', 'Category field') }}</span>
              <Select
                :model-value="workflowCategoryField"
                floating
                :options="categoryFieldOptions"
                :aria-label="text('类别归属字段', 'Category field')"
                @update:model-value="workflowCategoryField = String($event) as 'class_name' | 'class_id' | 'prompt_id'"
              />
            </label>
          </template>

          <label class="field">
            <span>{{ text('批量结果应用方式', 'Batch apply mode') }}</span>
            <Select
              :model-value="applyMode"
              floating
              :options="applyModeOptions"
              :aria-label="text('批量结果应用方式', 'Batch apply mode')"
              @update:model-value="applyMode = $event as 'review_candidates' | 'auto_write_draft'"
            />
          </label>

          <div class="ann-auto-checks">
            <label class="ann-check-inline">
              <input v-model="limitToSelection" type="checkbox" />
              <span>{{ text('仅选中样本', 'Selected only') }} ({{ selectedSamples.length }})</span>
            </label>
            <label class="ann-check-inline">
              <input v-model="unannotatedOnly" type="checkbox" />
              <span>{{ text('仅未标注样本', 'Unannotated only') }}</span>
            </label>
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
        </aside>

        <div class="ann-auto-main">
          <AutoAnnotationMappingSection
            :source-kind="sourceKind"
            :workflow-source="workflowSource"
            :source="source"
            :has-categories="categories.length > 0"
            :workflow-text-inputs="workflowTextInputs"
            :workflow-mappings="workflowMappings"
            :mapping="mapping"
            :target-category-options="targetCategoryOptions"
            @set-workflow-text-input="setWorkflowTextInput"
            @fill-from-categories="fillPromptsAndMappingsFromCategories"
            @seed-workflow-mappings="seedWorkflowMappings(true)"
            @add-workflow-mapping-row="addWorkflowMappingRow"
            @remove-workflow-mapping-row="removeWorkflowMappingRow"
            @update-deployment-mapping="updateDeploymentMapping"
            @reset-auto-mapping="resetAutoMapping"
            @changed="markConfigChanged"
          />
          <p
            v-if="sourceKind === 'workflow-app' ? !workflowSource : !source"
            class="annotation-muted"
            style="margin: 0"
          >
            {{
              sourceKind === 'workflow-app'
                ? text('请在上方选择本地 Workflow 应用以配置提示词与输出类别映射。', 'Select a Workflow app above to configure prompts and output mappings.')
                : text('请在上方选择训练模型部署以配置模型输出类别映射。', 'Select a trained deployment above to configure category mappings.')
            }}
          </p>
        </div>
      </div>

      <WizardFooter
        v-if="(sourceKind === 'workflow-app' && workflowSupportedTask) || (sourceKind === 'deployment' && supportedTask)"
        class="ann-auto-footer-bar"
      >
        <template #start>
          <StatusBadge with-dot :tone="trialStatus.tone" :label="trialStatus.label" />
        </template>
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
      </WizardFooter>
    </section>

    <AutoAnnotationHistoryTable
      :history="history"
      :history-offset="historyOffset"
      :compare-ids="compareIds"
      :can-run="canRun"
      @toggle-compare="toggleCompareRun"
      @open-compare="compareOpen = true"
      @prev-page="historyOffset = Math.max(0, historyOffset - 20)"
      @next-page="historyOffset += 20"
      @open-review="openRunReview"
      @open-detail="openRunDetail"
      @reuse-trial="reuseTrial"
    />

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
      <label class="field">
        <span>{{ text('模板名称', 'Template name') }}</span>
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
  gap: 16px;
}
.ann-auto-card,
.ann-auto-status-card {
  display: grid;
  gap: 16px;
}
.ann-auto-status-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.ann-auto-workbench {
  display: grid;
  grid-template-columns: minmax(280px, 340px) minmax(0, 1fr);
  align-items: start;
  gap: 20px;
}
.ann-auto-policy {
  display: grid;
  gap: 12px;
  padding: 14px 16px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface-soft);
}
.ann-auto-policy__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--am-text-strong);
}
.ann-auto-checks {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 4px;
}
.ann-check-inline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  cursor: pointer;
}
.ann-protection-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  width: fit-content;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid var(--am-border);
  background: var(--am-surface);
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-auto-main {
  min-width: 0;
}
.ann-auto-footer-bar {
  margin: 0 calc(var(--am-space-2xl, 20px) * -1) calc(var(--am-space-2xl, 20px) * -1);
  border-radius: 0 0 var(--am-radius-md) var(--am-radius-md);
}
.ann-run-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 20px;
  font-size: 13px;
  color: var(--am-text-muted);
}
.ann-run-metrics strong {
  color: var(--am-text-strong);
  margin-left: 4px;
  font-variant-numeric: tabular-nums;
}
@media (max-width: 1080px) {
  .ann-auto-workbench {
    grid-template-columns: 1fr;
  }
}
</style>
