<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  Check,
  Cpu,
  Download,
  ExternalLink,
  Eye,
  Info,
  Play,
  RefreshCw,
  Save,
  Sparkles,
  Square,
  Trash2,
  Workflow,
} from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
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
import * as baseApi from '../services/annotation.service'
import * as api from '../services/auto-annotation.service'
import {
  formatWorkflowSessionsSummary,
  isCpuWorkflowSession,
} from '../services/auto-annotation.service'
import AutoAnnotationHistoryTable from './AutoAnnotationHistoryTable.vue'
import AutoAnnotationMappingSection, {
  type WorkflowMappingRow,
} from './AutoAnnotationMappingSection.vue'
import AutoAnnotationPreviewModal from './AutoAnnotationPreviewModal.vue'

const props = defineProps<{
  job: baseApi.AnnotationJob
  selectedSamples: string[]
  canRun: boolean
  canWrite: boolean
}>()

const emit = defineEmits<{
  changed: []
}>()

const router = useRouter()
const session = useSessionStore()
const feedback = useFeedbackStore()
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

const presets = ref<baseApi.WorkflowPreset[]>([])
const importingPresetId = ref('')

const mapping = ref<Record<number, string>>({})
const threshold = ref(0.3)
const writeStrategy = ref<'unannotated_only' | 'overwrite'>('unannotated_only')
const templates = ref<api.AutoAnnotationTemplate[]>([])
const selectedTemplateId = ref('')
const templateDialogOpen = ref(false)
const templateName = ref('')
const limitToSelection = ref(props.selectedSamples.length > 0)
const history = ref<api.AutoAnnotationRun[]>([])
const historyOffset = ref(0)
const undoTarget = ref<api.AutoAnnotationRun | null>(null)

// 5 张非落库预览模态框状态
const previewOpen = ref(false)
const previewLoading = ref(false)
const previewError = ref('')
const previewResult = ref<api.AutoAnnotationPreviewResponse | null>(null)

const error = ref('')
const busy = ref(false)
const loading = ref(false)

let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let pendingSubmission: { signature: string; id: string } | undefined
let wasRunningActive = false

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

const filteredPresets = computed(() =>
  presets.value.filter(
    preset =>
      preset.task_types.includes(props.job.task_type) || preset.mode === 'auto',
  ),
)

function formatDeploymentChannel(item: api.AutoAnnotationSource) {
  if (!item.ready) return text('未启动', 'Stopped')
  const modes = item.available_modes ?? []
  const hasSync = modes.includes('sync') || Boolean(item.sync_ready)
  const hasAsync = modes.includes('async') || Boolean(item.async_ready)
  if (hasSync && hasAsync) return text('运行中 · 同步/异步', 'Running · Sync/Async')
  if (hasSync) return text('运行中 · 同步', 'Running · Sync')
  if (hasAsync) return text('运行中 · 异步', 'Running · Async')
  return text('就绪', 'Ready')
}

const sourceOptions = computed(() => [
  { value: '', label: text('请选择模型部署…', 'Select a model deployment…') },
  ...sources.value.map(item => ({
    value: item.deployment_instance_id ?? '',
    label: `${item.name}${item.device ? ` · ${item.device}` : ''} (${formatDeploymentChannel(item)})`,
    description: [item.model_version_id, item.backend].filter(Boolean).join(' · '),
  })),
])

const workflowSourceOptions = computed(() => [
  { value: '', label: text('请选择本地 Workflow 应用…', 'Select a Workflow app…') },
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
  { value: '', label: text('选择图像输入', 'Image input') },
  ...(workflowSource.value?.image_inputs ?? []).map(item => ({
    value: item.binding_id,
    label: item.label || item.binding_id,
    description: item.payload_type_id,
  })),
])

const workflowOutputOptions = computed(() => [
  { value: '', label: text('选择输出结果', 'Output') },
  ...(workflowSource.value?.outputs ?? []).map(item => ({
    value: item.binding_id,
    label: item.label || item.binding_id,
    description: item.payload_type_id,
  })),
])

const categoryFieldOptions = computed(() => [
  { value: 'class_name', label: text('类别名称 (class_name)', 'Class name') },
  { value: 'class_id', label: text('类别编号 (class_id)', 'Class ID') },
  { value: 'prompt_id', label: text('提示词标识 (prompt_id)', 'Prompt ID') },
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
  { value: '', label: text('配置模板…', 'Templates…') },
  ...templates.value.map(tpl => ({
    value: tpl.id,
    label: tpl.name,
    description: tpl.source_kind === 'workflow-app' ? text('本地 Workflow 应用', 'Workflow App') : text('已部署模型', 'Deployment'),
  })),
])

const writeStrategyOptions = computed(() => [
  { value: 'unannotated_only', label: text('仅填充未标注样本（跳过已有标注）', 'Fill unannotated only') },
  { value: 'overwrite', label: text('覆盖非跳过样本的现有标注', 'Overwrite non-skipped annotations') },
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

const showConfigBody = computed(() => {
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
}

function updateDeploymentMapping(modelClassId: number, target: string) {
  mapping.value[modelClassId] = target
}

function seedWorkflowMappings(reset = false) {
  if (!reset && workflowMappings.value.length) return
  workflowMappings.value = categories.value.map(category => ({
    id: nextMappingRowId++,
    outputKey: category.name,
    target: String(category.id),
  }))
}

function addWorkflowMappingRow() {
  workflowMappings.value = [
    ...workflowMappings.value,
    { id: nextMappingRowId++, outputKey: '', target: '' },
  ]
}

function removeWorkflowMappingRow(rowId: number) {
  if (workflowMappings.value.length <= 1) return
  workflowMappings.value = workflowMappings.value.filter(row => row.id !== rowId)
}

function setWorkflowTextInput(bindingId: string, nextValue: string) {
  workflowTextInputs.value = { ...workflowTextInputs.value, [bindingId]: nextValue }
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
}

function switchSourceKind(nextKind: 'deployment' | 'workflow-app') {
  sourceKind.value = nextKind
}

async function loadSources() {
  const canReadModels = !session.currentUser || session.hasScopes(['models:read'])
  if (!props.canRun || !supportedTask.value || !canReadModels) {
    sources.value = []
    return
  }
  const response = await api.listSources(props.job.id, sourceOffset.value)
  if (disposed) return
  sources.value = response.items
  if (!sourceId.value) {
    const firstReady = response.items.find(item => item.ready && item.deployment_instance_id)
    if (firstReady?.deployment_instance_id) {
      selectSource(firstReady.deployment_instance_id)
    }
  }
}

async function loadWorkflowSources() {
  const canReadWorkflows = !session.currentUser || session.hasScopes(['workflows:read'])
  if (!props.canRun || !workflowSupportedTask.value || !canReadWorkflows || !api.listWorkflowSources) {
    workflowSources.value = []
    return
  }
  const response = await api.listWorkflowSources(props.job.id, workflowSourceOffset.value)
  if (disposed) return
  workflowSources.value = response.items
  if (!workflowRuntimeId.value) {
    const firstReady = response.items.find(item => item.ready)
    if (firstReady?.workflow_runtime_id) {
      selectWorkflowSource(firstReady.workflow_runtime_id)
    }
  }
}

async function loadWorkflowPresets() {
  const canReadWorkflows = !session.currentUser || session.hasScopes(['workflows:read'])
  if (!props.canRun || !canReadWorkflows || !baseApi.listWorkflowPresets) {
    presets.value = []
    return
  }
  try {
    const response = await baseApi.listWorkflowPresets(props.job.project_id)
    if (!disposed) presets.value = response.items
  } catch {
    if (!disposed) presets.value = []
  }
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
  const runningNow = response.items.some(item => isWorking(item.state))
  if (wasRunningActive && !runningNow) {
    emit('changed')
  }
  wasRunningActive = runningNow
  if (runningNow) {
    timer = setTimeout(() => void loadHistory(), 1500)
  }
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    await Promise.all([
      loadSources(),
      loadWorkflowSources(),
      loadWorkflowPresets(),
      loadTemplates(),
      loadHistory(),
    ])
  } catch (cause) {
    if (!disposed) error.value = (cause as Error).message
  } finally {
    if (!disposed) loading.value = false
  }
}

async function importPreset(preset: baseApi.WorkflowPreset) {
  if (importingPresetId.value || busy.value) return
  importingPresetId.value = preset.preset_id
  error.value = ''
  try {
    const res = await baseApi.importWorkflowPreset(props.job.project_id, preset.preset_id)
    const versionNote = res.published
      ? text(`（已自动发布 ${res.display_version ?? 'v1'}，可直接启动）`, ` (${res.display_version ?? 'v1'} published)`)
      : ''
    feedback.success(
      text(`已导入内置标注预设「${preset.name}」${versionNote}`, `Imported workflow preset "${preset.name}"${versionNote}`),
    )
    await Promise.all([loadWorkflowPresets(), loadWorkflowSources()])
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    importingPresetId.value = ''
  }
}

function usePresetRuntime(preset: baseApi.WorkflowPreset) {
  if (!preset.workflow_runtime_id) return
  sourceKind.value = 'workflow-app'
  selectWorkflowSource(preset.workflow_runtime_id)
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
  writeStrategy.value = cfg.write_strategy === 'overwrite' ? 'overwrite' : 'unannotated_only'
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
          write_strategy: writeStrategy.value,
        }
      : {
          deployment_instance_id: sourceId.value,
          category_mapping: Object.fromEntries(
            Object.entries(mapping.value).map(([id, target]) => [id, target === 'ignore' ? null : Number(target)]),
          ),
          score_threshold: threshold.value,
          write_strategy: writeStrategy.value,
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

async function mutate(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await work()
  } catch (cause) {
    if (!disposed) error.value = (cause as Error).message
  } finally {
    if (!disposed) busy.value = false
  }
}

function buildWorkflowPayload(ids: string[]): Omit<api.StartWorkflowAutoAnnotation, 'request_id'> | null {
  if (!workflowSource.value) return null
  const app = workflowSource.value
  const cleanedTexts = Object.fromEntries(
    app.text_inputs.map(item => [item.binding_id, workflowTextInputs.value[item.binding_id] ?? '']),
  )
  return {
    source_kind: 'workflow-app',
    workflow_runtime_id: app.workflow_runtime_id,
    source_revision: app.revision,
    sample_ids: ids,
    write_strategy: writeStrategy.value,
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
    expected_rules_revision: props.job.rules_revision,
  }
}

function buildDeploymentPayload(ids: string[]): Omit<api.StartDeploymentAutoAnnotation, 'request_id'> | null {
  if (!source.value) return null
  const deployment = source.value
  return {
    source_kind: 'deployment',
    deployment_instance_id: deployment.deployment_instance_id ?? '',
    source_revision: deployment.revision,
    sample_ids: ids,
    write_strategy: writeStrategy.value,
    category_mapping: Object.fromEntries(
      Object.entries(mapping.value).map(([id, target]) => [
        id,
        target === 'ignore' ? null : Number(target),
      ]),
    ),
    score_threshold: threshold.value,
    expected_rules_revision: props.job.rules_revision,
  }
}

async function runFiveSamplePreview() {
  if (!valid.value || previewLoading.value || !api.previewAutoLabel) return
  previewOpen.value = true
  previewLoading.value = true
  previewError.value = ''
  const ids = limitToSelection.value ? props.selectedSamples.slice(0, 5) : []
  let req: api.AutoAnnotationPreviewRequest | null = null
  if (sourceKind.value === 'workflow-app') {
    const wf = buildWorkflowPayload(ids)
    if (wf) {
      req = {
        source_kind: 'workflow-app',
        workflow_runtime_id: wf.workflow_runtime_id,
        source_revision: wf.source_revision,
        expected_rules_revision: wf.expected_rules_revision,
        sample_ids: ids.length ? ids : undefined,
        image_input: wf.image_input,
        text_inputs: wf.text_inputs,
        output_binding: wf.output_binding,
        category_field: wf.category_field,
        category_mapping: wf.category_mapping,
        score_threshold: wf.score_threshold,
      }
    }
  } else {
    const dep = buildDeploymentPayload(ids)
    if (dep) {
      req = {
        source_kind: 'deployment',
        deployment_instance_id: dep.deployment_instance_id,
        source_revision: dep.source_revision,
        expected_rules_revision: dep.expected_rules_revision,
        sample_ids: ids.length ? ids : undefined,
        category_mapping: dep.category_mapping,
        score_threshold: dep.score_threshold,
      }
    }
  }
  if (!req) {
    previewLoading.value = false
    return
  }
  try {
    previewResult.value = await api.previewAutoLabel(props.job.id, req)
  } catch (cause) {
    if (!disposed) previewError.value = (cause as Error).message
  } finally {
    if (!disposed) previewLoading.value = false
  }
}

async function submitBatch() {
  if (!valid.value || busy.value) return
  const ids = limitToSelection.value ? props.selectedSamples : []
  const body = sourceKind.value === 'workflow-app' ? buildWorkflowPayload(ids) : buildDeploymentPayload(ids)
  if (!body) return

  const signature = JSON.stringify(body)
  const requestId =
    pendingSubmission?.signature === signature ? pendingSubmission.id : crypto.randomUUID()
  pendingSubmission = { signature, id: requestId }

  await mutate(async () => {
    await api.startRun(props.job.id, { ...body, request_id: requestId })
    pendingSubmission = undefined
    feedback.success(text('批量自动标注已启动，完成后将直接写入样本标注', 'Batch auto-labeling started'))
    emit('changed')
    await loadHistory()
  })
}

function cancelRun(runId: string) {
  void mutate(async () => {
    await api.cancelRun(props.job.id, runId)
    await loadHistory()
  })
}

function retryFailed(run: api.AutoAnnotationRun) {
  void mutate(async () => {
    await api.retryRun(props.job.id, run.id, 'failed')
    await loadHistory()
  })
}

async function confirmUndoRun() {
  const target = undoTarget.value
  undoTarget.value = null
  if (!target || busy.value) return
  await mutate(async () => {
    const result = await api.undoAutoLabelRun(props.job.id, target.id)
    feedback.success(
      text(
        `已撤回 ${result.reverted_samples} 张样本的自动标注（保留了 ${result.skipped_modified_samples} 张人工后续编辑的样本）`,
        `Reverted ${result.reverted_samples} samples (${result.skipped_modified_samples} manually edited skipped)`,
      ),
    )
    emit('changed')
    await loadHistory()
  })
}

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
          <strong>{{ latestRun.source.name }}</strong>
          <StatusBadge
            with-dot
            :tone="stateBadgeTone(latestRun.state)"
            :label="runStateLabel(latestRun.state)"
          />
          <StatusBadge v-if="latestRun.reverted" tone="neutral" :label="text('已撤回', 'Reverted')" />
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
            v-else-if="!latestRun.reverted && (latestRun.applied_samples ?? 0) > 0 && canRun"
            size="sm"
            variant="secondary"
            :disabled="busy"
            @click="undoTarget = latestRun"
          >
            {{ text('撤回本批标注', 'Undo this run') }}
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
        <span>{{ text('写入样本', 'Applied samples') }} <strong>{{ latestRun.applied_samples ?? 0 }}</strong></span>
        <span>{{ text('写入对象', 'Applied objects') }} <strong>{{ latestRun.applied_objects ?? 0 }}</strong></span>
        <span v-if="latestRun.zero_candidates">{{ text('零候选', 'Zero predictions') }} <strong>{{ latestRun.zero_candidates }}</strong></span>
        <span v-if="latestRun.counts.failed">{{ text('失败', 'Failed') }} <strong>{{ latestRun.counts.failed }}</strong></span>
      </div>

      <InlineError v-if="latestRun.error" :message="latestRun.error" />
    </section>

    <!-- 自动标注配置工作台 -->
    <section
      v-if="canRun && canWrite && job.state === 'available'"
      class="annotation-panel ann-auto-card"
      :aria-label="text('自动标注配置', 'Auto annotation configuration')"
    >
      <!-- 紧凑顶栏：左侧模型/应用选择 + 模板，右侧工具图标 + 引擎模式图标切换 -->
      <header class="ann-auto-toolbar">
        <div class="ann-auto-toolbar__main">
          <div class="ann-auto-source-select">
            <Select
              v-if="sourceKind === 'workflow-app'"
              :model-value="workflowRuntimeId"
              floating
              :disabled="loading || busy"
              :options="workflowSourceOptions"
              :aria-label="text('本地 Workflow 应用', 'Workflow app')"
              @update:model-value="selectWorkflowSource(String($event))"
            />
            <Select
              v-else
              :model-value="sourceId"
              floating
              :disabled="loading || busy"
              :options="sourceOptions"
              :aria-label="text('训练部署', 'Deployment')"
              @update:model-value="selectSource(String($event))"
            />
          </div>

          <div v-if="templates.length" class="ann-auto-template-select">
            <Select
              :model-value="selectedTemplateId"
              floating
              :disabled="busy"
              :options="templateOptions"
              :aria-label="text('加载配置模板', 'Load config template')"
              @update:model-value="applyTemplate(String($event))"
            />
            <Button
              v-if="selectedTemplateId"
              icon-only
              size="sm"
              variant="ghost"
              :disabled="busy"
              :title="text('删除当前已选模板', 'Delete selected template')"
              :aria-label="text('删除模板', 'Delete template')"
              @click="removeSelectedTemplate"
            >
              <Trash2 :size="14" />
            </Button>
          </div>
        </div>

        <div class="ann-auto-toolbar__right">
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :disabled="!valid || busy"
            :title="text('将当前自动标注配置保存为项目模板', 'Save current settings as template')"
            :aria-label="text('保存为模板', 'Save template')"
            @click="openSaveTemplate"
          >
            <Save :size="15" />
          </Button>
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :disabled="loading"
            :title="text('刷新可用模型/应用与执行历史', 'Refresh sources and run history')"
            :aria-label="text('刷新', 'Refresh')"
            @click="void refresh()"
          >
            <RefreshCw :size="15" />
          </Button>
          <Button
            icon-only
            size="sm"
            variant="ghost"
            :title="
              sourceKind === 'workflow-app'
                ? text('前往 Workflow 应用页面管理与启动应用', 'Open Workflow Apps page')
                : text('前往模型部署页面管理与启动部署', 'Open Deployments page')
            "
            :aria-label="
              sourceKind === 'workflow-app'
                ? text('Workflow 应用页', 'Workflow Apps')
                : text('模型部署页', 'Deployments')
            "
            @click="router.push(sourceKind === 'workflow-app' ? '/workflows/apps' : '/deployments')"
          >
            <ExternalLink :size="15" />
          </Button>

          <span class="ann-toolbar-divider" aria-hidden="true" />

          <!-- 最右侧引擎切换图标组（与图片样本网格/列表切换保持一致） -->
          <div class="ann-view-controls" role="group" :aria-label="text('自动标注引擎切换', 'Auto-annotation engine switch')">
            <Button
              icon-only
              size="sm"
              variant="secondary"
              :class="{ 'is-active': sourceKind === 'deployment' }"
              :aria-pressed="sourceKind === 'deployment'"
              :aria-label="text('本项目已部署模型', 'Project Deployment')"
              :title="
                text(
                  '本项目已部署模型：使用当前项目已启动的同步或异步模型部署批量标注',
                  'Project Deployment: batch label with a running sync or async project model deployment',
                )
              "
              @click="switchSourceKind('deployment')"
            >
              <Cpu :size="16" />
            </Button>
            <Button
              icon-only
              size="sm"
              variant="secondary"
              :class="{ 'is-active': sourceKind === 'workflow-app' }"
              :aria-pressed="sourceKind === 'workflow-app'"
              :aria-label="text('本地 Workflow 应用（SAM3 / LocateAnything）', 'Workflow App (SAM3 / LocateAnything)')"
              :title="
                text(
                  '本地 Workflow 应用（SAM3 / LocateAnything）：通过编排节点应用执行零样本或定制化自动标注',
                  'Workflow App (SAM3 / LocateAnything): batch label with customizable workflow node apps',
                )
              "
              @click="switchSourceKind('workflow-app')"
            >
              <Workflow :size="16" />
            </Button>
          </div>
        </div>
      </header>

      <!-- 紧凑内置 SAM3 / LocateAnything 预设胶囊栏 -->
      <div v-if="sourceKind === 'workflow-app' && filteredPresets.length" class="ann-preset-chips-bar">
        <div class="ann-preset-chips-bar__label">
          <Sparkles :size="13" />
          <span>{{ text('内置预设', 'Presets') }}</span>
          <span
            class="ann-help-icon"
            :title="
              text(
                '一键导入内置 SAM3 / LocateAnything 标注 Workflow 预设（自动发布默认 v1 版本），随后点击启动图标即可在应用页直接启动。',
                '1-click import built-in SAM3 / LocateAnything presets (auto-publishes v1) and start directly in Workflow Apps.',
              )
            "
          >
            <Info :size="13" />
          </span>
        </div>
        <div class="ann-preset-chips">
          <div
            v-for="preset in filteredPresets"
            :key="preset.preset_id"
            class="ann-preset-chip"
            :class="{ 'is-selected': preset.runtime_ready && workflowRuntimeId === preset.workflow_runtime_id }"
          >
            <span class="ann-preset-chip__name" :title="`${preset.name}：${preset.description}`">
              {{ preset.name }}
            </span>
            <Button
              v-if="!preset.imported || !preset.published"
              icon-only
              size="sm"
              variant="ghost"
              :disabled="importingPresetId === preset.preset_id"
              :title="
                preset.imported
                  ? text(`补发默认版本 v1 后即可直接启动：${preset.description}`, `Publish default v1: ${preset.description}`)
                  : text(`一键导入预设并自动发布默认版本 v1：${preset.description}`, `Import preset & auto-publish v1: ${preset.description}`)
              "
              :aria-label="`${text('一键导入预设', 'Import Preset')} ${preset.name}`"
              @click="void importPreset(preset)"
            >
              <Download :size="13" />
            </Button>
            <Button
              v-else-if="preset.runtime_ready && preset.workflow_runtime_id"
              icon-only
              size="sm"
              :variant="workflowRuntimeId === preset.workflow_runtime_id ? 'primary' : 'ghost'"
              :title="
                workflowRuntimeId === preset.workflow_runtime_id
                  ? text('当前已选用此运行中应用', 'Currently selected')
                  : text(`选用运行中应用：${preset.name}`, `Select running app: ${preset.name}`)
              "
              :aria-label="`${text('选用', 'Select')} ${preset.name}`"
              @click="usePresetRuntime(preset)"
            >
              <Check :size="13" />
            </Button>
            <Button
              v-else
              icon-only
              size="sm"
              variant="ghost"
              :title="text('已发布默认版本 v1，点击前往应用页直接启动', 'v1 published — click to start in Workflow Apps')"
              :aria-label="`${text('去应用页启动', 'Start in Apps')} ${preset.name}`"
              @click="router.push(`/workflows/apps/${encodeURIComponent(preset.application_id)}`)"
            >
              <Play :size="13" />
            </Button>
          </div>
        </div>
      </div>

      <!-- 来源不支持 / 空状态 / 未启动提醒 -->
      <InlineMessage
        v-if="sourceKind === 'workflow-app' && !workflowSupportedTask"
        tone="warning"
        :message="text('当前任务类型暂不支持本地 Workflow 应用自动标注：支持图像分类、目标检测与实例分割任务。', 'Workflow apps support classification, detection, and segmentation jobs.')"
      />
      <InlineMessage
        v-else-if="sourceKind === 'workflow-app' && !workflowSources.length && !loading"
        tone="warning"
        :message="text('暂无已启动的本地 Workflow 应用：可点击上方内置预设一键导入（自动发布 v1）后前往应用页启动。', 'No running Workflow apps. Import a preset above (auto-publishes v1) and start it in Workflow Apps.')"
      />
      <InlineMessage
        v-else-if="sourceKind === 'deployment' && !supportedTask"
        tone="warning"
        :message="text('当前任务类型暂不支持模型部署自动标注：支持分类、检测、实例分割、旋转框与关键点任务。', 'Model deployments support classification, detection, segmentation, OBB, and pose jobs.')"
      />
      <InlineMessage
        v-else-if="sourceKind === 'deployment' && !sources.length && !loading"
        tone="warning"
        :message="text('暂无匹配的模型部署：请在部署页面为当前项目创建同任务类型的模型部署并启动同步或异步通道。', 'No matching deployments. Create and start a sync or async deployment for this project and task type.')"
      />

      <InlineMessage
        v-if="sourceKind === 'workflow-app' && workflowSource && !workflowSource.ready"
        tone="warning"
        :message="text('当前应用未处于运行中状态；系统不会自动启停应用，请先在应用页面手动启动。', 'This app is stopped. Start it manually in Workflow Apps first.')"
      />
      <InlineMessage
        v-else-if="sourceKind === 'workflow-app' && workflowHasCpuSession"
        tone="warning"
        :message="text('检测到部分模型当前运行在 CPU 模式，单图推理耗时较 GPU 明显偏慢。', 'One or more sessions are running on CPU; inference will be slower than GPU.')"
      />
      <InlineMessage
        v-if="sourceKind === 'deployment' && source && !source.ready"
        tone="warning"
        :message="text('该部署尚未启动或缺少类别列表，请在部署页启动同步或异步推理通道后刷新。', 'Start sync or async inference and ensure labels are defined before running.')"
      />

      <!-- 精简内联参数条 + 全宽类别映射与提示词区 -->
      <template v-if="showConfigBody">
        <div class="ann-auto-params-bar">
          <label v-if="sourceKind === 'workflow-app'" class="ann-param-item ann-param-item--score">
            <span>{{ text('最低分数（可选）', 'Min score') }}</span>
            <input
              v-model="workflowThresholdInput"
              type="number"
              min="0"
              max="1"
              step="0.05"
              :placeholder="text('留空不限', 'Any')"
              :aria-label="text('Workflow 最低分数', 'Workflow minimum score')"
            />
          </label>
          <label v-else class="ann-param-item ann-param-item--score">
            <span>{{ text('置信度阈值', 'Score threshold') }}</span>
            <input
              v-model.number="threshold"
              type="number"
              min="0"
              max="1"
              step="0.05"
              :aria-label="text('最低分数', 'Minimum score')"
            />
          </label>

          <label class="ann-param-item ann-param-item--strategy">
            <span>{{ text('写入策略', 'Write strategy') }}</span>
            <Select
              :model-value="writeStrategy"
              floating
              :options="writeStrategyOptions"
              :aria-label="text('写入策略', 'Write strategy')"
              @update:model-value="writeStrategy = $event as 'unannotated_only' | 'overwrite'"
            />
          </label>

          <template v-if="sourceKind === 'workflow-app' && workflowSource">
            <label class="ann-param-item ann-param-item--io">
              <span>{{ text('图像输入', 'Image input') }}</span>
              <Select
                :model-value="workflowImageInput"
                floating
                :options="workflowImageOptions"
                :aria-label="text('图像输入', 'Image input')"
                @update:model-value="workflowImageInput = String($event)"
              />
            </label>
            <label class="ann-param-item ann-param-item--io">
              <span>{{ text('输出结果', 'Output binding') }}</span>
              <Select
                :model-value="workflowOutputBinding"
                floating
                :options="workflowOutputOptions"
                :aria-label="text('输出结果', 'Output binding')"
                @update:model-value="workflowOutputBinding = String($event)"
              />
            </label>
            <label class="ann-param-item ann-param-item--io">
              <span>{{ text('类别字段', 'Category field') }}</span>
              <Select
                :model-value="workflowCategoryField"
                floating
                :options="categoryFieldOptions"
                :aria-label="text('类别归属字段', 'Category field')"
                @update:model-value="workflowCategoryField = String($event) as 'class_name' | 'class_id' | 'prompt_id'"
              />
            </label>
          </template>

          <label class="ann-check-inline ann-param-item--check">
            <input v-model="limitToSelection" type="checkbox" />
            <span>{{ text('仅对已选样本运行', 'Selected only') }} ({{ selectedSamples.length }})</span>
          </label>
        </div>

        <AutoAnnotationMappingSection
          v-if="sourceKind === 'workflow-app' ? Boolean(workflowSource) : Boolean(source)"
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
        />
        <p v-else class="annotation-muted ann-auto-select-hint">
          {{
            sourceKind === 'workflow-app'
              ? text('请在上方选择本地 Workflow 应用以配置提示词与输出类别映射。', 'Select a Workflow app above to configure prompts and output mappings.')
              : text('请在上方选择模型部署以配置模型输出类别映射。', 'Select a model deployment above to configure category mappings.')
          }}
        </p>
      </template>

      <WizardFooter
        v-if="(sourceKind === 'workflow-app' && workflowSupportedTask) || (sourceKind === 'deployment' && supportedTask)"
        class="ann-auto-footer-bar"
      >
        <template #start>
          <span class="annotation-muted">
            {{
              limitToSelection
                ? text(`目标范围：已选 ${selectedSamples.length} 张样本`, `Target: ${selectedSamples.length} selected`)
                : text('目标范围：全作业样本（按写入策略）', 'Target: full job per write strategy')
            }}
          </span>
        </template>
        <Button size="sm" variant="secondary" :disabled="!valid || previewLoading || busy" @click="void runFiveSamplePreview()">
          <Eye :size="14" />
          {{ previewLoading ? text('预览推理中…', 'Previewing…') : text('先抽 5 张预览效果（不落库）', 'Preview 5 samples (no save)') }}
        </Button>
        <Button
          size="sm"
          variant="primary"
          :disabled="!valid || busy"
          @click="void submitBatch()"
        >
          <Play :size="14" />
          {{ text('开始批量自动标注', 'Start Batch Auto-Label') }}
        </Button>
      </WizardFooter>
    </section>

    <AutoAnnotationHistoryTable
      :history="history"
      :history-offset="historyOffset"
      :can-run="canRun"
      :busy="busy"
      @prev-page="historyOffset = Math.max(0, historyOffset - 20)"
      @next-page="historyOffset += 20"
      @retry="retryFailed"
      @undo="undoTarget = $event"
    />

    <AutoAnnotationPreviewModal
      :open="previewOpen"
      :job-id="job.id"
      :categories="job.rules.categories"
      :loading="previewLoading"
      :error="previewError"
      :preview="previewResult"
      @close="previewOpen = false"
      @retry="void runFiveSamplePreview()"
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

    <ConfirmDialog
      v-if="undoTarget"
      :title="text('撤回整批自动标注', 'Undo Auto-Label Batch')"
      :message="
        text(
          `确认撤回本批（${undoTarget.source.name}）写入的 ${undoTarget.applied_samples ?? 0} 张样本标注？仅还原自本批写入后未再被人工编辑的样本。`,
          `Undo auto-annotations applied by '${undoTarget.source.name}' (${undoTarget.applied_samples ?? 0} samples)? Manually edited samples are preserved.`,
        )
      "
      :confirm-label="text('确认撤回', 'Undo Batch')"
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="danger"
      @confirm="void confirmUndoRun()"
      @cancel="undoTarget = null"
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
  gap: 14px;
}
.ann-auto-status-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.ann-auto-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 12px;
}
.ann-auto-toolbar__main {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  flex: 1 1 320px;
  min-width: 0;
}
.ann-auto-source-select {
  flex: 1 1 280px;
  max-width: 440px;
  min-width: 200px;
}
.ann-auto-template-select {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: 0 1 220px;
  min-width: 150px;
}
.ann-auto-source-select :deep(.ui-select),
.ann-auto-template-select :deep(.ui-select) {
  width: 100%;
  min-width: 0;
}
.ann-auto-toolbar__right {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
  margin-left: auto;
}
.ann-toolbar-divider {
  width: 1px;
  height: 18px;
  background: var(--am-border);
  margin: 0 4px;
}
.ann-help-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--am-text-muted);
  cursor: help;
}
.ann-help-icon:hover {
  color: var(--am-brand-primary);
}
.ann-preset-chips-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  padding: 8px 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-preset-chips-bar__label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 600;
  color: var(--am-text-strong);
  flex-shrink: 0;
}
.ann-preset-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  flex: 1 1 auto;
  min-width: 0;
}
.ann-preset-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 3px 2px 10px;
  border: 1px solid var(--am-border);
  border-radius: 999px;
  background: var(--am-surface);
  font-size: 12px;
  color: var(--am-text);
  max-width: 100%;
}
.ann-preset-chip.is-selected {
  border-color: var(--am-brand-primary);
  background: color-mix(in srgb, var(--am-brand-primary) 10%, var(--am-surface));
}
.ann-preset-chip__name {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ann-auto-params-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px 14px;
  padding: 10px 14px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-param-item {
  display: grid;
  gap: 4px;
  min-width: 0;
}
.ann-param-item > span {
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-param-item--score {
  width: 112px;
  flex-shrink: 0;
}
.ann-param-item--score input {
  width: 100%;
  box-sizing: border-box;
}
.ann-param-item--strategy {
  flex: 1 1 230px;
  max-width: 300px;
}
.ann-param-item--io {
  flex: 1 1 150px;
  max-width: 210px;
}
.ann-param-item--strategy :deep(.ui-select),
.ann-param-item--io :deep(.ui-select) {
  width: 100%;
  min-width: 0;
}
.ann-check-inline {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  cursor: pointer;
  white-space: nowrap;
}
.ann-param-item--check {
  margin-left: auto;
  padding-bottom: 6px;
}
.ann-auto-select-hint {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  font-size: 13px;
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
</style>
