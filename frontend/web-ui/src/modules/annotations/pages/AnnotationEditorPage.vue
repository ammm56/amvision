<script setup lang="ts">
import { formatAnomalyScore } from '@/shared/formatters/anomaly'
import { defineAsyncComponent, computed, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { useResizeObserver } from '@vueuse/core'
import {
  ArrowLeft,
  CheckCheck,
  ChevronLeft,
  ChevronRight,
  Eye,
  EyeOff,
  Maximize,
  Redo2,
  RotateCcw,
  Save,
  SkipForward,
  Undo2,
  ZoomIn,
  ZoomOut,
} from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import AnnotationCanvas from '../components/AnnotationCanvas.vue'
import SemanticMaskTools from '../components/SemanticMaskTools.vue'
import AnomalyTools from '../components/AnomalyTools.vue'
import InstanceSegmentationTools from '../components/InstanceSegmentationTools.vue'
import AnnotationImage from '../components/AnnotationImage.vue'
import EditorSampleQueue from '../components/EditorSampleQueue.vue'
import EditorToolRail from '../components/EditorToolRail.vue'
import AutoAnnotationResultPanel from '../components/AutoAnnotationResultPanel.vue'
import EditorRightPanel from '../components/EditorRightPanel.vue'
import AnnotationAssistPanel from '../components/AnnotationAssistPanel.vue'
import EditorShortcutHelp from '../components/EditorShortcutHelp.vue'
import AnnotationConflictDialog from '../components/AnnotationConflictDialog.vue'
import { fitsImage } from '../services/oriented-box'
import { roundCoord, shiftInstanceRle, type InstanceVertex } from '../services/instance-mask'
import { lastSample } from '../services/last-sample'
import { readAnnotationSelection } from '../services/annotation-selection'
import { readRecovery, writeRecovery, removeRecovery, type RecoveryCopy } from '../services/draft-recovery'
import * as api from '../services/annotation.service'
import * as autoApi from '../services/auto-annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
import '../annotations.css'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const feedback = useFeedbackStore()
const { text, typeName } = useAnnotationText()

const job = ref<api.AnnotationJob | null>(null)
const sample = ref<api.AnnotationSample | null>(null)
const samples = ref<api.AnnotationSample[]>([])
const draft = ref<api.Draft | null>(null)
const total = ref(0)

const canvas = ref<InstanceType<typeof AnnotationCanvas> | null>(null)
const semanticCanvas = ref<InstanceType<typeof SemanticMaskTools> | null>(null)
const instanceCanvas = ref<InstanceType<typeof InstanceSegmentationTools> | null>(null)
const anomalyCanvas = ref<InstanceType<typeof AnomalyTools> | null>(null)
const rightPanel = ref<InstanceType<typeof EditorRightPanel> | null>(null)
const activeCanvas = computed(() => semanticCanvas.value ?? instanceCanvas.value ?? anomalyCanvas.value ?? canvas.value)

const AutoAnnotationPanel = defineAsyncComponent({
  loader: () => import('../components/AutoAnnotationPanel.vue'),
  loadingComponent: PageLoading,
  delay: 0,
})
const canRunAnnotation = computed(() => session.hasScopes(['annotations:run']))
const autoMode = computed(() => route.query.mode === 'auto' && showAssistTab.value && canRunAnnotation.value)
const batchPreview = ref<autoApi.AutoAnnotationPreviewResponse | null>(null)
const pendingBatchSample = ref<api.AnnotationSample | null>(null)
const validPreviewItems = computed(() => {
  const result = batchPreview.value
  const items = new Map<string, autoApi.AutoAnnotationPreviewItem>()
  if (!result || (result.rules_revision != null && result.rules_revision !== job.value?.rules_revision)) return items
  const revisions = new Map(samples.value.map(item => [item.id, item.revision]))
  if (sample.value) revisions.set(sample.value.id, Math.max(revisions.get(sample.value.id) ?? 0, sample.value.revision))
  if (pendingBatchSample.value) revisions.set(pendingBatchSample.value.id, pendingBatchSample.value.revision)
  for (const item of result.items) {
    const revision = revisions.get(item.sample_id)
    if (revision == null || item.draft_revision == null || revision === item.draft_revision) items.set(item.sample_id, item)
  }
  return items
})
const previewItem = computed(() => autoMode.value && sample.value ? validPreviewItems.value.get(sample.value.id) : undefined)
const selectedPrediction = ref('')
const focusedPrediction = computed(() => {
  if (job.value?.task_type !== 'obb' && job.value?.task_type !== 'pose') return undefined
  const objects = previewItem.value?.objects
  return objects?.find(obj => obj.id === selectedPrediction.value)?.id ?? objects?.[0]?.id
})
const filmstripImages = ref<HTMLElement | null>(null)
const filmItems = computed(() => {
  const items = new Map<string, Pick<api.AnnotationSample, 'id' | 'file_name'> & { persisted?: api.AnnotationSample }>(
    samples.value.map(item => [item.id, { id: item.id, file_name: item.file_name, persisted: item }]),
  )
  const current = pendingBatchSample.value ?? sample.value
  if (current && (!items.has(current.id) || current.revision > (items.get(current.id)?.persisted?.revision ?? -1))) {
    items.set(current.id, { id: current.id, file_name: current.file_name, persisted: current })
  }
  for (const item of validPreviewItems.value.values()) {
    if (!items.has(item.sample_id)) items.set(item.sample_id, { id:item.sample_id, file_name:item.file_name })
  }
  return [...items.values()].map(item => {
    const candidate = validPreviewItems.value.get(item.id)
    return {
      ...item,
      previewError: candidate?.error,
      sampled: !!candidate && !candidate.error,
      written: item.persisted?.annotation_source === 'auto' && item.persisted.status === 'annotated',
      preview: candidate && !candidate.error
        ? { width: candidate.width, height: candidate.height, draft: { objects: candidate.objects } }
        : item.persisted,
    }
  })
})

function scrollCurrentThumbnailIntoView() {
  const strip = filmstripImages.value
  const current = strip?.querySelector('button[aria-pressed="true"]')
  if (!strip || !current) return
  const bounds = strip.getBoundingClientRect()
  const thumbnail = current.getBoundingClientRect()
  if (thumbnail.left < bounds.left) strip.scrollLeft += thumbnail.left - bounds.left
  else if (thumbnail.right > bounds.right) strip.scrollLeft += thumbnail.right - bounds.right
}

watch([filmstripImages, () => sample.value?.id, () => filmItems.value.length], scrollCurrentThumbnailIntoView, { flush: 'post' })
useResizeObserver(filmstripImages, scrollCurrentThumbnailIntoView)
const selectedScope = computed(() => route.query.scope === 'selected' || route.query.selection !== undefined)
const scopeKey = computed(() => JSON.stringify([job.value?.id, selectedScope.value, route.query.selection ?? route.query.ids]))
const scopeIds = computed(() => {
  if (route.query.selection !== undefined) {
    return readAnnotationSelection(session.currentUser?.principal_id, String(route.params.jobId), route.query.selection)
  }
  const ids = route.query.ids
  return (Array.isArray(ids) ? ids : [ids]).filter((id): id is string => typeof id === 'string' && !!id)
})
async function showBatchPreview(result: autoApi.AutoAnnotationPreviewResponse | null) {
  batchPreview.value = result
  if (result?.items.length && !result.items.some(item => item.sample_id === sample.value?.id)) await openSampleRoute(result.items[0]!.sample_id)
}
let readingBatch = false
let queuedBatchRead = false
let queuedJobRead = false
async function refreshBatchSamples(refreshJob = false) {
  if (!autoMode.value || !job.value || !sample.value) return
  if (readingBatch) {
    queuedBatchRead = true
    queuedJobRead ||= refreshJob
    return
  }
  readingBatch = true
  const ticket = epoch
  const id = job.value.id
  const currentId = sample.value.id
  const status = queueFilter.value
  const offset = queueOffset.value
  const stillCurrent = () => ticket === epoch && autoMode.value
    && status === queueFilter.value && offset === queueOffset.value
  try {
    const [page, latestJob] = await Promise.all([
      api.listSamples(id, status, offset),
      refreshJob ? api.getJob(id) : undefined,
    ])
    if (!stillCurrent()) return
    const current = page.items.find(item => item.id === currentId) ?? await api.getSample(id, currentId)
    if (!stillCurrent() || currentId !== sample.value?.id) return
    const known = new Map(samples.value.map(item => [item.id, item]))
    samples.value = page.items.map(item => {
      const newer = known.get(item.id)
      return newer && newer.revision > item.revision ? newer : item
    })
    total.value = page.total
    if (latestJob && latestJob.revision >= job.value.revision) job.value = latestJob
    if (current.revision > sample.value.revision) pendingBatchSample.value = current
  } catch (cause) {
    if (stillCurrent()) error.value = (cause as Error).message
  } finally {
    readingBatch = false
    if (queuedBatchRead) {
      const includeJob = queuedJobRead
      queuedBatchRead = false
      queuedJobRead = false
      void refreshBatchSamples(includeJob)
    }
  }
}
function reloadAfterBatch() {
  batchPreview.value = null
  return refreshBatchSamples(true)
}
const editorMode = ref<'manual' | 'interactive'>('manual')
const lastEditSource = ref<'manual' | 'interactive'>('manual')
const vertex = ref<InstanceVertex | null>(null)
const selected = ref<string | null>(null)
const selectedIds = ref<string[]>([])
const hiddenIds = ref<string[]>([])
const showCanvasAnnotations = ref(true)
const canvasHiddenIds = computed(() => !showCanvasAnnotations.value
  ? (draft.value?.objects ?? []).map(object => object.id) : hiddenIds.value)
const canvasCandidates = computed(() => !showCanvasAnnotations.value ? [] : previewItem.value?.objects ?? previewObjects.value)
const lockedIds = ref<string[]>([])
const showCrosshair = ref(false)
const category = ref(0)
const tool = ref<'select' | 'box' | 'pan' | 'point'>('select')
const scale = ref(1)
const semanticBusy = ref(false)
const semanticReady = ref(false)
const poseMode = ref<'sequential' | 'free'>('sequential')
const showSkeleton = ref(true)
const pointIndex = ref(0)
const preferPointIndex = ref(false)

const queueFilter = ref('')
const queueOffset = ref(0)
const switchingSample = ref(false)
let loadedPrincipalId: string | undefined

const error = ref('')
const savedJson = ref('')
const saving = ref(false)
const conflict = ref(false)
const localCopy = ref<RecoveryCopy | null>(null)
const recoveryWarning = ref('')
const loading = ref(false)
const mergeOpen = ref(false)
const mergeServer = ref<api.AnnotationSample | null>(null)
const mergeJob = ref<api.AnnotationJob | null>(null)
const undoStack = ref<api.Draft[]>([])
const redoStack = ref<api.Draft[]>([])
const skipOpen = ref(false)
const skipReason = ref('')
const leaveConfirmResolver = ref<((allow: boolean) => void) | null>(null)

const interactivePresets = ref<api.WorkflowPreset[]>([])
const importingPresetId = ref('')
const quickSources = ref<autoApi.AutoAnnotationSource[]>([])
const quickBusy = ref(false)
const locateSources = ref<autoApi.WorkflowAutoAnnotationSource[]>([])
const locateRuntime = ref('')
const locateText = ref('')
const locateSourcesError = ref('')
const locateSource = computed(() => locateSources.value.find(item => item.workflow_runtime_id === locateRuntime.value))
const locateReady = computed(() => !!locateSource.value?.ready && !!locateText.value.trim() && enabledCategories.value.some(c => c.id === category.value))
const candidateKind = ref<'sam' | 'locate'>('sam')
let locateGeneration = 0

const assistSources = ref<autoApi.AssistWorkflowSource[]>([])
const selectedAssistRuntimeId = ref('')
const assistMode = ref<'off' | 'point' | 'box'>('off')
const assistBusy = ref(false)
const assistError = ref('')
const assistPoints = ref<autoApi.InteractivePromptPoint[]>([])
const assistBox = ref<[number, number, number, number] | null>(null)
const previewObjects = ref<api.AnnotationObject[]>([])
const previewScores = ref<(number | null)[]>([])
const previewWarnings = ref<string[]>([])
const propagationSources = ref<autoApi.PropagationWorkflowSource[]>([])
const selectedPropagationRuntimeId = ref('')
const propagateBusy = ref(false)
const propagateError = ref('')
const propagateResult = ref<autoApi.VideoPropagateResponse | null>(null)

const readOnly = computed(() => !session.hasScopes(['annotations:write']) || localCopy.value !== null)
const showAssistTab = computed(
  () =>
    !!job.value &&
    ['classification', 'detection', 'segmentation', 'obb', 'pose', 'anomaly'].includes(job.value.task_type),
)
const interactiveSupported = computed(
  () =>
    !!job.value &&
    ['detection', 'segmentation'].includes(job.value.task_type),
)
const workflowAssistSupported = computed(() => interactiveSupported.value && session.hasScopes(['workflows:read', 'annotations:run']))
const canUseInteractive = computed(() => showAssistTab.value && (
  workflowAssistSupported.value ||
  (canRunAnnotation.value && session.hasScopes(['models:read']))
))
const currentMode = computed(() => autoMode.value ? 'auto' : canUseInteractive.value ? editorMode.value : 'manual')
watch(autoMode, () => { showCanvasAnnotations.value = true })
const dirty = computed(() => !!draft.value && JSON.stringify(draft.value) !== savedJson.value)
watch(() => [
  pendingBatchSample.value, dirty.value, saving.value, conflict.value, localCopy.value,
  canvas.value?.editing, instanceCanvas.value?.editing, switchingSample.value,
], () => {
  const next = pendingBatchSample.value
  if (!next || next.id !== sample.value?.id || switchingSample.value || dirty.value || saving.value
    || conflict.value || localCopy.value || canvas.value?.editing || instanceCanvas.value?.editing) return
  pendingBatchSample.value = null
  if (next.revision <= sample.value.revision) return
  selected.value = null
  selectedIds.value = []
  undoStack.value = []
  redoStack.value = []
  acknowledgeSample(next)
  draft.value = clone(next.draft)
  savedJson.value = JSON.stringify(next.draft)
}, { flush: 'post' })
const currentObject = computed(() => draft.value?.objects.find(o => o.id === selected.value))
const cacheKey = computed(
  () =>
    `amvision:annotation:${session.currentUser?.principal_id}:${job.value?.project_id}:${job.value?.id}:${sample.value?.id}:${sample.value?.image_digest}`,
)

let timer: ReturnType<typeof setTimeout> | undefined
let assistAbortController: AbortController | null = null
let assistInFlight: AbortController | null = null
let epoch = 0
let savePromise: Promise<boolean> | null = null
let toolBeforeSpace: 'select' | 'box' | 'pan' | 'point' | null = null

const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T

const statusIndicator = computed(() => {
  if (localCopy.value) return { tone: 'is-warn', label: text('待核对草稿', 'Draft needs comparison') }
  if (switchingSample.value) return { tone: 'is-info', label: text('切换中…', 'Switching…') }
  if (loading.value) return { tone: 'is-info', label: text('读取中…', 'Loading…') }
  if (!sample.value) return { tone: 'is-neutral', label: text('未读取', 'Not loaded') }
  if (saving.value) return { tone: 'is-info', label: text('保存中…', 'Saving…') }
  if (error.value && dirty.value) return { tone: 'is-bad', label: text('保存失败 · 未保存', 'Save failed · Unsaved') }
  if (dirty.value) return { tone: 'is-warn', label: text('未保存', 'Unsaved') }
  return { tone: 'is-ok', label: text('已保存', 'Saved') }
})

const enabledCategories = computed(() => job.value?.rules.categories.filter(c => c.enabled) ?? [])

const activeQueueFilter = computed(() => queueFilter.value)
const currentQueueIndex = computed(() => {
  if (!sample.value) return -1
  const idx = samples.value.findIndex(item => item.id === sample.value!.id)
  if (idx >= 0) return queueOffset.value + idx
  return activeQueueFilter.value ? -1 : sample.value.ordinal
})
const canGoPrev = computed(() => {
  if (semanticBusy.value || !sample.value) return false
  if (!samples.value.length && total.value === 0) return false
  if (activeQueueFilter.value && currentQueueIndex.value === -1) return samples.value.length > 0
  return currentQueueIndex.value > 0
})
const canGoNext = computed(() => {
  if (semanticBusy.value || !sample.value) return false
  if (!samples.value.length && total.value === 0) return false
  if (activeQueueFilter.value && currentQueueIndex.value === -1) return samples.value.length > 0
  return currentQueueIndex.value >= 0 && currentQueueIndex.value + 1 < total.value
})

function acknowledgeSample(value: api.AnnotationSample) {
  sample.value = value
  samples.value = samples.value.map(item => (item.id === value.id ? value : item))
}

async function loadQueue(jobData: api.AnnotationJob, statusKey: string, currentOrdinal = 0) {
  const offset = !statusKey && currentOrdinal >= 40 ? Math.floor(currentOrdinal / 40) * 40 : 0
  const page = await api.listSamples(jobData.id, statusKey, offset)
  return { ...page, offset }
}

function resetAssistState(exitMode = true) {
  ++locateGeneration
  if (exitMode) {
    assistAbortController?.abort()
    assistInFlight?.abort()
  }
  assistAbortController = null
  assistPoints.value = []
  assistBox.value = null
  previewObjects.value = []
  previewScores.value = []
  previewWarnings.value = []
  assistError.value = ''
  assistBusy.value = false
  if (exitMode) assistMode.value = 'off'
}

async function switchEditorMode(mode: 'manual' | 'interactive' | 'auto') {
  if (readOnly.value ||
      (mode === 'interactive' && !canUseInteractive.value) ||
      (mode === 'auto' && (!showAssistTab.value || !canRunAnnotation.value))) return
  if (mode === 'auto' || autoMode.value) {
    if (!(await guardLeave())) return
    resetAssistState()
    batchPreview.value = null
    const query = { ...route.query }
    if (mode === 'auto') query.mode = 'auto'
    else delete query.mode
    await router.replace({ query })
    if (mode === 'auto') { editorMode.value = 'manual'; return }
  }
  editorMode.value = mode
  if (mode === 'manual') {
    resetAssistState(true)
  }
}

async function refreshInteractivePresets(ticket = epoch) {
  if (!job.value || !session.hasScopes(['workflows:read'])) return
  if (typeof api.listWorkflowPresets !== 'function') return
  try {
    const res = await api.listWorkflowPresets(job.value.project_id)
    if (ticket === epoch) interactivePresets.value = res.items
  } catch {
    // 预设列表为可选能力
  }
}

async function handleImportPreset(preset: api.WorkflowPreset) {
  if (!job.value || importingPresetId.value) return
  importingPresetId.value = preset.preset_id
  try {
    const res = await api.importWorkflowPreset(job.value.project_id, preset.preset_id)
    const versionSuffix = res.published ? `（已自动发布 ${res.display_version ?? 'v1'}，可直接启动）` : ''
    feedback.success(
      text(
        `已导入内置预设「${preset.name}」${versionSuffix}`,
        `Imported preset "${preset.name}"${res.published ? ` (${res.display_version ?? 'v1'} published)` : ''}`,
      ),
    )
    await Promise.all([
      refreshInteractivePresets(),
      refreshAssistSources(),
      refreshLocateSources(),
      refreshPropagationSources(),
    ])
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    importingPresetId.value = ''
  }
}

async function refreshAssistSources(ticket = epoch) {
  if (!job.value || !interactiveSupported.value || !session.hasScopes(['workflows:read'])) return
  if (typeof autoApi.listAssistSources !== 'function') return
  try {
    const res = await autoApi.listAssistSources(job.value.id)
    if (ticket !== epoch) return
    assistSources.value = res.items
    if (
      !selectedAssistRuntimeId.value ||
      !res.items.some(item => item.workflow_runtime_id === selectedAssistRuntimeId.value)
    ) {
      selectedAssistRuntimeId.value =
        res.items.find(item => item.ready)?.workflow_runtime_id ??
        res.items[0]?.workflow_runtime_id ??
        ''
    }
    assistError.value = ''
  } catch (e) {
    if (ticket === epoch) assistError.value = (e as Error).message
  }
}

async function refreshLocateSources(ticket = epoch) {
  if (!job.value || !workflowAssistSupported.value) return
  locateSourcesError.value = ''
  try {
    const response = await autoApi.listTextLocalizationSources(job.value.id)
    if (ticket !== epoch) return
    locateSources.value = response.items
    if (!locateSources.value.some(item => item.workflow_runtime_id === locateRuntime.value)) {
      locateRuntime.value = (response.items.find(item => item.ready) ?? response.items[0])?.workflow_runtime_id ?? ''
    }
  } catch (cause) {
    if (ticket !== epoch) return
    locateSources.value = []
    locateSourcesError.value = (cause as Error).message
  }
}

async function locate() {
  const src = locateSource.value, current = sample.value, currentJob = job.value
  if (!src || !current || !currentJob || !locateReady.value || readOnly.value) return
  resetAssistState()
  const generation = locateGeneration
  const prompt = locateText.value.trim()
  candidateKind.value = 'locate'
  assistBusy.value = true
  try {
    const result = await autoApi.quickPredictSample(currentJob.id, current.id, {
      source_kind: 'workflow-app', workflow_runtime_id: src.workflow_runtime_id, source_revision: src.revision,
      expected_draft_revision: current.revision, expected_rules_revision: currentJob.rules_revision,
      image_input: src.image_inputs[0]!.binding_id, output_binding: src.outputs[0]!.binding_id,
      text_inputs: { [src.text_inputs[0]!.binding_id]: prompt }, category_field: 'class_name',
      category_mapping: { [prompt]: category.value }, score_threshold: null,
    })
    if (generation !== locateGeneration || result.sample_id !== sample.value?.id || result.draft_revision !== sample.value?.revision || result.rules_revision !== job.value?.rules_revision) return
    previewObjects.value = result.objects
    previewScores.value = result.scores
    previewWarnings.value = result.warnings
    if (!result.objects.length) assistError.value = text('未找到匹配目标','No matching objects')
  } catch (cause) { if (generation === locateGeneration) assistError.value = (cause as Error).message }
  finally { if (generation === locateGeneration) assistBusy.value = false }
}

async function refreshQuickSources(ticket = epoch) {
  if (!job.value || !session.hasScopes(['models:read']) || !session.hasScopes(['annotations:run'])) return
  if (typeof autoApi.listSources !== 'function') return
  try {
    const res = await autoApi.listSources(job.value.id, 0)
    if (ticket === epoch) quickSources.value = res.items
  } catch {
    // 单图预标来源为可选增强能力
  }
}

async function refreshPropagationSources(ticket = epoch) {
  if (!job.value || !interactiveSupported.value || !session.hasScopes(['workflows:read'])) return
  if (typeof autoApi.listPropagationSources !== 'function') return
  try {
    const res = await autoApi.listPropagationSources(job.value.id)
    if (ticket !== epoch) return
    propagationSources.value = res.items
    if (
      !selectedPropagationRuntimeId.value ||
      !res.items.some(item => item.workflow_runtime_id === selectedPropagationRuntimeId.value)
    ) {
      selectedPropagationRuntimeId.value =
        res.items.find(item => item.ready)?.workflow_runtime_id ??
        res.items[0]?.workflow_runtime_id ??
        ''
    }
    propagateError.value = ''
  } catch (e) {
    if (ticket === epoch) propagateError.value = (e as Error).message
  }
}

async function handlePropagateKeyframe(payload: { direction: 'forward' | 'backward'; windowSize: number }) {
  if (!job.value || !sample.value || readOnly.value) return
  if (typeof autoApi.propagateKeyframe !== 'function') return
  const src = propagationSources.value.find(
    item => item.workflow_runtime_id === selectedPropagationRuntimeId.value,
  )
  if (!src || !src.ready) {
    propagateError.value = text('视频传播应用未启动，请先在应用页手动启动', 'Video propagation app is not running')
    return
  }
  const frameInput = src.frame_inputs[0]?.binding_id
  const promptInput = src.prompt_inputs[0]?.binding_id
  const outputBinding = src.outputs[0]?.binding_id
  if (!frameInput || !promptInput || !outputBinding) {
    propagateError.value = text('所选应用缺少必需的帧或轨迹端口', 'Selected app is missing required frame/track ports')
    return
  }
  if (dirty.value) {
    await save()
    if (!sample.value || conflict.value) return
  }
  propagateBusy.value = true
  propagateError.value = ''
  propagateResult.value = null
  try {
    const res = await autoApi.propagateKeyframe(job.value.id, sample.value.id, {
      workflow_runtime_id: src.workflow_runtime_id,
      expected_source_revision: src.revision,
      expected_worker_epoch: src.worker_epoch,
      expected_rules_revision: job.value.rules_revision,
      frame_input: frameInput,
      prompt_input: promptInput,
      output_binding: outputBinding,
      direction: payload.direction,
      window_size: payload.windowSize,
    })
    propagateResult.value = res
    feedback.success(
      text(
        `已向${res.direction === 'forward' ? '后续' : '前置'} ${res.propagated_frames} 帧传播并写入 ${res.applied_frames} 帧（共 ${res.object_count} 个对象）`,
        `Propagated ${res.object_count} object(s) to ${res.applied_frames} adjacent frame(s)`,
      ),
    )
    const refreshed = await api.listSamples(job.value.id, queueFilter.value, queueOffset.value)
    samples.value = refreshed.items
    total.value = refreshed.total
  } catch (e) {
    propagateError.value = (e as Error).message
  } finally {
    propagateBusy.value = false
  }
}

let assistWork: Promise<unknown> = Promise.resolve()
async function runInteractivePredict(promptKind: 'point' | 'box') {
  if (!job.value || !sample.value || readOnly.value) return
  const src = assistSources.value.find(item => item.workflow_runtime_id === selectedAssistRuntimeId.value)
  if (!src || !src.ready) {
    assistError.value = text('交互式辅助应用未启动，请先在应用页手动启动', 'Assist app is not running')
    return
  }
  const imageInput = src.image_inputs[0]?.binding_id
  const promptInput = src.prompt_inputs[0]?.binding_id
  const outputBinding = src.outputs[0]?.binding_id
  if (!imageInput || !promptInput || !outputBinding) {
    assistError.value = text('所选交互辅助应用缺少图像或提示接口', 'Selected app lacks required ports')
    return
  }
  const controller = new AbortController()
  assistAbortController = controller
  const ticket = epoch
  candidateKind.value = 'sam'
  previewObjects.value = []
  previewScores.value = []
  const reqSampleId = sample.value.id
  assistBusy.value = true
  assistError.value = ''
  try {
    const requestJob = job.value.id
    const body: autoApi.InteractiveAssistPredictRequest = {
        workflow_runtime_id: src.workflow_runtime_id,
        expected_source_revision: src.revision,
        expected_worker_epoch: src.worker_epoch,
        expected_draft_revision: sample.value.revision,
        expected_rules_revision: job.value.rules_revision,
        image_input: imageInput,
        prompt_input: promptInput,
        output_binding: outputBinding,
        category_id: category.value,
        prompt_kind: promptKind,
        points: promptKind === 'point' ? assistPoints.value : [],
        bbox_xyxy: promptKind === 'box' && assistBox.value ? assistBox.value : undefined,
    }
    const prediction = assistWork.then(() => {
      if (assistAbortController !== controller || ticket !== epoch) return
      assistInFlight = controller
      return autoApi.predictInteractiveAssist(requestJob, reqSampleId, body, controller.signal).finally(() => {
        if (assistInFlight === controller) assistInFlight = null
      })
    })
    assistWork = prediction.catch(() => undefined)
    const res = await prediction
    if (!res || assistAbortController !== controller || ticket !== epoch || sample.value?.id !== reqSampleId) return
    if (res.sample_id !== reqSampleId || res.draft_revision !== sample.value.revision ||
        res.rules_revision !== job.value?.rules_revision || res.source_revision !== src.revision ||
        res.worker_epoch !== src.worker_epoch) return
    previewObjects.value = res.objects
    previewScores.value = res.scores
    previewWarnings.value = res.warnings
  } catch (e) {
    if (assistAbortController !== controller || ticket !== epoch || sample.value?.id !== reqSampleId) return
    assistError.value = (e as Error).message
  } finally {
    if (assistAbortController === controller && ticket === epoch) {
      assistBusy.value = false
    }
  }
}

function handleAssistPoint(point: autoApi.InteractivePromptPoint) {
  if (assistMode.value !== 'point' || readOnly.value) return
  assistBox.value = null
  assistPoints.value = [...assistPoints.value, point]
  void runInteractivePredict('point')
}

function handleAssistBox(box: [number, number, number, number]) {
  if (assistMode.value !== 'box' || readOnly.value) return
  assistPoints.value = []
  assistBox.value = box
  void runInteractivePredict('box')
}

function acceptAssistPreview() {
  if (!previewObjects.value.length || !draft.value || readOnly.value) return
  const next = clone(draft.value)
  next.disposition = 'normal'
  next.reason = ''
  const added = previewObjects.value.map(obj => ({
    ...clone(obj),
    id: crypto.randomUUID(),
  }))
  next.objects.push(...added)
  edit(next, 'interactive')
  selected.value = added[added.length - 1]?.id ?? selected.value
  resetAssistState(false)
  rightPanel.value?.showObjects()
  feedback.success(text(`已将 ${added.length} 个交互预测对象写入画布`, `Added ${added.length} object(s) to canvas`))
}

function cancelAssistPreview() {
  resetAssistState(false)
}

function toggleAssistMode() {
  if (!interactiveSupported.value || readOnly.value) return
  if (assistMode.value !== 'off') {
    resetAssistState(true)
    return
  }
  editorMode.value = 'interactive'
  const src = assistSources.value.find(item => item.workflow_runtime_id === selectedAssistRuntimeId.value)
  if (!src?.ready) {
    feedback.warning(text('请先在右侧交互引擎页选择运行中的交互辅助应用', 'Select a running interactive assist app'))
    return
  }
  resetAssistState(true)
  assistMode.value = 'point'
}

async function handleQuickPredict(deploymentInstanceId: string) {
  if (!job.value || !sample.value || !draft.value || readOnly.value || quickBusy.value) return
  const src = quickSources.value.find(item => item.deployment_instance_id === deploymentInstanceId)
  if (!src || !src.ready) return
  const isAnomaly = job.value.task_type === 'anomaly'
  const labels = src.labels ?? []
  const enabledCats = job.value.rules.categories.filter(c => c.enabled)
  const fallbackCat = enabledCats[0]?.id ?? null
  const categoryMapping: Record<string, number | null> = {}
  if (isAnomaly) {
    categoryMapping['0'] = null
    categoryMapping['1'] = fallbackCat
  } else {
    labels.forEach((label, idx) => {
      const exact = enabledCats.find(c => c.name.trim().toLowerCase() === label.trim().toLowerCase())
      categoryMapping[String(idx)] = exact ? exact.id : fallbackCat
    })
  }
  const ticket = epoch
  const revision = sample.value.revision
  const rulesRevision = job.value.rules_revision
  const generation = locateGeneration
  const submittedDraft = draft.value
  quickBusy.value = true
  error.value = ''
  try {
    const res = await autoApi.quickPredictSample(job.value.id, sample.value.id, {
      source_kind: 'deployment',
      deployment_instance_id: deploymentInstanceId,
      source_revision: src.revision,
      expected_draft_revision: sample.value.revision,
      expected_rules_revision: job.value.rules_revision,
      category_mapping: categoryMapping,
      score_threshold: isAnomaly ? (src.decision_threshold ?? 0.5) : 0.3,
    })
    if (generation !== locateGeneration || res.sample_id !== sample.value?.id || ticket !== epoch || revision !== sample.value?.revision || rulesRevision !== job.value?.rules_revision || autoMode.value || editorMode.value !== 'interactive') return
    const added = (res.objects ?? []).map(obj => ({
      ...clone(obj),
      id: crypto.randomUUID(),
    }))
    if (isAnomaly) {
      if (draft.value !== submittedDraft) {
        feedback.warning(text('预测期间标注已修改，已保留当前草稿', 'Annotations changed during prediction. Current draft kept.'))
        return
      }
      if (typeof res.is_anomalous !== 'boolean'
        || (res.verdict != null && res.verdict !== (res.is_anomalous ? 'anomaly' : 'normal'))
        || (!res.is_anomalous && added.length)) {
        feedback.warning(text('模型未返回有效的瑕疵判定，未写入画布', 'Invalid anomaly verdict. The canvas was not changed.'))
        return
      }
      if (!res.is_anomalous && draft.value.objects.length) {
        feedback.warning(text('模型判定正常，已保留现有缺陷区域。请复核后手动确认图像结论。', 'Predicted normal. Existing defect regions kept for review.'))
        return
      }
      const next = clone(draft.value)
      next.disposition = 'normal'
      next.reason = ''
      next.is_anomalous = res.is_anomalous
      if (added.length) next.objects.push(...added)
      edit(next, 'interactive')
      if (added.length) selected.value = added[added.length - 1]?.id ?? selected.value
      const scoreText = formatAnomalyScore(res.anomaly_score, res.decision_threshold ?? src.decision_threshold)
      feedback.success(
        res.is_anomalous
          ? text(
              `单图预测：判定 异常（分数 ${scoreText}），写入 ${added.length} 个缺陷区域`,
              `Predicted anomaly (score ${scoreText}), added ${added.length} defect region(s)`,
            )
          : text(
              `单图预测：判定 正常（分数 ${scoreText}）`,
              `Predicted normal (score ${scoreText})`,
            ),
      )
      return
    }
    if (added.length) {
      const next = clone(draft.value)
      next.disposition = 'normal'
      next.reason = ''
      next.objects.push(...added)
      edit(next, 'interactive')
      selected.value = added[added.length - 1]?.id ?? selected.value
    }
    feedback.success(
      added.length
        ? text(`单图预测写入 ${added.length} 个对象（耗时 ${res.elapsed_ms} ms）`, `Added ${added.length} predicted object(s) (${res.elapsed_ms} ms)`)
        : text('模型未检测到符合阈值的目标', 'No targets matched the threshold'),
    )
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    if (ticket === epoch) quickBusy.value = false
  }
}

async function load() {
  pendingBatchSample.value = null
  resetAssistState(true)
  propagateError.value = ''
  propagateResult.value = null
  quickBusy.value = false
  selected.value = null
  selectedIds.value = []
  hiddenIds.value = []
  lockedIds.value = []
  tool.value = job.value?.task_type === 'classification' ? 'pan' : 'select'
  clearTimeout(timer)
  const ticket = ++epoch
  const targetJobId = String(route.params.jobId)
  const sameJobSwitch = Boolean(
    job.value?.id === targetJobId &&
      sample.value &&
      draft.value &&
      loadedPrincipalId === session.currentUser?.principal_id,
  )
  loading.value = !sameJobSwitch
  switchingSample.value = sameJobSwitch
  error.value = ''
  recoveryWarning.value = ''
  conflict.value = false
  mergeOpen.value = false
  mergeServer.value = null
  mergeJob.value = null
  localCopy.value = null
  undoStack.value = []
  redoStack.value = []
  if (!sameJobSwitch) {
    draft.value = null
    sample.value = null
  }
  try {
    const j = sameJobSwitch && job.value ? job.value : await api.getJob(targetJobId)
    if (ticket !== epoch) return
    job.value = j
    loadedPrincipalId = session.currentUser?.principal_id
    if (!sameJobSwitch) {
      category.value = j.rules.categories.find(c => c.enabled)?.id ?? 0
      if (j.task_type === 'classification') tool.value = 'pan'
    }
    const queryStatus = typeof route.query.status === 'string' ? route.query.status : ''
    const initialFilter = queryStatus || queueFilter.value
    queueFilter.value = initialFilter

    const requestedSample = typeof route.query.sample === 'string' ? route.query.sample : ''
    const routeSampleId = String(route.params.sampleId || requestedSample || '')
    let page = { items: samples.value, total: total.value, offset: queueOffset.value }
    if (!sameJobSwitch || !samples.value.length || (routeSampleId && !samples.value.some(item => item.id === routeSampleId))) {
      page = await loadQueue(j, initialFilter)
      if (ticket !== epoch) return
      samples.value = page.items
      total.value = page.total
      queueOffset.value = page.offset
    }
    const id = routeSampleId || page.items[0]?.id || ''
    if (!id) return
    const value = await api.getSample(j.id, id)
    if (ticket !== epoch) return
    sample.value = value
    draft.value = clone(value.draft)
    savedJson.value = JSON.stringify(value.draft)
    const requestedObject = typeof route.query.object === 'string' ? route.query.object : ''
    if (requestedObject && value.draft.objects.some(o => o.id === requestedObject)) {
      selectSingleObject(requestedObject)
    }
    lastSample(session.currentUser?.principal_id, j.project_id, j.id, value.id)
    if (!sameJobSwitch) {
      void refreshInteractivePresets(ticket)
      void refreshLocateSources(ticket)
      void refreshAssistSources(ticket)
      void refreshQuickSources(ticket)
      void refreshPropagationSources(ticket)
    }
    if (!initialFilter && value.ordinal >= 40 && !samples.value.some(item => item.id === value.id)) {
      const targetOffset = Math.floor(value.ordinal / 40) * 40
      const nearby = await api.listSamples(j.id, '', targetOffset)
      if (ticket !== epoch) return
      samples.value = nearby.items
      total.value = nearby.total
      queueOffset.value = targetOffset
    } else if (
      initialFilter &&
      !samples.value.some(item => item.id === value.id) &&
      page.total > samples.value.length
    ) {
      // 深链进入带筛选的超页样本时，定位所属 40 条分页以维持序号与上下张连续性
      for (let probeOffset = 40; probeOffset < page.total; probeOffset += 40) {
        const probe = await api.listSamples(j.id, initialFilter, probeOffset)
        if (ticket !== epoch) return
        if (probe.items.some(item => item.id === value.id)) {
          samples.value = probe.items
          total.value = probe.total
          queueOffset.value = probeOffset
          break
        }
      }
    }
    if (!readOnly.value) {
      try {
        const copy = await readRecovery(cacheKey.value)
        if (ticket !== epoch) return
        if (copy?.draft && JSON.stringify(copy.draft) !== savedJson.value) {
          localCopy.value = copy
          mergeOpen.value = true
        }
      } catch {
        if (ticket === epoch) {
          recoveryWarning.value = text('本地恢复副本无法读取，请保持页面打开。', 'Local recovery cannot be read. Keep this page open.')
        }
      }
    }
  } catch (e) {
    if (ticket === epoch) error.value = (e as Error).message
  } finally {
    if (ticket === epoch) {
      loading.value = false
      switchingSample.value = false
    }
  }
}

watch([locateRuntime, locateText, selectedAssistRuntimeId, category, () => sample.value?.revision, () => job.value?.rules_revision,
  () => locateSource.value?.revision, () => assistSources.value.find(s => s.workflow_runtime_id === selectedAssistRuntimeId.value)?.revision],
  () => resetAssistState(false), { flush:'sync' })

watch(() => route.query.object, nextObj => {
  if (typeof nextObj === 'string' && nextObj && draft.value?.objects.some(o => o.id === nextObj)) {
    selectSingleObject(nextObj)
  }
})

watch(
  [() => route.params.jobId, () => route.params.sampleId, () => session.currentUser?.principal_id],
  () => void load(),
  { immediate: true },
)

watch(queueFilter, async nextFilter => {
  if (!job.value || loading.value) return
  try {
    queueOffset.value = 0
    const page = await api.listSamples(job.value.id, nextFilter, 0)
    samples.value = page.items
    total.value = page.total
    const nextQuery = { ...route.query }
    if (nextFilter) nextQuery.status = nextFilter
    else delete nextQuery.status
    void router.replace({ query: nextQuery }).catch(() => {})
  } catch (e) {
    error.value = (e as Error).message
  }
})

function edit(next: api.Draft, source: 'manual' | 'interactive' = 'manual') {
  if (readOnly.value || !draft.value) return
  lastEditSource.value = source
  undoStack.value.push(clone(draft.value))
  if (job.value?.task_type === 'semantic-segmentation') {
    let size = 0
    let start = undoStack.value.length
    while (start > 0 && undoStack.value.length - start < 12) {
      size += undoStack.value[start - 1]?.semantic_mask_edit?.length ?? 0
      if (size > 64 * 1024 * 1024) break
      start--
    }
    undoStack.value.splice(0, start)
  } else if (undoStack.value.length > 100) {
    undoStack.value.shift()
  }
  redoStack.value = []
  draft.value = clone(next)
  schedule()
}

function persistRecovery() {
  if (!sample.value || !draft.value) return
  const ticket = epoch
  void writeRecovery(cacheKey.value, {
    revision: sample.value.revision,
    rulesRevision: job.value?.rules_revision,
    base: JSON.parse(savedJson.value),
    draft: draft.value,
  }).catch(() => {
    if (ticket === epoch) {
      recoveryWarning.value = text(
        '本地恢复副本无法保存，请保持页面打开并重试保存。',
        'Local recovery is unavailable. Keep this page open and retry saving.',
      )
    }
  })
}

function schedule() {
  resetAssistState(false)
  batchPreview.value = null
  persistRecovery()
  clearTimeout(timer)
  if (!conflict.value) timer = setTimeout(() => void save(), 700)
}

async function save(): Promise<boolean> {
  if (semanticBusy.value) return false
  if (savePromise) return savePromise
  if (!dirty.value || !job.value || !sample.value || !draft.value) return !dirty.value
  if (readOnly.value || conflict.value) return false
  const currentEpoch = epoch
  const j = job.value
  const s = sample.value
  const key = cacheKey.value
  saving.value = true
  savePromise = (async () => {
    try {
      while (dirty.value && epoch === currentEpoch && draft.value && sample.value) {
        const content = clone(draft.value)
        const result = await api.saveDraft(j.id, s.id, sample.value.revision, j.rules_revision, content, lastEditSource.value)
        if (epoch !== currentEpoch) return false
        acknowledgeSample(result)
        if (j.task_type === 'semantic-segmentation') {
          if (JSON.stringify(draft.value) === JSON.stringify(content)) draft.value = clone(result.draft)
          savedJson.value = JSON.stringify(result.draft)
        } else {
          savedJson.value = JSON.stringify(content)
        }
        if (dirty.value) persistRecovery()
      }
      if (epoch !== currentEpoch) return false
      error.value = ''
      try {
        await removeRecovery(key)
      } catch {
        recoveryWarning.value = text('服务端已保存，本地副本清理失败。', 'Saved on the server; local copy cleanup failed.')
      }
      if (dirty.value) {
        persistRecovery()
        schedule()
      }
      return !dirty.value
    } catch (e) {
      if (epoch === currentEpoch) {
        error.value = (e as Error).message
        conflict.value = typeof e === 'object' && e !== null && 'status' in e && e.status === 409
      }
      return false
    } finally {
      saving.value = false
      savePromise = null
      if (epoch !== currentEpoch && dirty.value && !readOnly.value) schedule()
    }
  })()
  return savePromise
}

watch(semanticBusy, value => {
  if (!value && dirty.value && !readOnly.value) schedule()
})

async function guardLeave(): Promise<boolean> {
  if (semanticBusy.value) return false
  if (!dirty.value) return true
  const ok = await save()
  if (ok) return true
  persistRecovery()
  return await new Promise<boolean>(resolve => {
    leaveConfirmResolver.value = resolve
  })
}

function confirmLeaveWithRecovery(allow: boolean) {
  if (allow) persistRecovery()
  const resolver = leaveConfirmResolver.value
  leaveConfirmResolver.value = null
  resolver?.(allow)
}

onBeforeRouteLeave(() => guardLeave())
onBeforeRouteUpdate((to, from) => to.path === from.path || guardLeave())

function protect(event: BeforeUnloadEvent) {
  if (dirty.value || semanticBusy.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}
window.addEventListener('beforeunload', protect)
onBeforeUnmount(() => {
  epoch++
  clearTimeout(timer)
  assistAbortController?.abort()
  assistInFlight?.abort()
  window.removeEventListener('beforeunload', protect)
})

function undo() {
  if (semanticBusy.value || saving.value) return
  const previous = undoStack.value.pop()
  if (previous && draft.value) {
    redoStack.value.push(clone(draft.value))
    draft.value = previous
    schedule()
  }
}

function redo() {
  if (semanticBusy.value || saving.value) return
  const next = redoStack.value.pop()
  if (next && draft.value) {
    undoStack.value.push(clone(draft.value))
    draft.value = next
    schedule()
  }
}

function selectSingleObject(id: string | null) {
  selected.value = id
  selectedIds.value = id ? [id] : []
}

function toggleSelectObject(id: string) {
  if (selectedIds.value.includes(id)) {
    selectedIds.value = selectedIds.value.filter(entry => entry !== id)
    if (selected.value === id) {
      selected.value = selectedIds.value[selectedIds.value.length - 1] ?? null
    }
  } else {
    selectedIds.value = [...selectedIds.value, id]
    selected.value = id
  }
}

function clearMultiSelect() {
  selectedIds.value = selected.value ? [selected.value] : []
}

function toggleLock(id: string) {
  if (lockedIds.value.includes(id)) {
    lockedIds.value = lockedIds.value.filter(entry => entry !== id)
  } else {
    lockedIds.value = [...lockedIds.value, id]
  }
}

function shiftObjectCopy(obj: api.AnnotationObject, width: number, height: number): api.AnnotationObject {
  const copy = clone(obj)
  copy.id = crypto.randomUUID()
  const dx = 12
  const dy = 12
  if (copy.bbox) {
    const [bx, by, bw, bh] = copy.bbox
    let appliedDx = 0
    let appliedDy = 0
    if (job.value?.task_type === 'obb') {
      const candidate: [number, number, number, number] = [bx + dx, by + dy, bw, bh]
      if (fitsImage(candidate, copy.rotation, width, height)) {
        appliedDx = dx
        appliedDy = dy
      } else if (fitsImage([bx - dx, by - dy, bw, bh], copy.rotation, width, height)) {
        appliedDx = -dx
        appliedDy = -dy
      }
    } else {
      const nx = Math.min(Math.max(0, bx + dx), Math.max(0, width - bw))
      const ny = Math.min(Math.max(0, by + dy), Math.max(0, height - bh))
      appliedDx = nx - bx
      appliedDy = ny - by
      // 若坐标恰好紧贴右下角，尝试向左上方微移以便可见区分
      if (appliedDx === 0 && appliedDy === 0 && bx >= dx && by >= dy) {
        appliedDx = -dx
        appliedDy = -dy
      }
    }
    copy.bbox = [bx + appliedDx, by + appliedDy, bw, bh]
    if (copy.keypoints.length) {
      const shiftedKps = copy.keypoints.map(([kx, ky, kv]): [number, number, number] =>
        kv ? [kx + appliedDx, ky + appliedDy, kv] : [0, 0, 0],
      )
      if (shiftedKps.every(([kx, ky, kv]) => !kv || (kx >= 0 && kx <= width && ky >= 0 && ky <= height))) {
        copy.keypoints = shiftedKps
      }
    }
    return copy
  }
  const allRings = [...copy.polygons, ...(copy.holes ?? [])]
  if (allRings.length) {
    let minX = Infinity
    let minY = Infinity
    let maxX = -Infinity
    let maxY = -Infinity
    for (const ring of allRings) {
      for (let i = 0; i + 1 < ring.length; i += 2) {
        minX = Math.min(minX, ring[i])
        minY = Math.min(minY, ring[i + 1])
        maxX = Math.max(maxX, ring[i])
        maxY = Math.max(maxY, ring[i + 1])
      }
    }
    let appliedDx = Number.isFinite(maxX) && maxX + dx <= width
      ? dx
      : Number.isFinite(minX) && minX - dx >= 0
        ? -dx
        : Math.max(-minX, Math.min(dx, width - maxX))
    let appliedDy = Number.isFinite(maxY) && maxY + dy <= height
      ? dy
      : Number.isFinite(minY) && minY - dy >= 0
        ? -dy
        : Math.max(-minY, Math.min(dy, height - maxY))
    if (!Number.isFinite(appliedDx)) appliedDx = 0
    if (!Number.isFinite(appliedDy)) appliedDy = 0
    const shiftPolyList = (list: number[][]) =>
      list.map(ring =>
        ring.map((val, idx) => roundCoord(idx % 2 === 0 ? val + appliedDx : val + appliedDy)),
      )
    if (copy.polygons.length) {
      copy.polygons = shiftPolyList(copy.polygons)
    }
    if (copy.holes?.length) {
      copy.holes = shiftPolyList(copy.holes)
    }
  } else if (copy.rle) {
    return shiftInstanceRle(copy, width, height, dx, dy)
  }
  return copy
}

function duplicateSelected() {
  if (!draft.value || !sample.value || !job.value || readOnly.value) return
  if (['classification', 'semantic-segmentation'].includes(job.value.task_type)) return
  const targetIds = selectedIds.value.length > 0
    ? selectedIds.value
    : selected.value
      ? [selected.value]
      : []
  if (!targetIds.length) return
  const unlockedIds = targetIds.filter(id => !lockedIds.value.includes(id))
  if (!unlockedIds.length) {
    feedback.warning(text('选中对象已锁定，请先解锁后再复制', 'Selected object is locked'))
    return
  }
  const sources = draft.value.objects.filter(o => unlockedIds.includes(o.id))
  if (!sources.length) return
  const next = clone(draft.value)
  next.disposition = 'normal'
  next.reason = ''
  const clones = sources.map(item => shiftObjectCopy(item, sample.value!.width, sample.value!.height))
  next.objects.push(...clones)
  edit(next)
  const newIds = clones.map(c => c.id)
  selectedIds.value = newIds
  selected.value = newIds[newIds.length - 1] ?? null
}

function batchChangeClass(categoryId: number) {
  if (!draft.value || readOnly.value || !selectedIds.value.length) return
  const unlocked = new Set(selectedIds.value.filter(id => !lockedIds.value.includes(id)))
  if (!unlocked.size) {
    feedback.warning(text('所选对象均已锁定，请先解锁', 'All selected objects are locked'))
    return
  }
  const next = clone(draft.value)
  for (const item of next.objects) {
    if (unlocked.has(item.id)) item.category_id = categoryId
  }
  edit(next)
  if (unlocked.size < selectedIds.value.length) {
    feedback.warning(text('已跳过锁定对象，仅更新未锁定对象', 'Skipped locked objects'))
  }
}

function batchDelete() {
  if (!draft.value || readOnly.value || !selectedIds.value.length) return
  const lockedCount = selectedIds.value.filter(id => lockedIds.value.includes(id)).length
  const deletable = new Set(selectedIds.value.filter(id => !lockedIds.value.includes(id)))
  if (!deletable.size) {
    feedback.warning(text('所选对象均已锁定，无法删除', 'All selected objects are locked'))
    return
  }
  const next = clone(draft.value)
  next.objects = next.objects.filter(o => !deletable.has(o.id))
  edit(next)
  hiddenIds.value = hiddenIds.value.filter(entry => !deletable.has(entry))
  selectedIds.value = selectedIds.value.filter(entry => !deletable.has(entry))
  selected.value = selectedIds.value[selectedIds.value.length - 1] ?? null
  if (lockedCount > 0) {
    feedback.warning(text('已跳过锁定对象，仅删除未锁定对象', 'Skipped locked objects'))
  }
}

function remove(id: string | null = selected.value) {
  if (!draft.value || !id) return
  if (lockedIds.value.includes(id)) {
    feedback.warning(text('对象已锁定，解锁后才可删除', 'Unlock this object before deleting'))
    return
  }
  edit({ ...clone(draft.value), objects: draft.value.objects.filter(o => o.id !== id) })
  if (selected.value === id) selected.value = null
  selectedIds.value = selectedIds.value.filter(entry => entry !== id)
  hiddenIds.value = hiddenIds.value.filter(entry => entry !== id)
}

function toggleHidden(id: string) {
  if (hiddenIds.value.includes(id)) hiddenIds.value = hiddenIds.value.filter(entry => entry !== id)
  else hiddenIds.value = [...hiddenIds.value, id]
}

function changeClass(value: number) {
  if (!draft.value || (selected.value && lockedIds.value.includes(selected.value))) return
  const next = clone(draft.value)
  const object = next.objects.find(o => o.id === selected.value)
  if (object) object.category_id = value
  edit(next)
}

function classify(value: number) {
  if (!draft.value) return
  edit({
    ...clone(draft.value),
    disposition: 'normal',
    reason: '',
    objects: [
      {
        id: draft.value.objects[0]?.id || crypto.randomUUID(),
        category_id: value,
        bbox: null,
        polygons: [],
        rle: null,
        keypoints: [],
        rotation: 0,
      },
    ],
  })
}

function clearClassification() {
  if (!draft.value?.objects.length) return
  edit({ ...draft.value, disposition: 'normal', reason: '', objects: [] })
}

function changeVertex(address: InstanceVertex, axis: 0 | 1, value: number) {
  if (job.value?.task_type === 'anomaly') anomalyCanvas.value?.changeVertex(address, axis, value)
  else instanceCanvas.value?.changeVertex(address, axis, value)
}

function changeBox(index: number, value: number) {
  if (!draft.value || !sample.value || !currentObject.value?.bbox || readOnly.value || lockedIds.value.includes(currentObject.value.id) || !Number.isFinite(value)) return
  const next = clone(draft.value)
  const object = next.objects.find(o => o.id === selected.value)!
  const box = object.bbox!
  if (job.value?.task_type === 'obb') {
    if (index === 0 || index === 1) box[index] = value - box[index + 2]! / 2
    else {
      box[index - 2] = box[index - 2]! + (box[index]! - value) / 2
      box[index] = value
    }
  } else box[index] = value
  if (!fitsImage(object.bbox!, object.rotation, sample.value.width, sample.value.height)) {
    error.value = text('框坐标必须位于原图范围内。', 'Box coordinates must be within the original image.')
    return
  }
  error.value = ''
  edit(next)
}

function changeAngle(value: number) {
  if (!draft.value || !sample.value || !currentObject.value?.bbox || readOnly.value || lockedIds.value.includes(currentObject.value.id) || !Number.isFinite(value)) return
  const angle = (((value % 360) + 540) % 360) - 180
  if (!fitsImage(currentObject.value.bbox, angle, sample.value.width, sample.value.height)) {
    error.value = text('旋转后的顶点超出原图。', 'Rotated corners exceed the image bounds.')
    return
  }
  const next = clone(draft.value)
  next.objects.find(o => o.id === selected.value)!.rotation = angle
  error.value = ''
  edit(next)
}

watch([selected, () => sample.value?.id, poseMode], () => {
  preferPointIndex.value = false
  const firstMissing = currentObject.value?.keypoints.findIndex(point => point[2] === 0) ?? -1
  pointIndex.value = poseMode.value === 'sequential' && firstMissing >= 0 ? firstMissing : 0
})

function handlePointPlaced(placedIdx: number) {
  preferPointIndex.value = false
  const points = currentObject.value?.keypoints ?? []
  const nextMissing = points.findIndex((point, index) => index > placedIdx && point[2] === 0)
  pointIndex.value = poseMode.value === 'sequential' && nextMissing >= 0 ? nextMissing : placedIdx
}

function placePoint(index: number) {
  pointIndex.value = index
  preferPointIndex.value = true
  tool.value = 'point'
}

function setVisibility(index: number, value: number) {
  if (!draft.value || !currentObject.value || readOnly.value || lockedIds.value.includes(currentObject.value.id)) return
  const next = clone(draft.value)
  const point = next.objects.find(o => o.id === selected.value)?.keypoints[index]
  if (!point || (value !== 0 && !point[2]) || ![0, 1, 2].includes(value)) return
  point[2] = value
  if (value === 0) {
    point[0] = 0
    point[1] = 0
  }
  edit(next)
}

function skip() {
  if (!draft.value || !skipReason.value.trim()) return
  edit({ ...clone(draft.value), disposition: 'skipped', reason: skipReason.value.trim() })
  skipOpen.value = false
}

function unskip() {
  if (draft.value) edit({ ...clone(draft.value), disposition: 'normal', reason: '' })
}

async function openSampleRoute(sampleId: string) {
  if (!job.value) return
  const query = { ...route.query, object: undefined, sample: undefined, status: queueFilter.value || undefined }
  await router.push({
    path: `/annotations/${encodeURIComponent(job.value.id)}/editor/${encodeURIComponent(sampleId)}`,
    query,
  })
}

async function navigate(direction: number) {
  if (!job.value || !sample.value) return
  const filter = queueFilter.value
  try {
    if (filter) {
      const currentIdx = samples.value.findIndex(item => item.id === sample.value!.id)
      if (currentIdx === -1) {
        if (!samples.value.length) return
        const target = direction >= 0 ? samples.value[0] : samples.value[samples.value.length - 1]
        if (target) await openSampleRoute(target.id)
        return
      }
      const targetFilteredIdx = queueOffset.value + currentIdx + direction
      if (targetFilteredIdx < 0 || targetFilteredIdx >= total.value) return
      const localIdx = currentIdx + direction
      if (localIdx >= 0 && localIdx < samples.value.length) {
        const next = samples.value[localIdx]
        if (next) await openSampleRoute(next.id)
        return
      }
      const targetOffset = Math.floor(targetFilteredIdx / 40) * 40
      const page = await api.listSamples(job.value.id, filter, targetOffset)
      samples.value = page.items
      total.value = page.total
      queueOffset.value = targetOffset
      const next = page.items[targetFilteredIdx - targetOffset]
      if (next) await openSampleRoute(next.id)
      return
    }
    const ordinal = sample.value.ordinal + direction
    if (ordinal < 0 || ordinal >= total.value) return
    const next = (await api.listSamples(job.value.id, '', ordinal)).items[0]
    if (next) await openSampleRoute(next.id)
  } catch (e) {
    error.value = (e as Error).message
  }
}

function openQueueSample(sampleId: string) {
  void openSampleRoute(sampleId)
}

async function useServerCopy() {
  try {
    await removeRecovery(cacheKey.value)
    localCopy.value = null
    conflict.value = false
    await load()
  } catch {
    recoveryWarning.value = text('本地副本清理失败，副本仍保留。', 'Local copy cleanup failed; the copy is retained.')
  }
}

async function compareConflict() {
  if (!job.value || !sample.value || !draft.value) return
  clearTimeout(timer)
  const ticket = epoch
  const copy = {
    draft: clone(draft.value),
    base: JSON.parse(savedJson.value) as api.Draft,
    revision: sample.value.revision,
    rulesRevision: job.value.rules_revision,
  }
  try {
    const [server, currentJob] = await Promise.all([
      api.getSample(job.value.id, sample.value.id),
      api.getJob(job.value.id),
    ])
    if (ticket !== epoch) return
    localCopy.value = copy
    mergeServer.value = server
    mergeJob.value = currentJob
    mergeOpen.value = true
  } catch (e) {
    if (ticket === epoch) error.value = (e as Error).message
  }
}

function resolveConflict(value: api.Draft) {
  if (!sample.value) return
  if (mergeServer.value) sample.value = mergeServer.value
  if (mergeJob.value) job.value = mergeJob.value
  savedJson.value = JSON.stringify(sample.value.draft)
  draft.value = clone(sample.value.draft)
  conflict.value = false
  mergeOpen.value = false
  localCopy.value = null
  error.value = ''
  undoStack.value = []
  redoStack.value = []
  edit(value)
}

function key(event: KeyboardEvent) {
  const target = event.target as HTMLElement
  if (event.defaultPrevented || target.matches('input,textarea,select,[contenteditable=true]') || target.closest('[role="dialog"][aria-modal="true"]')) return
  if (event.ctrlKey || event.metaKey) {
    if (event.key.toLowerCase() === 's') {
      event.preventDefault()
      void save()
      return
    }
    if (event.key.toLowerCase() === 'z' && !readOnly.value) {
      event.preventDefault()
      event.shiftKey ? redo() : undo()
      return
    }
    if (event.key.toLowerCase() === 'y' && !readOnly.value) {
      event.preventDefault()
      redo()
      return
    }
    if (event.key.toLowerCase() === 'd' && !readOnly.value) {
      event.preventDefault()
      duplicateSelected()
      return
    }
    return
  }
  if (event.key === 'Delete' && !readOnly.value) {
    if (job.value?.task_type === 'classification') clearClassification()
    else if (selectedIds.value.length > 1) batchDelete()
    else remove()
    return
  }
  if (event.key === 'Enter' && previewObjects.value.length > 0 && !readOnly.value) {
    event.preventDefault()
    acceptAssistPreview()
    return
  }
  if (event.key === 'Escape' && (previewObjects.value.length > 0 || assistPoints.value.length > 0 || assistBox.value !== null)) {
    event.preventDefault()
    cancelAssistPreview()
    return
  }
  if (event.key === 'ArrowLeft') {
    event.preventDefault()
    void navigate(-1)
    return
  }
  if (event.key === 'ArrowRight') {
    event.preventDefault()
    void navigate(1)
    return
  }
  if (event.code === 'Space') {
    if (autoMode.value) return
    if (target.closest('button,[role="button"],[role="tab"],a')) return
    event.preventDefault()
    if (job.value?.task_type === 'anomaly') {
      anomalyCanvas.value?.startTempPan()
      return
    }
    if (tool.value !== 'pan') {
      toolBeforeSpace = tool.value
      tool.value = 'pan'
    }
    return
  }
  const lower = event.key.toLowerCase()
  if (job.value?.task_type === 'anomaly' && !event.altKey && !autoMode.value) {
    if (lower === 'x') {
      showCrosshair.value = !showCrosshair.value
      return
    }
    if (lower === 'h') {
      showCanvasAnnotations.value = !showCanvasAnnotations.value
      return
    }
    if (lower === 'v') {
      anomalyCanvas.value?.setTool('select')
      return
    }
    if (!readOnly.value) {
      if (lower === 'b') { anomalyCanvas.value?.setTool('brush'); return }
      if (lower === 'e') { anomalyCanvas.value?.setTool('erase'); return }
      if (lower === 'l') { anomalyCanvas.value?.setTool('lasso'); return }
      if (lower === 'p') { anomalyCanvas.value?.setTool('polygon'); return }
      if (event.key === '[') { anomalyCanvas.value?.adjustBrushDiameter(-4); return }
      if (event.key === ']') { anomalyCanvas.value?.adjustBrushDiameter(4); return }
      if (/^[1-9]$/.test(event.key)) {
        const matched =
          enabledCategories.value.find(c => c.shortcut === event.key) ??
          enabledCategories.value[Number(event.key) - 1]
        if (matched) {
          category.value = matched.id
          anomalyCanvas.value?.setCategory(matched.id)
        }
        return
      }
    }
  }
  if (!event.altKey && job.value?.task_type === 'classification' && !readOnly.value) {
    const numericIndex = /^[1-9]$/.test(lower) ? Number(lower) - 1 : -1
    const matched = enabledCategories.value.find(c => c.shortcut?.trim().toLowerCase() === lower) ?? enabledCategories.value[numericIndex]
    if (matched) {
      event.preventDefault()
      category.value = matched.id
      classify(matched.id)
      return
    }
  }
  if (lower === 'x' && !event.ctrlKey && !event.metaKey && !event.altKey) {
    showCrosshair.value = !showCrosshair.value
    return
  }
  if (lower === 'v' && job.value?.task_type !== 'classification') tool.value = 'select'
  else if (lower === 'b' && !readOnly.value && job.value && ['detection', 'obb', 'pose'].includes(job.value.task_type)) {
    tool.value = 'box'
  } else if (lower === 'p' && !readOnly.value && job.value?.task_type === 'pose' && selected.value) {
    tool.value = 'point'
  } else if (/^[1-9]$/.test(event.key) && job.value && !readOnly.value) {
    const matched =
      enabledCategories.value.find(c => c.shortcut === event.key) ??
      enabledCategories.value[Number(event.key) - 1]
    if (matched) {
      category.value = matched.id
    }
  }
}

function keyUp(event: KeyboardEvent) {
  if (event.code === 'Space') {
    if (autoMode.value) return
    if (job.value?.task_type === 'anomaly') {
      anomalyCanvas.value?.endTempPan()
      return
    }
    if (toolBeforeSpace) {
      tool.value = toolBeforeSpace
      toolBeforeSpace = null
    }
  }
}

const currentCategoryObj = computed(() =>
  enabledCategories.value.find(c => c.id === category.value),
)
</script>

<template>
  <section class="annotation-page annotation-editor" @keydown="key" @keyup="keyUp">
    <header class="ann-editor-topbar">
      <div class="ann-editor-topbar__left">
        <Button class="ann-editor-back" size="sm" variant="secondary" @click="router.push(job ? '/annotations/' + encodeURIComponent(job.id) : '/annotations')">
          <ArrowLeft :size="15" />
          {{ text('返回', 'Back') }}
        </Button>
        <strong class="ann-editor-title" :title="job?.name">{{ job?.name }}</strong>
        <span v-if="job" class="ann-type-pill" :title="typeName(job.task_type)">
          <span>{{ typeName(job.task_type) }}</span>
        </span>
        <span class="ann-status-pill" :class="statusIndicator.tone" :title="statusIndicator.label" role="status">
          <i class="ann-dot" />
          <span>{{ statusIndicator.label }}</span>
        </span>
      </div>

      <div class="ann-editor-topbar__mode">
        <SegmentedButtonGroup
          v-if="job && !readOnly"
          :model-value="currentMode"
          :label="text('标注模式切换', 'Annotation mode')"
          :options="[
            { value: 'manual', label: text('手动标注', 'Manual') },
            { value: 'interactive', label: text('交互式标注', 'Interactive'), disabled: !canUseInteractive },
            { value: 'auto', label: text('自动标注', 'Automatic'), disabled: !showAssistTab || !canRunAnnotation },
          ]"
          @update:model-value="switchEditorMode($event as 'manual' | 'interactive' | 'auto')"
        />
      </div>

      <div class="ann-editor-topbar__right">
        <EditorShortcutHelp v-if="job" :task-type="job.task_type" :read-only="readOnly" :interactive="currentMode === 'interactive'" />
        <template v-if="!readOnly">
          <Button
            size="sm"
            variant="secondary"
            icon-only
            :disabled="!undoStack.length || saving || semanticBusy"
            :aria-label="text('撤销', 'Undo')"
            :title="text('撤销 (Ctrl+Z)', 'Undo')"
            @click="undo"
          >
            <Undo2 :size="15" />
          </Button>
          <Button
            size="sm"
            variant="secondary"
            icon-only
            :disabled="!redoStack.length || saving || semanticBusy"
            :aria-label="text('重做', 'Redo')"
            :title="text('重做 (Ctrl+Shift+Z)', 'Redo')"
            @click="redo"
          >
            <Redo2 :size="15" />
          </Button>
          <Button
            size="sm"
            variant="primary"
            :disabled="!dirty || saving || conflict || semanticBusy"
            @click="save"
          >
            <Save :size="15" />
            {{ text('保存', 'Save') }}
          </Button>
        </template>
      </div>
    </header>

    <div v-if="recoveryWarning" class="annotation-error" role="alert">{{ recoveryWarning }}</div>
    <div v-if="localCopy && !mergeOpen" class="ann-context-bar" role="status">
      <span>{{ text('保留了未保存的本地恢复副本', 'An unsaved local copy is retained') }}</span>
      <Button size="sm" variant="primary" @click="mergeOpen = true">{{ text('核对差异', 'Compare changes') }}</Button>
    </div>
    <div v-if="error" class="annotation-error" role="alert">
      <span>{{ error }}</span>
      <Button v-if="!conflict" size="sm" @click="save">{{ text('重试保存', 'Retry save') }}</Button>
      <Button v-else size="sm" variant="primary" @click="compareConflict">{{ text('核对修订冲突', 'Compare revisions') }}</Button>
    </div>

    <div
      v-if="job && sample && draft"
      class="ann-editor-workspace"
      :class="{ 'is-auto': autoMode }"
    >
      <div v-if="autoMode" class="ann-auto-settings">
        <AutoAnnotationPanel :key="scopeKey" :job="job" :selected-samples="scopeIds" :selected-only="selectedScope"
          :can-run="canRunAnnotation" :can-write="!readOnly" @preview="showBatchPreview" @changed="reloadAfterBatch" @writes="refreshBatchSamples()" />
      </div>
      <EditorSampleQueue v-else
        :job="job"
        :samples="samples"
        :current-sample-id="sample.id"
        :total="total"
        :status-filter="queueFilter"
        @update:status-filter="queueFilter = $event"
        @select-sample="openQueueSample"
      />

      <section
        class="ann-editor-center"
        :class="{ 'is-semantic': ['segmentation', 'semantic-segmentation', 'anomaly'].includes(job.task_type) }"
      >
        <div
          v-if="!['segmentation', 'semantic-segmentation', 'anomaly'].includes(job.task_type)"
          class="ann-context-bar ann-editor-context"
        >
          <strong>
            {{
              tool === 'select'
                ? text('选择', 'Select')
                : tool === 'box'
                  ? (job.task_type === 'obb' ? text('旋转框', 'OBB box') : text('矩形框', 'Rectangle'))
                  : tool === 'point'
                    ? text('关键点', 'Keypoint')
                    : text('抓手平移', 'Pan')
            }}
          </strong>
          <template v-if="job.task_type !== 'classification'">
            <span class="ann-ctx-sep" aria-hidden="true" />
            <span class="annotation-muted">{{ text('类别', 'Class') }}</span>
            <Select
              v-model="category"
              class="ann-editor-class"
              floating
              :disabled="readOnly"
              :aria-label="text('绘制类别', 'Drawing class')"
              :options="enabledCategories.map((c, idx) => ({ value: c.id, label: c.shortcut || idx < 9 ? `${c.name} (${c.shortcut || idx + 1})` : c.name }))"
            >
              <template #value="{ option }">
                <span style="display: inline-flex; align-items: center; gap: 6px">
                  <i class="ann-color-dot" :style="{ background: currentCategoryObj?.color || '#3385ff' }" />
                  <span>{{ option?.label }}</span>
                </span>
              </template>
            </Select>
          </template>
          <template v-if="job.task_type === 'pose'">
            <span class="ann-ctx-sep" aria-hidden="true" />
            <SegmentedButtonGroup
              v-model="poseMode"
              :label="text('关键点模式', 'Keypoint mode')"
              :options="[
                { value: 'sequential', label: text('按序放置', 'Sequential') },
                { value: 'free', label: text('自由放置', 'Free') },
              ]"
            />
            <label style="display: inline-flex; align-items: center; gap: 5px; font-size: 12px; cursor: pointer">
              <input v-model="showSkeleton" type="checkbox" />
              <span>{{ text('显示骨架', 'Show skeleton') }}</span>
            </label>
          </template>
        </div>

        <div class="ann-canvas-caption">
          <div class="ann-canvas-caption__file">
            <strong :title="sample.file_name">{{ sample.file_name }}</strong>
            <span>{{ sample.width }} × {{ sample.height }}</span>
          </div>
          <div class="ann-canvas-caption__actions">
            <template v-if="!autoMode">
              <Button size="sm" variant="secondary" icon-only
                :title="text('缩小', 'Zoom out')" :aria-label="text('缩小', 'Zoom out')" @click="activeCanvas?.zoomOut()">
                <ZoomOut :size="14" />
              </Button>
              <span class="ann-zoom-readout">{{ Math.round(scale * 100) }}%</span>
              <Button size="sm" variant="secondary" icon-only
                :title="text('放大', 'Zoom in')" :aria-label="text('放大', 'Zoom in')" @click="activeCanvas?.zoomIn()">
                <ZoomIn :size="14" />
              </Button>
            </template>
            <Button v-if="job.task_type === 'semantic-segmentation'" size="sm" variant="secondary" icon-only
              :aria-label="text('显示掩膜', 'Show mask')" :aria-pressed="semanticCanvas?.maskVisible ?? true" @click="semanticCanvas?.toggleMaskVisibility()">
              <component :is="semanticCanvas?.maskVisible ? Eye : EyeOff" :size="15" />
            </Button>
            <Button v-else size="sm" icon-only variant="secondary"
              :title="text('显示标注', 'Show annotations')" :aria-label="text('显示标注', 'Show annotations')"
              :aria-pressed="showCanvasAnnotations" @click="showCanvasAnnotations = !showCanvasAnnotations">
              <component :is="showCanvasAnnotations ? Eye : EyeOff" :size="15" />
            </Button>
            <Button icon-only size="sm" variant="secondary" :aria-label="text('适应视图', 'Fit view')" :title="text('适应视图', 'Fit view')" @click="activeCanvas?.fit()">
              <Maximize :size="15" />
            </Button>
            <Button v-if="!autoMode" class="ann-zoom-original" size="sm" variant="secondary"
              :title="text('原始尺寸', 'Original size')" @click="activeCanvas?.zoom100()">
              1:1
            </Button>
          </div>
        </div>
        <div class="ann-canvas-stage">
          <EditorToolRail
            v-if="!['segmentation', 'semantic-segmentation', 'anomaly'].includes(job.task_type)"
            :task-type="job.task_type"
            :tool="tool"
            :readonly="readOnly"
            :has-selection="!!selected || selectedIds.length > 0"
            :show-crosshair="showCrosshair"
            :can-duplicate="!['classification', 'semantic-segmentation'].includes(job.task_type) && (!!selected || selectedIds.length > 0)"
            :assist-supported="interactiveSupported"
            :assist-active="assistMode !== 'off'"
            @update:tool="tool = $event"
            @toggle-crosshair="showCrosshair = !showCrosshair"
            @duplicate-selected="duplicateSelected()"
            @toggle-assist="toggleAssistMode"
            @zoom-in="activeCanvas?.zoomIn()"
            @zoom-out="activeCanvas?.zoomOut()"
            @fit="activeCanvas?.fit()"
            @delete-selected="selectedIds.length > 1 ? batchDelete() : remove()"
          />

          <div class="ann-canvas-host">
            <SemanticMaskTools
              v-if="job.task_type === 'semantic-segmentation'"
              :key="job.id + '/' + sample.id"
              ref="semanticCanvas"
              :job="job.id"
              :sample="sample"
              :draft="draft"
              :categories="job.rules.categories"
              :readonly="readOnly"
              :saving="saving || conflict"
              :layer-panel="rightPanel?.semanticLayers"
              @change="edit"
              @scale="scale = $event"
              @busy="semanticBusy = $event"
              @ready="semanticReady = $event"
            />
            <AnomalyTools
              v-else-if="job.task_type === 'anomaly'"
              v-model:vertex="vertex"
              ref="anomalyCanvas"
              :job="job.id"
              :sample="sample"
              :draft="draft"
              :categories="job.rules.categories"
              :selected="selected"
              :hidden-ids="canvasHiddenIds"
              :locked-ids="lockedIds"
              :show-crosshair="showCrosshair"
              :readonly="readOnly"
              :required="job.rules.anomaly_region_required ?? false"
              @change="edit"
              @select="selectSingleObject"
              @scale="scale = $event"
              @toggle-crosshair="showCrosshair = !showCrosshair"
              @duplicate-selected="duplicateSelected()"
              @delete-selected="remove()"
            />
            <InstanceSegmentationTools v-model:vertex="vertex"
              v-else-if="job.task_type === 'segmentation'"
              ref="instanceCanvas"
              :job="job.id"
              :sample="sample"
              :draft="draft"
              :categories="job.rules.categories"
              :readonly="readOnly"
              :selected="selected"
              :hidden-ids="canvasHiddenIds"
              :locked-ids="lockedIds"
              :show-crosshair="showCrosshair"
              :assist-mode="assistMode"
              :assist-points="assistPoints"
              :assist-box="assistBox"
              :preview-objects="canvasCandidates"
              @change="edit"
              @scale="scale = $event"
              @select="selectSingleObject"
              @toggle-crosshair="showCrosshair = !showCrosshair"
              @duplicate-selected="duplicateSelected()"
              @assist-point="handleAssistPoint"
              @assist-box="handleAssistBox"
            />
            <AnnotationCanvas
              v-else
              ref="canvas"
              :job="job.id"
              :sample="sample"
              :draft="draft"
              :categories="job.rules.categories"
              :category="category"
              :oriented="job.task_type === 'obb'"
              :point-names="job.task_type === 'pose' ? job.rules.keypoint_names : undefined"
              :skeleton="job.rules.skeleton"
              :focused-preview-id="focusedPrediction"
              :point-index="pointIndex"
              :prefer-point-index="preferPointIndex"
              :hidden-ids="canvasHiddenIds"
              :locked-ids="lockedIds"
              :selected-ids="selectedIds"
              :show-crosshair="showCrosshair"
              :show-skeleton="showSkeleton"
              :assist-mode="assistMode"
              :assist-points="assistPoints"
              :assist-box="assistBox"
              :preview-objects="canvasCandidates"
              :tool="tool"
              :readonly="readOnly"
              :selected="selected"
              @placed="handlePointPlaced"
              @select="selectSingleObject"
              @toggle-select="toggleSelectObject"
              @change="edit"
              @scale="scale = $event"
              @assist-point="handleAssistPoint"
              @assist-box="handleAssistBox"
            />
          </div>
        </div>

        <div v-if="autoMode" class="ann-filmstrip">
          <Button icon-only size="sm" variant="ghost" :disabled="!canGoPrev" :aria-label="text('上一张','Previous')" @click="navigate(-1)"><ChevronLeft :size="15" /></Button>
          <div ref="filmstripImages" class="ann-filmstrip__images">
            <button v-for="item in filmItems" :key="item.id"
              type="button" :title="item.file_name" :aria-label="item.file_name" :aria-pressed="item.id === sample.id" @click="openQueueSample(item.id)">
              <span class="ann-filmstrip__thumbnail">
                <AnnotationImage :job="job.id" :sample="item.id" :alt="item.file_name" :preview="item.preview" :categories="enabledCategories" :classification="job.task_type === 'classification'" />
              </span>
              <span class="ann-filmstrip__filename">{{ item.file_name }}</span>
              <span v-if="item.previewError" class="ann-preview-mark is-error" :title="item.previewError">!</span>
              <span v-else-if="item.sampled" class="ann-preview-mark" :title="text('已预览','Previewed')">✓</span>
              <span v-else-if="item.written" class="ann-preview-mark is-written" :title="text('已写入','Written')"><CheckCheck :size="12" /></span>
            </button>
          </div>
          <Button icon-only size="sm" variant="ghost" :disabled="!canGoNext" :aria-label="text('下一张','Next')" @click="navigate(1)"><ChevronRight :size="15" /></Button>
        </div>
        <footer v-else class="ann-editor-bottombar">
          <div class="ann-editor-bottombar__nav ann-row-actions">
            <Button size="sm" variant="secondary" :disabled="!canGoPrev" @click="navigate(-1)">
              <ChevronLeft :size="14" />
              {{ text('上一张', 'Previous') }}
            </Button>
            <span v-if="total" class="ann-nav-pill">
              {{ currentQueueIndex >= 0 ? `${currentQueueIndex + 1} / ${total}` : `- / ${total}` }}
            </span>
            <Button size="sm" variant="secondary" :disabled="!canGoNext" @click="navigate(1)">
              {{ text('下一张', 'Next') }}
              <ChevronRight :size="14" />
            </Button>
          </div>

          <div class="ann-editor-bottombar__meta ann-row-actions">
            <label
              v-if="!['classification', 'semantic-segmentation', 'anomaly'].includes(job.task_type)"
              class="ann-neg-toggle"
              :class="{ 'is-disabled': readOnly || draft.objects.length > 0 || draft.disposition === 'skipped' }"
              :title="text('无目标（空图）', 'Mark image as having no objects')"
            >
              <input
                type="checkbox"
                :checked="draft.disposition === 'negative'"
                :disabled="readOnly || draft.objects.length > 0 || draft.disposition === 'skipped'"
                @change="edit({ ...clone(draft), disposition: ($event.target as HTMLInputElement).checked ? 'negative' : 'normal' })"
              />
              <span>{{ text('无目标', 'Empty') }}</span>
            </label>
            <template v-if="!readOnly">
              <Button
                v-if="draft.disposition !== 'skipped'"
                size="sm"
                variant="secondary"
                :disabled="semanticBusy || (job.task_type === 'semantic-segmentation' && saving)"
                @click="skipReason = draft.reason; skipOpen = true"
              >
                <SkipForward :size="14" />
                {{ text('跳过样本', 'Skip sample') }}
              </Button>
              <Button
                v-else
                size="sm"
                variant="secondary"
                :disabled="semanticBusy || (job.task_type === 'semantic-segmentation' && saving)"
                @click="unskip"
              >
                <RotateCcw :size="14" />
                {{ text('取消跳过', 'Resume') }}
              </Button>
            </template>
          </div>
        </footer>
      </section>

      <AutoAnnotationResultPanel v-if="previewItem" :key="sample.id" :item="previewItem" :categories="job.rules.categories" :task="job.task_type"
        :point-names="job.rules.keypoint_names" :has-skeleton="!!job.rules.skeleton.length"
        v-model:selection="selectedPrediction" v-model:show-skeleton="showSkeleton" />
      <EditorRightPanel v-else ref="rightPanel" v-model:vertex="vertex"
        :job="job"
        :sample="sample"
        :draft="draft"
        :selected-id="selected"
        :hidden-ids="hiddenIds"
        :locked-ids="lockedIds"
        :selected-ids="selectedIds"
        :read-only="readOnly"
        :editor-mode="editorMode"
        :semantic-busy="semanticBusy"
        :saving="saving"
        :dirty="dirty"
        :conflict="conflict"
        :point-index="pointIndex"
        :show-assist-tab="showAssistTab"
        @select-object="selectSingleObject"
        @toggle-select-object="toggleSelectObject"
        @toggle-lock="toggleLock"
        @batch-change-class="batchChangeClass"
        @batch-delete="batchDelete"
        @clear-multi-select="clearMultiSelect"
        @toggle-hidden="toggleHidden"
        @delete-object="remove"
        @change-class="changeClass"
        @classify="classify"
        @clear-classification="clearClassification"
        @change-box="changeBox"
        @change-angle="changeAngle"
        @change-vertex="changeVertex"
        @split-mask-components="anomalyCanvas?.splitSelectedRegion()"
        @merge-same-class="anomalyCanvas?.mergeSameClassRegions()"
        @place-point="placePoint"
        @set-visibility="setVisibility"
      >
        <template #assist>
          <AnnotationAssistPanel
            :job="job"
            :sample="sample"
            :read-only="readOnly"
            :quick-sources="quickSources"
            :quick-busy="quickBusy"
            :interactive-supported="workflowAssistSupported"
            :locate-supported="workflowAssistSupported"
            :locate-ready="Boolean(locateSource?.ready)"
            :candidate-kind="candidateKind"
            :interactive-presets="interactivePresets"
            :importing-preset-id="importingPresetId"
            :assist-sources="assistSources"
            :selected-assist-runtime-id="selectedAssistRuntimeId"
            :assist-mode="assistMode"
            :assist-busy="assistBusy"
            :assist-error="assistError"
            :assist-points="assistPoints"
            :assist-box="assistBox"
            :preview-objects="previewObjects"
            :preview-scores="previewScores"
            :preview-warnings="previewWarnings"
            :can-run-auto-label="session.hasScopes(['annotations:run'])"
            :draft-object-count="draft?.objects.length ?? sample.draft.objects.length"
            :propagation-sources="propagationSources"
            :selected-propagation-runtime-id="selectedPropagationRuntimeId"
            :propagate-busy="propagateBusy"
            :propagate-error="propagateError"
            :propagate-result="propagateResult"
            @update:selected-assist-runtime-id="selectedAssistRuntimeId = $event"
            @update:selected-propagation-runtime-id="selectedPropagationRuntimeId = $event"
            @quick-predict="handleQuickPredict"
            @refresh-quick-sources="refreshQuickSources()"
            @refresh-assist-sources="refreshAssistSources()"
            @refresh-locate-sources="refreshLocateSources()"
            @start-assist="assistMode = $event"
            @stop-assist="resetAssistState(true)"
            @set-prompt-mode="resetAssistState(false); assistMode = $event"
            @clear-prompts="cancelAssistPreview()"
            @accept-preview="acceptAssistPreview()"
            @cancel-preview="cancelAssistPreview()"
            @change-method="resetAssistState(true)"
            @import-preset="handleImportPreset"
            @refresh-propagation-sources="refreshPropagationSources()"
            @propagate-keyframe="handlePropagateKeyframe($event)"
          >
            <template #locate>
              <Select
                v-if="locateSources.length" v-model="locateRuntime" floating :aria-label="text('文本定位运行实例', 'Text localization runtime')"
                :placeholder="text('选择运行实例', 'Choose a runtime')" :disabled="assistBusy"
                :options="locateSources.map(source => ({ value: source.workflow_runtime_id, label: source.ready ? source.name : `${source.name} (${text('未就绪', 'Not ready')})` }))"
              />
              <p v-else class="annotation-muted ann-locate-error" role="status">
                {{ locateSourcesError || text('暂无兼容的运行实例', 'No compatible runtime instances') }}
              </p>
              <div class="ann-locate-settings">
                <label class="ann-locate-field"><span>{{ text('提示词', 'Prompt') }}</span><input v-model="locateText" type="text" placeholder="hex nut" /></label>
                <div class="ann-locate-field">
                  <span>{{ text('映射到作业类别', 'Map to job class') }}</span>
                  <Select v-model="category" floating :aria-label="text('映射类别', 'Target class')" :options="enabledCategories.map(item => ({ value: item.id, label: item.name }))" />
                </div>
                <Button size="sm" :loading="assistBusy" :disabled="!locateReady || readOnly" @click="locate">
                  {{ job.task_type === 'segmentation'
                    ? (assistBusy ? text('分割中…', 'Segmenting…') : text('预览分割', 'Preview segmentation'))
                    : (assistBusy ? text('定位中…', 'Locating…') : text('运行定位', 'Locate')) }}
                </Button>
                <p v-if="assistError" class="annotation-muted ann-locate-error" role="status">{{ assistError }}</p>
              </div>
            </template>
          </AnnotationAssistPanel>
        </template>
      </EditorRightPanel>
    </div>

    <PageLoading v-else-if="loading" />
    <div v-else-if="!error" class="annotation-empty">{{ text('没有可显示的样本', 'No sample to display') }}</div>

    <ConfirmDialog
      v-if="skipOpen"
      :title="text('跳过样本', 'Skip sample')"
      :confirm-label="text('保存跳过原因', 'Save reason')"
      :cancel-label="text('取消', 'Cancel')"
      :confirm-disabled="!skipReason.trim()"
      confirm-variant="primary"
      @confirm="skip"
      @cancel="skipOpen = false"
    >
      <label class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('跳过原因', 'Reason') }}</span>
        <textarea v-model="skipReason" maxlength="2000" />
      </label>
    </ConfirmDialog>

    <ConfirmDialog
      v-if="leaveConfirmResolver"
      :title="text('离开此页', 'Leave this page')"
      :message="text('修改尚未同步到服务器。保存恢复副本后可离开，避免修改丢失。', 'Changes are not synced to the server yet. Save a recovery copy before leaving?')"
      :confirm-label="text('保存恢复副本后离开', 'Save recovery copy & leave')"
      :cancel-label="text('留在此页', 'Stay on page')"
      confirm-variant="primary"
      @cancel="confirmLeaveWithRecovery(false)"
      @confirm="confirmLeaveWithRecovery(true)"
    />

    <AnnotationConflictDialog
      v-if="mergeOpen && localCopy && sample && job"
      :base="localCopy.base ?? null"
      :local="localCopy.draft"
      :server="(mergeServer ?? sample).draft"
      :rules="(mergeJob ?? job).rules"
      :revision="(mergeServer ?? sample).revision"
      :local-rules-revision="localCopy.rulesRevision"
      :server-rules-revision="(mergeJob ?? job).rules_revision"
      @resolve="resolveConflict"
      @cancel="mergeOpen = false"
      @discard="useServerCopy"
    />
  </section>
</template>

<style scoped>
.annotation-editor {
  container: annotation-editor / inline-size;
  height: 100%;
  min-height: 0;
  gap: 10px;
}
.ann-editor-topbar {
  display: grid;
  grid-template-columns: minmax(0, 1fr) max-content minmax(0, 1fr);
  grid-template-areas: 'identity modes actions';
  align-items: center;
  flex: none;
  gap: 8px 12px;
  padding: 6px 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
}
.ann-editor-topbar__left,
.ann-editor-topbar__right {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.ann-editor-topbar__left { grid-area: identity; }
.ann-editor-topbar__right { grid-area: actions; justify-self: end; }
.ann-editor-topbar__mode { grid-area: modes; display: flex; justify-self: center; }
.ann-editor-topbar__left > .ann-editor-back,
.ann-editor-topbar__right > * { flex: none; }
.ann-editor-back { white-space: nowrap; }
.ann-editor-topbar__mode :deep(.ui-segment) { min-height: 32px; }
.ann-editor-topbar__left > .ann-type-pill,
.ann-editor-topbar__left > .ann-status-pill {
  flex: 0 0 auto;
  min-width: 0;
  max-inline-size: 32%;
}
.ann-editor-topbar__left > .ann-type-pill > span,
.ann-editor-topbar__left > .ann-status-pill > span,
.ann-editor-title {
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-editor-title {
  flex-shrink: 2;
  font-size: 14px;
  font-weight: 650;
  color: var(--am-text-strong);
}
.ann-editor-context {
  min-width: 0;
  flex-wrap: wrap;
}
.ann-editor-class {
  min-width: 90px;
  max-width: min(180px, 100%);
}
.ann-canvas-caption {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-width: 0;
  gap: 8px;
  padding: 4px 8px 4px 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  font-size: 12px;
}
.ann-canvas-caption__file,
.ann-canvas-caption__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.ann-canvas-caption__actions { flex: none; gap: 4px; margin-inline-start: auto; }
.ann-canvas-caption__file strong { min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.ann-canvas-caption__file span { flex: none; color: var(--am-text-muted); white-space: nowrap; font-variant-numeric: tabular-nums; }
.ann-zoom-readout {
  min-width: 44px;
  height: 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0 5px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  text-align: center;
  font-variant-numeric: tabular-nums;
  font-weight: 500;
}
.ann-zoom-original { padding-inline: 7px; white-space: nowrap; }
.ann-editor-workspace {
  --ann-editor-left: clamp(148px, 16cqi, 220px);
  --ann-editor-right: clamp(205px, 23cqi, 288px);
  display: grid;
  grid-template-columns: var(--ann-editor-left) minmax(0, 1fr) var(--ann-editor-right);
  grid-template-rows: minmax(0, 1fr);
  gap: 10px;
  flex: 1 1 0;
  min-width: 0;
  min-height: 0;
}
.ann-editor-workspace > * { min-width: 0; min-height: 0; }
.ann-editor-workspace.is-auto {
  --ann-editor-left: clamp(216px, 25cqi, 350px);
  --ann-editor-right: clamp(184px, 20cqi, 275px);
}
.ann-auto-settings {
  display: grid;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
}
.ann-editor-center {
  container: annotation-center / inline-size;
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr) auto;
  gap: 8px;
  min-height: 0;
  min-width: 0;
}
.ann-editor-center.is-semantic {
  grid-template-rows: auto minmax(0, 1fr) auto;
}
.ann-ctx-sep {
  width: 1px;
  height: 18px;
  background: var(--am-border);
}
.ann-canvas-stage {
  display: flex;
  gap: 8px;
  min-height: 0;
  min-width: 0;
}
.ann-canvas-host {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  display: grid;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  overflow: hidden;
  background: var(--am-page);
}
.is-semantic .ann-canvas-host {
  border: 0;
  background: transparent;
  overflow: visible;
}
.ann-editor-bottombar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 8px;
  padding: 5px 8px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  font-size: 12px;
}
.ann-editor-bottombar__nav,
.ann-editor-bottombar__meta {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  white-space: nowrap;
  max-width: 100%;
}
.ann-editor-bottombar :deep(.ui-button--sm:not(.ui-button--icon-only)) {
  padding-inline: 7px;
  white-space: nowrap;
}
.ann-nav-pill {
  padding: 2px 6px;
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  border: 1px solid var(--am-border);
  color: var(--am-text-muted);
  font-variant-numeric: tabular-nums;
}
.ann-neg-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  cursor: pointer;
}
.ann-neg-toggle.is-disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

@container annotation-editor (width < 960px) {
  .ann-editor-topbar__mode :deep(.ui-segment) { padding-inline: 10px; }
  .ann-editor-topbar__right,
  .ann-editor-topbar__left { gap: 5px; }
}
@container annotation-editor (width < 720px) {
  .ann-editor-topbar {
    grid-template-columns: minmax(0, 1fr) max-content;
    grid-template-areas: 'identity actions' 'modes modes';
  }
}

@container annotation-center (width < 510px) {
  .ann-editor-bottombar > * {
    flex: 0 1 auto;
  }
  .ann-editor-bottombar :deep(.ui-button--sm:not(.ui-button--icon-only)) { padding-inline: 4px; }
  .ann-canvas-caption__actions :deep(.ui-button--icon-only) { width: 28px; }
  .ann-zoom-readout { min-width: 38px; }
}

@container annotation-center (width < 310px) {
  .ann-canvas-caption { flex-wrap: wrap; }
}

@container annotation-editor (width < 630px) {
  .ann-editor-workspace {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto;
    grid-auto-rows: auto;
    overflow-y: auto;
  }
  .ann-editor-workspace > :first-child { max-height: 220px; }
  .ann-editor-center { min-height: 440px; }
}

@container annotation-editor (width < 440px) {
  .ann-editor-topbar__left .ann-type-pill {
    display: none;
  }
  .ann-editor-topbar__mode :deep(.ui-segment) { padding-inline: 5px; }
}

@container annotation-editor (width < 340px) {
  .ann-editor-topbar {
    grid-template-columns: minmax(0, 1fr);
    grid-template-areas: 'identity' 'modes' 'actions';
  }
}
</style>

<style scoped>
.ann-filmstrip {
  display: flex;
  gap: 6px;
  align-items: center;
  min-width: 0;
  padding: 6px;
  background: var(--am-surface);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
}
.ann-filmstrip__images {
  flex: 1;
  min-width: 0;
  display: flex;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
}
.ann-filmstrip__images::-webkit-scrollbar { display: none; }
.ann-preview-mark { position:absolute; bottom:2px; right:2px; padding:0 3px; border-radius:3px; background:var(--am-brand-primary); color:var(--am-surface); font-size:11px; }
.ann-filmstrip__images button { position:relative; flex:0 0 80px; display:grid; grid-template-rows:42px 17px; min-width:0; overflow:hidden; padding:2px; color:var(--am-text); border:1px solid var(--am-border); border-radius:4px; background:var(--am-surface); }
.ann-filmstrip__thumbnail { display:block; min-width:0; min-height:0; background:var(--am-page); }
.ann-filmstrip__filename { padding-inline:2px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font:inherit; font-size:12px; }
.ann-preview-mark.is-error { background:var(--am-danger-text); }
.ann-preview-mark.is-written { display:inline-flex; align-items:center; top:4px; bottom:auto; }
.ann-filmstrip__images button[aria-pressed=true] { border-color:var(--am-brand-primary); }
.ann-filmstrip__images :deep(.annotation-thumbnail) { width:100%; height:100%; }
.ann-filmstrip__images :deep(img) { width:100%;height:100%;object-fit:contain; }
</style>
<style scoped>
.ann-locate-error { margin: 0; overflow-wrap: anywhere; }
</style>
