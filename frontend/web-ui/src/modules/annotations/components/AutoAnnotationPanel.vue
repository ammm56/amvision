<script setup lang="ts">
import { formatAnomalyThreshold } from '@/shared/formatters/anomaly'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  Check,
  Cpu,
  Download,
  ExternalLink,
  Eye,
  Play,
  RefreshCw,
  Square,
  Workflow,
} from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import Select from '@/shared/ui/components/Select.vue'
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
import AnnotationHelp from './AnnotationHelp.vue'
import AutoAnnotationHistoryTable from './AutoAnnotationHistoryTable.vue'
import AutoAnnotationMappingSection, {
  type WorkflowMappingRow,
} from './AutoAnnotationMappingSection.vue'

const props = defineProps<{
  job: baseApi.AnnotationJob
  selectedOnly?: boolean
  selectedSamples: string[]
  canRun: boolean
  canWrite: boolean
}>()

const emit = defineEmits<{
  changed: []
  writes: []
  preview: [result: api.AutoAnnotationPreviewResponse | null]
}>()

const router = useRouter()
const projects = useProjectStore()
const session = useSessionStore()
const feedback = useFeedbackStore()
const { text, status } = useAnnotationText()

function openSourcePage(applicationId?: string) {
  if (projects.selectedProjectId !== props.job.project_id) projects.selectProject(props.job.project_id)
  if (applicationId) return router.push(`/workflows/apps/${encodeURIComponent(applicationId)}`)
  return router.push(sourceKind.value === 'workflow-app' ? '/workflows/apps' : '/deployments')
}

const sourceKind = ref<'deployment' | 'workflow-app'>(
  props.job.task_type === 'segmentation' ? 'workflow-app' : 'deployment',
)
const panelBody = ref<HTMLElement | null>(null)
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
const limitToSelection = ref(props.selectedOnly || props.selectedSamples.length > 0)
const history = ref<api.AutoAnnotationRun[]>([])
const historyOffset = ref(0)
const undoTarget = ref<api.AutoAnnotationRun | null>(null)

// 5 张非落库预览模态框状态
let previewGeneration = 0
const previewLoading = ref(false)
const previewError = ref('')


const error = ref('')
const busy = ref(false)
const loading = ref(false)

let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let pendingSubmission: { signature: string; id: string } | undefined
let historyGeneration = 0
let latestRuns: api.AutoAnnotationRun[] = []

const supportedTask = computed(() =>
  ['classification', 'detection', 'segmentation', 'obb', 'pose', 'anomaly'].includes(props.job.task_type),
)
const isAnomalyJob = computed(() => props.job.task_type === 'anomaly')
const workflowSupportedTask = computed(() =>
  ['classification', 'detection', 'segmentation'].includes(props.job.task_type),
)
const canConfigure = computed(() => props.canRun && props.canWrite && props.job.state === 'available')
const canUseSourceKind = computed(() => sourceKind.value === 'workflow-app' ? workflowSupportedTask.value : supportedTask.value)
const scopeOptions = computed(() => [
  { value: 'all', label: text('全部样本', 'All samples'), disabled: props.selectedOnly },
  ...(props.selectedOnly || props.selectedSamples.length
    ? [{ value: 'selected', label: text(`已选样本 · ${props.selectedSamples.length} 张`, `Selected samples · ${props.selectedSamples.length}`) }]
    : []),
])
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
      preset.mode === 'auto' && preset.task_types.includes(props.job.task_type),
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

const sortedSources = computed(() =>
  [...sources.value].sort((a, b) => {
    if (a.ready !== b.ready) return a.ready ? -1 : 1
    return a.name.localeCompare(b.name)
  }),
)

const duplicateSourceNames = computed(() => {
  const counts = new Map<string, number>()
  for (const item of sources.value) counts.set(item.name, (counts.get(item.name) ?? 0) + 1)
  return new Set([...counts.entries()].filter(([, count]) => count > 1).map(([name]) => name))
})

function formatDeploymentDisplayName(item: api.AutoAnnotationSource): string {
  const idTag = item.deployment_instance_id && duplicateSourceNames.value.has(item.name)
    ? ` #${item.deployment_instance_id.slice(-6)}`
    : ''
  return `${item.name}${idTag}`
}

const sourceOptions = computed(() => [
  { value: '', label: text('请选择模型部署…', 'Select a model deployment…') },
  ...sortedSources.value.map(item => ({
    value: item.deployment_instance_id ?? '',
    label: `${formatDeploymentDisplayName(item)}${item.device ? ` · ${item.device}` : ''} (${formatDeploymentChannel(item)})`,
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
const workflowModelSummary = computed(() => workflowSource.value?.ready
  ? formatWorkflowSessionsSummary(workflowSource.value.model_sessions)
  : '')
const workflowDeviceNotes = computed(() => (workflowSource.value?.ready ? workflowSource.value.model_sessions ?? [] : [])
  .flatMap(session => {
    const selection = session.auto_device_selection
    if (!selection) return []
    const model = session.model_family === 'sam3' ? 'SAM3' : session.model_family
    const available = selection.available_vram_gib
    const minimum = selection.minimum_vram_gib
    if (available === null) {
      return [text(`${model} 自动分配至 CPU，未取得 CUDA 空闲显存。`, `${model} selected CPU because free CUDA memory was unavailable.`)]
    }
    return [text(
      `${model} 启动时空闲显存 ${available} GiB，GPU 路径要求至少 ${minimum} GiB。`,
      `${model} had ${available} GiB free at startup. GPU requires at least ${minimum} GiB.`,
    )]
  }))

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


const writeStrategyOptions = computed(() => [
  { value: 'unannotated_only', label: text('仅填充未标注样本', 'Fill unannotated only') },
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

const deploymentValid = computed(() => {
  if (!supportedTask.value || !source.value?.ready || !source.value?.labels?.length) return false
  if (limitToSelection.value && props.selectedSamples.length === 0) return false
  if (isAnomalyJob.value) {
    return Boolean(
      source.value.labels.every((_, id) => mapping.value[id]) &&
      source.value.labels.some((_, id) => mapping.value[id] !== 'ignore'),
    )
  }
  return Boolean(
    source.value.labels.every((_, id) => mapping.value[id]) &&
    source.value.labels.some((_, id) => mapping.value[id] !== 'ignore') &&
    Number.isFinite(threshold.value) &&
    threshold.value >= 0 &&
    threshold.value <= 1,
  )
})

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
  (sourceKind.value === 'workflow-app' ? workflowValid.value : deploymentValid.value) && (!props.selectedOnly || (limitToSelection.value && props.selectedSamples.length > 0)),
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
  const labels = source.value?.labels ?? []
  if (isAnomalyJob.value) {
    const firstCategory = categories.value[0]
    for (const [id, name] of labels.entries()) {
      const normalized = name.trim().toLowerCase()
      if (id === 0 || normalized === 'normal' || normalized === 'good') {
        mapping.value[id] = 'ignore'
      } else {
        const exact = categories.value.find(
          category => category.name.trim().toLowerCase() === normalized,
        )
        mapping.value[id] = exact ? String(exact.id) : firstCategory ? String(firstCategory.id) : ''
      }
    }
    return
  }
  for (const [id, name] of labels.entries()) {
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
  const detectionOutput = props.job.task_type === 'detection'
    ? selected?.outputs.find(item => item.payload_type_id === 'detections.v1' || item.binding_id === 'located_regions')
    : undefined
  workflowOutputBinding.value =
    detectionOutput?.binding_id ??
    selected?.outputs.find(item => item.binding_id === 'regions' && item.payload_type_id === 'regions.v1')?.binding_id ??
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
  if (!response.items.some(item => item.workflow_runtime_id === workflowRuntimeId.value)) {
    const firstReady = response.items.find(item => item.ready)
    selectWorkflowSource(firstReady?.workflow_runtime_id ?? '')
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


async function loadHistory() {
  clearTimeout(timer)
  const generation = ++historyGeneration
  const offset = historyOffset.value
  try {
    const [latest, older] = await Promise.all([
      api.listRuns(props.job.id),
      offset ? api.listRuns(props.job.id, offset) : undefined,
    ])
    if (disposed || generation !== historyGeneration) return
    history.value = (older ?? latest).items
    const previous = new Map(latestRuns.map(run => [run.id, run]))
    const finished = latest.items.some(run => {
      const prior = previous.get(run.id)
      return prior && isWorking(prior.state) && !isWorking(run.state)
    })
    const updated = latest.items.some(run => {
      const prior = previous.get(run.id)
      return (run.applied_samples ?? 0) !== (prior?.applied_samples ?? 0)
        || Boolean(run.reverted) !== Boolean(prior?.reverted)
    })
    latestRuns = latest.items
    if (finished) emit('changed')
    else if (updated) emit('writes')
  } finally {
    if (!disposed && generation === historyGeneration && latestRuns.some(run => isWorking(run.state))) {
      timer = setTimeout(() => {
        void loadHistory().catch(cause => { if (!disposed) error.value = (cause as Error).message })
      }, 1000)
    }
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
    score_threshold: isAnomalyJob.value
      ? (typeof deployment.decision_threshold === 'number' ? deployment.decision_threshold : 0.5)
      : threshold.value,
    expected_rules_revision: props.job.rules_revision,
  }
}

async function runFiveSamplePreview() {
  if (!valid.value || previewLoading.value || !api.previewAutoLabel) return
  const generation = ++previewGeneration
  emit('preview', null)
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
    const result = await api.previewAutoLabel(props.job.id, req)
    if (!disposed && previewGeneration === generation) emit('preview', result)
  } catch (cause) {
    if (!disposed && previewGeneration === generation) previewError.value = (cause as Error).message
  } finally {
    if (!disposed && previewGeneration === generation) previewLoading.value = false
  }
}

watch(() => JSON.stringify({
  kind: sourceKind.value,
  source: sourceKind.value === 'deployment'
    ? [sourceId.value, source.value?.revision, mapping.value, threshold.value]
    : [workflowRuntimeId.value, workflowSource.value?.revision, workflowImageInput.value, workflowOutputBinding.value,
        workflowTextInputs.value, workflowCategoryField.value, workflowThresholdInput.value, workflowMappings.value],
  rules: props.job.rules_revision,
  strategy: writeStrategy.value,
  selected: limitToSelection.value ? props.selectedSamples : null,
}), () => {
  ++previewGeneration
  previewError.value = ''
  previewLoading.value = false
  emit('preview', null)
}, { flush: 'sync' })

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
watch(sourceKind, () => {
  if (panelBody.value) panelBody.value.scrollTop = 0
}, { flush: 'post' })
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(timer)
})
void refresh()
</script>

<template>
  <section class="ann-auto-panel" :aria-label="text('自动标注配置', 'Auto annotation configuration')">
    <header v-if="canConfigure" class="ann-auto-toolbar">
      <strong>{{ sourceKind === 'workflow-app' ? text('本地工作流应用', 'Local Workflow App') : text('已部署模型', 'Model Deployment') }}</strong>
      <div v-if="workflowSupportedTask" class="ann-auto-source-switch" role="group" :aria-label="text('自动标注引擎切换', 'Auto-annotation engine switch')">
        <Button
          icon-only
          size="sm"
          :variant="sourceKind === 'deployment' ? 'primary' : 'secondary'"
          :aria-pressed="sourceKind === 'deployment'"
          :aria-label="text('本项目已部署模型', 'Project Deployment')"
          :title="text('本项目已部署模型', 'Project Deployment')"
          @click="switchSourceKind('deployment')"
        >
          <Cpu :size="16" />
        </Button>
        <Button
          icon-only
          size="sm"
          :variant="sourceKind === 'workflow-app' ? 'primary' : 'secondary'"
          :aria-pressed="sourceKind === 'workflow-app'"
          :aria-label="text('本地 Workflow 应用（SAM3 / LocateAnything）', 'Workflow App (SAM3 / LocateAnything)')"
          :title="text('本地工作流应用', 'Local Workflow App')"
          @click="switchSourceKind('workflow-app')"
        >
          <Workflow :size="16" />
        </Button>
      </div>
    </header>

    <div ref="panelBody" class="ann-auto-panel__body" tabindex="0" role="group" :aria-label="text('来源设置与运行记录', 'Source settings and runs')">
      <InlineError v-if="error" :message="error" />
      <InlineError v-if="previewError" :message="previewError" />
      <div v-if="canConfigure" class="ann-auto-card">
        <div class="ann-auto-source">
          <div class="ann-auto-source__head">
            <strong>{{ sourceKind === 'workflow-app' ? text('运行实例', 'Runtime instance') : text('部署实例', 'Deployment instance') }}</strong>
            <AnnotationHelp
              in-panel
              :label="text('标注来源说明', 'Annotation source help')"
              :content="sourceKind === 'workflow-app'
                ? text('可从内置预设导入应用。启动实例后刷新，再选择运行实例以配置提示词和类别映射。', 'Import an app from a built-in preset. Start its instance and refresh, then select the instance to configure prompts and class mapping.')
                : text('在部署页启动同步或异步推理通道后刷新。选择与作业类型匹配的部署，设置输出类别映射。', 'Start a sync or async inference channel in Deployments and refresh. Select a deployment that matches the job type, then map its output classes.')"
            />
            <div class="ann-auto-source__actions">
              <Button icon-only size="sm" variant="ghost" :disabled="loading" :title="text('刷新来源和运行记录', 'Refresh sources and run history')" :aria-label="text('刷新', 'Refresh')" @click="void refresh()">
                <RefreshCw :size="15" />
              </Button>
              <Button
                icon-only
                size="sm"
                variant="ghost"
                :title="sourceKind === 'workflow-app' ? text('前往 Workflow 应用页', 'Open Workflow Apps') : text('前往模型部署页', 'Open Deployments')"
                :aria-label="sourceKind === 'workflow-app' ? text('Workflow 应用页', 'Workflow Apps') : text('模型部署页', 'Deployments')"
                @click="openSourcePage()"
              >
                <ExternalLink :size="15" />
              </Button>
            </div>
          </div>
          <Select
            v-if="sourceKind === 'workflow-app'"
            :model-value="workflowRuntimeId"
            floating
            :disabled="loading || busy"
            :options="workflowSourceOptions"
            :aria-label="text('本地 Workflow 应用', 'Workflow app')"
            @update:model-value="selectWorkflowSource(String($event))"
          >
            <template #value="{ option }">{{ workflowSource?.name || option?.label }}</template>
          </Select>
          <Select
            v-else
            :model-value="sourceId"
            floating
            :disabled="loading || busy"
            :options="sourceOptions"
            :aria-label="text('训练部署', 'Deployment')"
            @update:model-value="selectSource(String($event))"
          >
            <template #value="{ option }">{{ source ? formatDeploymentDisplayName(source) : option?.label }}</template>
          </Select>
          <div v-if="sourceKind === 'deployment' && source" class="ann-auto-source__status">
            <StatusBadge :tone="source.ready ? 'success' : 'neutral'" :label="formatDeploymentChannel(source)" with-dot />
            <span v-if="source.backend || source.device" class="annotation-muted">{{ [source.backend, source.device].filter(Boolean).join(' · ') }}</span>
          </div>
          <div v-else-if="sourceKind === 'workflow-app' && workflowSource" class="ann-auto-source__status">
            <StatusBadge :tone="workflowSource.ready ? 'success' : 'neutral'" :label="workflowSource.ready ? text('运行中', 'Running') : text('未启动', 'Stopped')" with-dot />
            <span v-if="workflowSource.display_version" class="annotation-muted">{{ workflowSource.display_version }}</span>
          </div>
          <div v-if="sourceKind === 'workflow-app' && workflowModelSummary" class="annotation-muted ann-auto-source__models" :aria-label="text('实际模型设备与精度', 'Actual model devices and precision')">
            <div>{{ workflowModelSummary }}</div>
            <div v-for="note in workflowDeviceNotes" :key="note">{{ note }}</div>
          </div>
        </div>

        <!-- 本项目可用的内置工作流应用预设 -->
        <div v-if="sourceKind === 'workflow-app' && filteredPresets.length" class="ann-preset-chips-bar">
          <div class="ann-preset-chips-bar__head">
            <strong>{{ text('内置预设', 'Presets') }}</strong>
            <AnnotationHelp in-panel :label="text('内置预设说明', 'Built-in preset help')">
              <span v-for="preset in filteredPresets" :key="preset.preset_id" class="ann-preset-help__item">
                <strong>{{ preset.name }}</strong>
                <span>{{ preset.description }}</span>
              </span>
            </AnnotationHelp>
          </div>
          <div class="ann-preset-chips">
            <div
              v-for="preset in filteredPresets"
              :key="preset.preset_id"
              class="ann-preset-chip"
              :class="{ 'is-selected': preset.runtime_ready && workflowRuntimeId === preset.workflow_runtime_id }"
            >
              <div class="ann-preset-chip__copy">
                <strong class="ann-preset-chip__name ann-ellipsis" :title="preset.name">{{ preset.name }}</strong>
                <small v-if="preset.runtime_ready" class="annotation-muted">{{ text('运行中', 'Running') }}</small>
              </div>
              <Button
                v-if="!preset.imported || !preset.published"
                size="sm"
                variant="secondary"
                :disabled="importingPresetId === preset.preset_id"
                :title="
                  preset.imported
                    ? text('发布默认版本 v1', 'Publish default v1')
                    : text('导入预设并自动发布默认版本 v1', 'Import preset and automatically publish v1')
                "
                :aria-label="`${text('一键导入预设', 'Import Preset')} ${preset.name}`"
                @click="void importPreset(preset)"
              >
                <Download :size="13" />
                {{ preset.imported ? text('发布', 'Publish') : text('导入', 'Import') }}
              </Button>
              <Button
                v-else-if="preset.runtime_ready && preset.workflow_runtime_id"
                size="sm"
                variant="secondary"
                :disabled="workflowRuntimeId === preset.workflow_runtime_id"
                :title="
                  workflowRuntimeId === preset.workflow_runtime_id
                    ? text('当前已选用此运行中应用', 'Currently selected')
                    : text(`选用运行中应用：${preset.name}`, `Select running app: ${preset.name}`)
                "
                :aria-label="`${text('选用', 'Select')} ${preset.name}`"
                @click="usePresetRuntime(preset)"
              >
                <Check :size="13" />
                {{ workflowRuntimeId === preset.workflow_runtime_id ? text('已选用', 'Selected') : text('选用', 'Select') }}
              </Button>
              <Button
                v-else
                size="sm"
                variant="secondary"
                :title="text('已发布默认版本 v1，点击前往应用页直接启动', 'v1 published — click to start in Workflow Apps')"
                :aria-label="`${text('去应用页启动', 'Start in Apps')} ${preset.name}`"
                @click="openSourcePage(preset.application_id)"
              >
                <Play :size="13" />
                {{ text('去启动', 'Start') }}
              </Button>
            </div>
          </div>
        </div>

        <InlineMessage v-if="selectedOnly && !selectedSamples.length" tone="warning" :message="text('样本选择已失效，请返回作业重新选择。','Return to the job and select samples again.')" />
        <!-- 来源不支持 / 空状态 / 未启动提醒 -->
        <InlineMessage
          v-if="sourceKind === 'workflow-app' && !workflowSupportedTask"
          tone="warning"
          :message="text('当前任务类型暂不支持本地 Workflow 应用自动标注：支持图像分类、目标检测与实例分割任务。', 'Workflow apps support classification, detection, and segmentation jobs.')"
        />
        <InlineMessage
          v-else-if="sourceKind === 'workflow-app' && !workflowSources.length && !loading"
          tone="warning"
          :message="text('暂无已启动的工作流实例', 'No running Workflow instances')"
        />
        <InlineMessage
          v-else-if="sourceKind === 'deployment' && !supportedTask"
          tone="warning"
          :message="text('当前任务类型暂不支持模型部署自动标注：支持分类、检测、实例分割、旋转框、关键点与异常检测任务。', 'Model deployments support classification, detection, segmentation, OBB, pose, and anomaly jobs.')"
        />
        <InlineMessage
          v-else-if="sourceKind === 'deployment' && !sources.length && !loading"
          tone="warning"
          :message="text('暂无匹配的模型部署', 'No matching model deployments')"
        />

        <InlineMessage
          v-if="sourceKind === 'workflow-app' && workflowSource?.ready && workflowHasCpuSession"
          tone="warning"
          :message="text('当前包含 CPU 推理', 'Some models use CPU inference')"
        />
        <InlineMessage
          v-if="sourceKind === 'deployment' && source && !source.ready"
          tone="warning"
          :message="isAnomalyJob
            ? text('所选异常部署未启动，请前往部署页启动后刷新。', 'Selected anomaly deployment is stopped. Start it in Deployments and refresh.')
            : text('部署未启动或缺少类别列表', 'Deployment stopped or missing class labels')"
        />

        <!-- 来源参数、映射以及样本范围 -->
        <template v-if="showConfigBody">
          <div v-if="sourceKind === 'deployment' && isAnomalyJob" class="ann-param-item ann-param-item--score" data-anomaly-readonly-threshold>
            <span>{{ text('模型阈值', 'Model threshold') }}</span>
            <input
              type="text"
              readonly
              :aria-label="text('模型阈值', 'Model threshold')"
              :value="
                typeof source?.decision_threshold === 'number'
                  ? `${formatAnomalyThreshold(source.decision_threshold)}${typeof source?.pixel_threshold === 'number' ? ` · ${text('像素', 'Pixel')} ${formatAnomalyThreshold(source.pixel_threshold)}` : ''}`
                  : '—'
              "
            />
          </div>
          <label v-else-if="sourceKind === 'deployment'" class="ann-param-item ann-param-item--score">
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
          <div v-else-if="workflowSource" class="ann-auto-params-bar">
              <strong>{{ text('输入与输出', 'Inputs and outputs') }}</strong>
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
          <div class="ann-auto-params-bar">
            <strong>{{ text('样本与写入', 'Samples and writes') }}</strong>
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
            <label class="ann-param-item">
              <span>{{ text('运行范围', 'Run scope') }}</span>
              <Select
                :model-value="limitToSelection ? 'selected' : 'all'"
                :options="scopeOptions"
                :disabled="selectedOnly || !selectedSamples.length"
                floating
                :aria-label="text('运行范围', 'Run scope')"
                @update:model-value="limitToSelection = $event === 'selected'"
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
          </div>
        </template>
      </div>

      <!-- 最近一次 / 活跃运行摘要卡 -->
      <section
        v-if="latestRun"
        class="annotation-panel ann-auto-status-card"
        :class="{ 'ann-auto-status-card--active': isWorking(latestRun.state) }"
        :aria-label="text('当前运行摘要', 'Latest run summary')"
      >
        <div class="ann-auto-status-card__head">
          <strong class="ann-auto-status-card__name ann-ellipsis" :title="latestRun.source.name">{{ latestRun.source.name }}</strong>
          <div class="ann-row-actions">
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

      <details v-if="history.length || historyOffset" class="ann-run-history">
        <summary>{{ text('批量运行记录', 'Batch runs') }}</summary>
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
      </details>
    </div>

    <footer v-if="canConfigure && canUseSourceKind" class="ann-auto-footer-bar">
      <Button size="sm" variant="secondary" :disabled="!valid || previewLoading || busy" @click="void runFiveSamplePreview()">
        <Eye :size="14" />
        {{ previewLoading ? text('预览推理中…', 'Previewing…') : text('抽样预览', 'Preview samples') }}
        <small v-if="!previewLoading" class="ann-auto-preview-count">{{ text('最多 5 张', 'Up to 5') }}</small>
      </Button>
      <Button size="sm" variant="primary" :disabled="!valid || busy" @click="void submitBatch()">
        <Play :size="14" />
        {{ text('开始批量自动标注', 'Start Batch Auto-Label') }}
      </Button>
    </footer>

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
  display: flex;
  flex-direction: column;
  align-self: stretch;
  min-inline-size: 0;
  min-block-size: 0;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}
.ann-auto-toolbar,
.ann-auto-source__head,
.ann-auto-source__status {
  display: flex;
  align-items: center;
  gap: 8px;
  min-inline-size: 0;
}
.ann-auto-toolbar {
  flex: none;
  justify-content: space-between;
  flex-wrap: wrap;
  padding: 6px 10px;
  min-block-size: 44px;
  border-block-end: 1px solid var(--am-border);
}
.ann-auto-toolbar > strong { overflow-wrap: anywhere; }
.ann-auto-source-switch,
.ann-auto-source__actions {
  display: inline-flex;
  flex: none;
  gap: 4px;
  margin-inline-start: auto;
}
.ann-auto-source-switch .ui-button { width: 30px; min-width: 30px; }
.ann-auto-panel__body {
  display: flex;
  flex-direction: column;
  flex: 1 1 0;
  gap: 12px;
  min-inline-size: 0;
  min-block-size: 0;
  overflow-y: auto;
  overflow-x: hidden;
  overscroll-behavior-y: contain;
  padding: 12px 10px;
  overflow-wrap: anywhere;
}
.ann-auto-card,
.ann-auto-params-bar,
.ann-auto-source,
.ann-auto-status-card {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-inline-size: 0;
  gap: 10px;
}
.ann-auto-panel__body > * { flex: none; }
.ann-auto-source__status,
.ann-auto-status-card__head,
.ann-auto-status-card .ann-row-actions,
.ann-run-metrics { flex-wrap: wrap; white-space: normal; }
.ann-auto-source__status,
.ann-run-metrics,
.ann-auto-status-card .annotation-muted { font-size: 12px; }
.ann-auto-source__head { position: relative; gap: 5px; }
.ann-auto-params-bar,
.ann-preset-chips-bar {
  border-block-start: 1px solid var(--am-border);
  padding-block-start: 12px;
}
.ann-auto-params-bar { gap: 8px; }
.ann-auto-panel :deep(.ui-select) { min-inline-size: 0; width: 100%; }
.ann-auto-panel :deep(.inline-message__body) { min-inline-size: 0; }
.ann-param-item { display: grid; gap: 4px; min-inline-size: 0; }
.ann-param-item > span { color: var(--am-text-muted); font-size: 12px; }
.ann-param-item--score input { width: 100%; min-inline-size: 0; }
.ann-preset-chips-bar,
.ann-preset-chips { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; }
.ann-preset-chips-bar__head { position: relative; display: flex; align-items: center; gap: 5px; }
.ann-preset-chips-bar__head :deep([role="tooltip"]) { white-space: normal; }
.ann-preset-help__item { display: grid; gap: 2px; }
.ann-preset-help__item + .ann-preset-help__item { margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--am-border); }
.ann-preset-help__item > strong { color: var(--am-text-strong); font-weight: 600; }
.ann-preset-help__item > span { color: var(--am-text-muted); }
.ann-preset-chip { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 6px; }
.ann-preset-chip > .ui-button { padding-inline: 6px; gap: 4px; white-space: nowrap; }
.ann-preset-chip__copy { display: flex; align-items: center; gap: 6px; min-inline-size: 0; }
.ann-preset-chip__copy > small { flex: none; white-space: nowrap; }
.ann-preset-chip.is-selected .ann-preset-chip__name { color: var(--am-action-primary-strong); }
.ann-preset-chip__name { min-inline-size: 0; font-weight: 600; }
.ann-auto-status-card { border-color: var(--am-border); padding: 10px; }
.ann-auto-status-card--active { order: -1; }
.ann-auto-status-card__head, .ann-run-metrics { display: flex; gap: 6px 10px; }
.ann-auto-status-card__name { flex: 0 0 100%; min-inline-size: 0; }
.ann-run-metrics { color: var(--am-text-muted); }
.ann-run-metrics strong { color: var(--am-text-strong); font-variant-numeric: tabular-nums; }
.ann-run-history { min-inline-size: 0; }
.ann-run-history summary { cursor: pointer; font-size: 13px; padding: 6px 0; }
.ann-auto-footer-bar {
  display: grid;
  flex: none;
  grid-template-columns: minmax(0, 1fr);
  gap: 6px;
  padding: 10px;
  border-block-start: 1px solid var(--am-border);
}
.ann-auto-footer-bar .ui-button { min-inline-size: 0; min-block-size: 34px; white-space: normal; }
.ann-auto-preview-count { margin-inline-start: auto; color: var(--am-text-muted); white-space: nowrap; }
</style>
