<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Maximize,
  Redo2,
  Save,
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
import EditorSampleQueue from '../components/EditorSampleQueue.vue'
import EditorToolRail from '../components/EditorToolRail.vue'
import EditorRightPanel from '../components/EditorRightPanel.vue'
import AnnotationAssistPanel from '../components/AnnotationAssistPanel.vue'
import AnnotationHelp from '../components/AnnotationHelp.vue'
import AnnotationConflictDialog from '../components/AnnotationConflictDialog.vue'
import { fitsImage } from '../services/oriented-box'
import { lastSample } from '../services/last-sample'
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
const records = ref<{ id: string; action: string; actor: string; created_at: string; payload: Record<string, unknown> }[]>([])

const canvas = ref<InstanceType<typeof AnnotationCanvas> | null>(null)
const semanticCanvas = ref<InstanceType<typeof SemanticMaskTools> | null>(null)
const instanceCanvas = ref<InstanceType<typeof InstanceSegmentationTools> | null>(null)
const anomalyCanvas = ref<InstanceType<typeof AnomalyTools> | null>(null)
const activeCanvas = computed(() => semanticCanvas.value ?? instanceCanvas.value ?? anomalyCanvas.value ?? canvas.value)

const selected = ref<string | null>(null)
const selectedIds = ref<string[]>([])
const hiddenIds = ref<string[]>([])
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

const queueCollapsed = ref(false)
const queueFilter = ref('')
const queueOffset = ref(0)
const switchingSample = ref(false)
let loadedReviewMode: boolean | null = null
let loadedPrincipalId: string | undefined

const error = ref('')
const savedJson = ref('')
const saving = ref(false)
const conflict = ref(false)
const returnOpen = ref(false)
const returnReason = ref('')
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

const candidateGroups = ref<autoApi.SampleCandidateGroup[]>([])
const candidatesLoading = ref(false)
const deciding = ref(false)
const showPendingOnCanvas = ref(true)
const quickSources = ref<autoApi.AutoAnnotationSource[]>([])
const quickBusy = ref(false)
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

const reviewMode = computed(() => route.path.endsWith('/review'))
const readOnly = computed(() => reviewMode.value || !session.hasScopes(['annotations:write']) || localCopy.value !== null)
const showAssistTab = computed(
  () =>
    !reviewMode.value &&
    !!job.value &&
    ['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(job.value.task_type),
)
const interactiveSupported = computed(
  () =>
    !reviewMode.value &&
    !!job.value &&
    ['detection', 'segmentation'].includes(job.value.task_type),
)
const pendingCandidateCount = computed(() =>
  candidateGroups.value.reduce((acc, g) => acc + g.pending_count, 0),
)
const flatPendingCandidates = computed(() =>
  candidateGroups.value.flatMap(g => g.candidates),
)
const dirty = computed(() => !!draft.value && JSON.stringify(draft.value) !== savedJson.value)
const anomalyReady = computed(
  () =>
    job.value?.task_type !== 'anomaly' ||
    (!!draft.value &&
      draft.value.is_anomalous !== null &&
      (!draft.value.is_anomalous || !job.value.rules.anomaly_region_required || draft.value.objects.length > 0)),
)
const currentObject = computed(() => draft.value?.objects.find(o => o.id === selected.value))
const cacheKey = computed(
  () =>
    `amvision:annotation:${session.currentUser?.principal_id}:${job.value?.project_id}:${job.value?.id}:${sample.value?.id}:${sample.value?.image_digest}`,
)

let timer: ReturnType<typeof setTimeout> | undefined
let quickPollTimer: ReturnType<typeof setTimeout> | undefined
let assistAbortController: AbortController | null = null
let candidateAbortController: AbortController | null = null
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

const activeQueueFilter = computed(() => (reviewMode.value ? 'pending_review' : queueFilter.value))
const currentQueueIndex = computed(() => {
  if (!sample.value) return -1
  const idx = samples.value.findIndex(item => item.id === sample.value!.id)
  if (idx >= 0) return queueOffset.value + idx
  return activeQueueFilter.value ? -1 : sample.value.ordinal
})
const canGoPrev = computed(() => {
  if (reviewMode.value || semanticBusy.value || !sample.value) return false
  if (!samples.value.length && total.value === 0) return false
  if (activeQueueFilter.value && currentQueueIndex.value === -1) return samples.value.length > 0
  return currentQueueIndex.value > 0
})
const canGoNext = computed(() => {
  if (reviewMode.value || semanticBusy.value || !sample.value) return false
  if (!samples.value.length && total.value === 0) return false
  if (activeQueueFilter.value && currentQueueIndex.value === -1) return samples.value.length > 0
  return currentQueueIndex.value >= 0 && currentQueueIndex.value + 1 < total.value
})

function acknowledgeSample(value: api.AnnotationSample) {
  sample.value = value
  samples.value = samples.value.map(item => (item.id === value.id ? value : item))
}

async function loadQueue(jobData: api.AnnotationJob, statusKey: string, currentOrdinal = 0) {
  const offset = !reviewMode.value && !statusKey && currentOrdinal >= 40 ? Math.floor(currentOrdinal / 40) * 40 : 0
  const page = await api.listSamples(jobData.id, statusKey, offset)
  return { ...page, offset }
}

function resetAssistState(exitMode = true) {
  assistAbortController?.abort()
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

async function refreshSampleCandidates(ticket = epoch) {
  if (!job.value || !sample.value || reviewMode.value) return
  if (typeof autoApi.listSampleCandidates !== 'function') return
  candidateAbortController?.abort()
  const controller = new AbortController()
  candidateAbortController = controller
  candidatesLoading.value = true
  try {
    const res = await autoApi.listSampleCandidates(job.value.id, sample.value.id, controller.signal)
    if (controller.signal.aborted || ticket !== epoch) return
    candidateGroups.value = res.groups
  } catch {
    if (!controller.signal.aborted && ticket === epoch) candidateGroups.value = []
  } finally {
    if (!controller.signal.aborted && ticket === epoch) candidatesLoading.value = false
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
        `已生成 ${res.candidate_count} 条跨帧传播候选，可点击「逐帧审阅」批量确认`,
        `Generated ${res.candidate_count} propagated candidates across ${res.propagated_frames} frames`,
      ),
    )
  } catch (e) {
    propagateError.value = (e as Error).message
  } finally {
    propagateBusy.value = false
  }
}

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
  assistAbortController?.abort()
  const controller = new AbortController()
  assistAbortController = controller
  const ticket = epoch
  const reqSampleId = sample.value.id
  assistBusy.value = true
  assistError.value = ''
  try {
    const res = await autoApi.predictInteractiveAssist(
      job.value.id,
      sample.value.id,
      {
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
      },
      controller.signal,
    )
    if (controller.signal.aborted || ticket !== epoch || sample.value?.id !== reqSampleId) return
    previewObjects.value = res.objects
    previewScores.value = res.scores
    previewWarnings.value = res.warnings
  } catch (e) {
    if (controller.signal.aborted || ticket !== epoch || sample.value?.id !== reqSampleId) return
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
  edit(next)
  selected.value = added[added.length - 1]?.id ?? selected.value
  resetAssistState(false)
  feedback.success(text(`已将 ${added.length} 个辅助对象写入草稿`, `Added ${added.length} preview object(s) to draft`))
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
  const src = assistSources.value.find(item => item.workflow_runtime_id === selectedAssistRuntimeId.value)
  if (!src?.ready) {
    feedback.warning(text('请先在右侧 AI 辅助页选择运行中的交互辅助应用', 'Select a running interactive assist app in the AI Assist tab'))
    return
  }
  assistMode.value = 'point'
}

async function decideCandidate(runId: string, candidateIds: string[], action: 'accept' | 'reject') {
  if (!job.value || !sample.value || !candidateIds.length || readOnly.value) return
  const targetSample = {
    sample_id: sample.value.id,
    file_name: sample.value.file_name,
    width: sample.value.width,
    height: sample.value.height,
    draft: sample.value.draft,
    revision: sample.value.revision,
    state: 'succeeded',
    attempts: 1,
    error: null,
    elapsed_ms: null,
    candidates: [],
  }
  deciding.value = true
  try {
    await autoApi.decideCandidates(job.value.id, runId, targetSample as autoApi.AutoAnnotationSample, candidateIds, action)
    const updated = await api.getSample(job.value.id, sample.value.id)
    if (!dirty.value) {
      acknowledgeSample(updated)
      draft.value = clone(updated.draft)
      savedJson.value = JSON.stringify(updated.draft)
      undoStack.value = []
      redoStack.value = []
    }
    await refreshSampleCandidates()
    feedback.success(action === 'accept' ? text('已采纳候选写入草稿', 'Accepted candidates into draft') : text('已拒绝候选', 'Rejected candidates'))
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    deciding.value = false
  }
}

async function handleQuickPredict(deploymentInstanceId: string) {
  if (!job.value || !sample.value || readOnly.value) return
  const src = quickSources.value.find(item => item.deployment_instance_id === deploymentInstanceId)
  if (!src) return
  const labels = src.labels ?? []
  const enabledCats = job.value.rules.categories.filter(c => c.enabled)
  const fallbackCat = enabledCats[0]?.id ?? null
  const categoryMapping: Record<string, number | null> = {}
  labels.forEach((label, idx) => {
    const exact = enabledCats.find(c => c.name === label)
    categoryMapping[String(idx)] = exact ? exact.id : fallbackCat
  })
  quickBusy.value = true
  clearTimeout(quickPollTimer)
  try {
    const run = await autoApi.quickPredictSample(job.value.id, sample.value.id, {
      source_kind: 'deployment',
      deployment_instance_id: deploymentInstanceId,
      source_revision: src.revision,
      expected_draft_revision: sample.value.revision,
      expected_rules_revision: job.value.rules_revision,
      category_mapping: categoryMapping,
      score_threshold: 0.3,
    })
    const currentTicket = epoch
    const poll = async () => {
      if (!job.value || currentTicket !== epoch) {
        quickBusy.value = false
        return
      }
      try {
        const latest = await autoApi.getRun(job.value.id, run.id)
        if (['queued', 'running', 'paused', 'waiting'].includes(latest.state)) {
          quickPollTimer = setTimeout(() => void poll(), 900)
          return
        }
        quickBusy.value = false
        await refreshSampleCandidates(currentTicket)
      } catch {
        quickBusy.value = false
      }
    }
    void poll()
  } catch (e) {
    quickBusy.value = false
    error.value = (e as Error).message
  }
}

async function load() {
  resetAssistState(true)
  propagateError.value = ''
  propagateResult.value = null
  candidateAbortController?.abort()
  candidateGroups.value = []
  clearTimeout(quickPollTimer)
  quickBusy.value = false
  selected.value = null
  selectedIds.value = []
  hiddenIds.value = []
  lockedIds.value = []
  tool.value = reviewMode.value || job.value?.task_type === 'classification' ? 'pan' : 'select'
  clearTimeout(timer)
  const ticket = ++epoch
  const targetJobId = String(route.params.jobId)
  const sameJobSwitch = Boolean(
    job.value?.id === targetJobId &&
      sample.value &&
      draft.value &&
      loadedReviewMode === reviewMode.value &&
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
    loadedReviewMode = reviewMode.value
    loadedPrincipalId = session.currentUser?.principal_id
    if (!sameJobSwitch) {
      category.value = j.rules.categories.find(c => c.enabled)?.id ?? 0
      if (j.task_type === 'classification') tool.value = 'pan'
    }
    const queryStatus = typeof route.query.status === 'string' ? route.query.status : ''
    const initialFilter = reviewMode.value ? 'pending_review' : (queryStatus || queueFilter.value)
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
    if (!reviewMode.value) lastSample(session.currentUser?.principal_id, j.project_id, j.id, value.id)
    if (!reviewMode.value) {
      void refreshSampleCandidates(ticket)
      if (!sameJobSwitch) {
        void refreshAssistSources(ticket)
        void refreshQuickSources(ticket)
        void refreshPropagationSources(ticket)
      }
    }
    if (!reviewMode.value && !initialFilter && value.ordinal >= 40 && !samples.value.some(item => item.id === value.id)) {
      const targetOffset = Math.floor(value.ordinal / 40) * 40
      const nearby = await api.listSamples(j.id, '', targetOffset)
      if (ticket !== epoch) return
      samples.value = nearby.items
      total.value = nearby.total
      queueOffset.value = targetOffset
    } else if (
      !reviewMode.value &&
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
    if (reviewMode.value && typeof api.listRecords === 'function') {
      try {
        const recResult = await api.listRecords(j.id)
        if (ticket === epoch) records.value = recResult.items
      } catch {
        // 仅在记录可选加载失败时保留主体复核功能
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

watch(() => route.query.object, nextObj => {
  if (typeof nextObj === 'string' && nextObj && draft.value?.objects.some(o => o.id === nextObj)) {
    selectSingleObject(nextObj)
  }
})

watch(
  [() => route.params.jobId, () => route.params.sampleId, reviewMode, () => session.currentUser?.principal_id],
  () => void load(),
  { immediate: true },
)

watch(queueFilter, async nextFilter => {
  if (!job.value || reviewMode.value || loading.value) return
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

function edit(next: api.Draft) {
  if (readOnly.value || !draft.value) return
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
        const result = await api.saveDraft(j.id, s.id, sample.value.revision, j.rules_revision, content)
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
onBeforeRouteUpdate(() => guardLeave())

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
  clearTimeout(quickPollTimer)
  assistAbortController?.abort()
  candidateAbortController?.abort()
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
        ring.map((val, idx) => (idx % 2 === 0 ? val + appliedDx : val + appliedDy)),
      )
    if (copy.polygons.length) {
      copy.polygons = shiftPolyList(copy.polygons)
    }
    if (copy.holes?.length) {
      copy.holes = shiftPolyList(copy.holes)
    }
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

function changeBox(index: number, value: number) {
  if (!draft.value || !sample.value || !currentObject.value?.bbox || readOnly.value || lockedIds.value.includes(currentObject.value.id)) return
  const next = clone(draft.value)
  const object = next.objects.find(o => o.id === selected.value)!
  object.bbox![index] = value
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

watch([selected, () => sample.value?.id], () => {
  pointIndex.value = 0
})

function handlePointPlaced(placedIdx: number) {
  if (!job.value) return
  if (poseMode.value === 'sequential') {
    pointIndex.value = Math.min(placedIdx + 1, job.value.rules.keypoint_names.length - 1)
  }
}

function placePoint(index: number) {
  pointIndex.value = index
  tool.value = 'point'
}

function setVisibility(index: number, value: number) {
  if (!draft.value || !currentObject.value || readOnly.value || lockedIds.value.includes(currentObject.value.id)) return
  const next = clone(draft.value)
  const point = next.objects.find(o => o.id === selected.value)?.keypoints[index]
  if (!point) return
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
  if (reviewMode.value) {
    await router.push({ path: `/annotations/${job.value.id}/review`, query: { sample: sampleId } })
    return
  }
  const query = queueFilter.value ? { status: queueFilter.value } : undefined
  await router.push({
    path: `/annotations/${job.value.id}/samples/${encodeURIComponent(sampleId)}`,
    query,
  })
}

async function review(action: 'submit' | 'approve' | 'return', advanceFiltered = false) {
  if (!job.value || !sample.value || (!reviewMode.value && !(await save()))) return
  if (job.value.task_type === 'semantic-segmentation' && action !== 'return' && !semanticReady.value) return
  if (action !== 'return' && !anomalyReady.value) return
  const currentId = sample.value.id
  const currentIdx = samples.value.findIndex(item => item.id === currentId)
  try {
    acknowledgeSample(
      await api.reviewSample(
        job.value.id,
        sample.value.id,
        sample.value.revision,
        job.value.rules_revision,
        action,
        returnReason.value,
      ),
    )
    returnOpen.value = false
    if (action === 'submit') feedback.success(text('已提交复核', 'Submitted for review'))
    if (action === 'approve') feedback.success(text('已通过复核', 'Approved'))
    if (action === 'return') feedback.warning(text('已退回修改', 'Returned to draft'))
    if (reviewMode.value) {
      returnReason.value = ''
      await load()
    } else if (advanceFiltered && action === 'submit' && queueFilter.value && queueFilter.value !== 'pending_review') {
      const nextInWindow = currentIdx >= 0 ? samples.value[currentIdx + 1] : samples.value[0]
      if (nextInWindow && nextInWindow.id !== currentId) {
        await openSampleRoute(nextInWindow.id)
      } else {
        const refreshed = await api.listSamples(job.value.id, queueFilter.value, queueOffset.value)
        samples.value = refreshed.items
        total.value = refreshed.total
        const fallback =
          refreshed.items[Math.min(Math.max(0, currentIdx), Math.max(0, refreshed.items.length - 1))] ??
          refreshed.items[0]
        if (fallback && fallback.id !== currentId) {
          await openSampleRoute(fallback.id)
        }
      }
    }
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function navigate(direction: number) {
  if (!job.value || !sample.value || reviewMode.value) return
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
  if ((event.target as HTMLElement).matches('input,textarea,[contenteditable=true]')) return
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
    if (event.key === 'Enter') {
      if (reviewMode.value) {
        if (
          sample.value &&
          session.hasScopes(['annotations:review']) &&
          anomalyReady.value &&
          (job.value?.task_type !== 'semantic-segmentation' || semanticReady.value)
        ) {
          event.preventDefault()
          void review('approve')
        }
        return
      }
      if (
        !readOnly.value &&
        sample.value &&
        !saving.value &&
        !conflict.value &&
        !semanticBusy.value &&
        anomalyReady.value &&
        (job.value?.task_type !== 'semantic-segmentation' || (semanticReady.value && Boolean(draft.value?.semantic_mask?.valid_pixels))) &&
        draft.value?.disposition !== 'skipped' &&
        (['draft', 'returned'].includes(sample.value.status) || dirty.value)
      ) {
        event.preventDefault()
        void review('submit', true)
      }
      return
    }
  }
  if (event.key === 'Delete' && !readOnly.value) {
    if (selectedIds.value.length > 1) batchDelete()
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
  if (event.key === '[') {
    queueCollapsed.value = !queueCollapsed.value
    return
  }
  if (event.key === 'ArrowLeft' && !reviewMode.value) {
    event.preventDefault()
    void navigate(-1)
    return
  }
  if (event.key === 'ArrowRight' && !reviewMode.value) {
    event.preventDefault()
    void navigate(1)
    return
  }
  if (event.code === 'Space') {
    event.preventDefault()
    if (tool.value !== 'pan') {
      toolBeforeSpace = tool.value
      tool.value = 'pan'
    }
    return
  }
  const lower = event.key.toLowerCase()
  if (lower === 'x' && !event.ctrlKey && !event.metaKey && !event.altKey) {
    showCrosshair.value = !showCrosshair.value
    return
  }
  if (lower === 'v') tool.value = 'select'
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
      if (job.value.task_type === 'classification') classify(matched.id)
    }
  }
}

function keyUp(event: KeyboardEvent) {
  if (event.code === 'Space' && toolBeforeSpace) {
    tool.value = toolBeforeSpace
    toolBeforeSpace = null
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
        <Button size="sm" variant="secondary" @click="router.push('/annotations/' + job?.id)">
          <ArrowLeft :size="15" />
          {{ text('返回作业', 'Back to job') }}
        </Button>
        <strong class="ann-editor-title">{{ job?.name }}</strong>
        <span v-if="job" class="ann-type-pill">{{ typeName(job.task_type) }}</span>
        <span v-if="sample" class="ann-file-pill" :title="sample.file_name">{{ sample.file_name }}</span>
        <span v-if="sample && total" class="annotation-muted">
          {{ currentQueueIndex >= 0 ? `${currentQueueIndex + 1} / ${total}` : `- / ${total}` }}
        </span>
        <span class="ann-status-pill" :class="statusIndicator.tone" role="status">
          <i class="ann-dot" />
          {{ statusIndicator.label }}
        </span>
      </div>

      <div class="ann-editor-topbar__right">
        <AnnotationHelp
          :label="text('快捷键', 'Keyboard shortcuts')"
          :content="text('V 选择 · B 绘制框 · Space 抓手平移 · X 十字线 · Ctrl/Cmd+D 复制 · Shift+点击 多选 · 1–9 切类 · ←/→ 按当前筛选切换 · Ctrl/Cmd+Enter 提交/通过复核 · [ 折叠队列 · Ctrl/Cmd+S 保存 · Ctrl/Cmd+Z 撤销 · Delete 删除', 'V Select · B Box · Space Pan · X Crosshair · Ctrl+D Duplicate · Shift+Click Multi-select · 1–9 Class · Arrows Filtered Prev/Next · Ctrl+Enter Submit/Approve · [ Toggle queue · Ctrl+S Save · Ctrl+Z Undo · Delete Remove')"
        />
        <template v-if="!readOnly">
          <Button
            size="sm"
            variant="secondary"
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
            :disabled="!redoStack.length || saving || semanticBusy"
            :aria-label="text('重做', 'Redo')"
            :title="text('重做 (Ctrl+Shift+Z)', 'Redo')"
            @click="redo"
          >
            <Redo2 :size="15" />
          </Button>
          <Button
            size="sm"
            variant="secondary"
            :disabled="!dirty || saving || conflict || semanticBusy"
            @click="save"
          >
            <Save :size="15" />
            {{ text('保存', 'Save') }}
          </Button>
          <Button
            size="sm"
            variant="primary"
            :disabled="!sample || saving || dirty || conflict || semanticBusy || !anomalyReady || (job?.task_type === 'semantic-segmentation' && (!semanticReady || !draft?.semantic_mask?.valid_pixels)) || draft?.disposition === 'skipped' || !['draft', 'returned'].includes(sample.status)"
            @click="review('submit')"
          >
            {{ text('提交复核', 'Submit for review') }}
          </Button>
        </template>
        <template v-if="reviewMode">
          <span class="ann-type-pill">{{ text('只读复核', 'Read-only review') }} r{{ sample?.revision }}</span>
          <Button
            size="sm"
            variant="secondary"
            :disabled="!sample || !session.hasScopes(['annotations:review'])"
            @click="returnOpen = true"
          >
            {{ text('退回', 'Return') }}
          </Button>
          <Button
            size="sm"
            variant="primary"
            :disabled="!sample || !session.hasScopes(['annotations:review']) || !anomalyReady || (job?.task_type === 'semantic-segmentation' && !semanticReady)"
            @click="review('approve')"
          >
            {{ text('通过复核', 'Approve') }}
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
      :class="{ 'is-queue-collapsed': queueCollapsed }"
    >
      <EditorSampleQueue
        :job="job"
        :samples="samples"
        :current-sample-id="sample.id"
        :total="total"
        :collapsed="queueCollapsed"
        :status-filter="queueFilter"
        :review-mode="reviewMode"
        @update:collapsed="queueCollapsed = $event"
        @update:status-filter="queueFilter = $event"
        @select-sample="openQueueSample"
      />

      <section
        class="ann-editor-center"
        :class="{ 'is-semantic': ['segmentation', 'semantic-segmentation', 'anomaly'].includes(job.task_type) }"
      >
        <div
          v-if="!['segmentation', 'semantic-segmentation', 'anomaly'].includes(job.task_type)"
          class="ann-context-bar"
        >
          <span class="annotation-muted">{{ text('当前工具', 'Tool') }}</span>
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
              @change="edit"
              @scale="scale = $event"
              @busy="semanticBusy = $event"
              @ready="semanticReady = $event"
            />
            <AnomalyTools
              v-else-if="job.task_type === 'anomaly'"
              ref="anomalyCanvas"
              :job="job.id"
              :sample="sample"
              :draft="draft"
              :categories="job.rules.categories"
              :selected="selected"
              :hidden-ids="hiddenIds"
              :locked-ids="lockedIds"
              :show-crosshair="showCrosshair"
              :readonly="readOnly"
              :required="job.rules.anomaly_region_required ?? false"
              @change="edit"
              @select="selectSingleObject"
              @scale="scale = $event"
              @toggle-crosshair="showCrosshair = !showCrosshair"
              @duplicate-selected="duplicateSelected()"
            />
            <InstanceSegmentationTools
              v-else-if="job.task_type === 'segmentation'"
              ref="instanceCanvas"
              :job="job.id"
              :sample="sample"
              :draft="draft"
              :categories="job.rules.categories"
              :readonly="readOnly"
              :selected="selected"
              :hidden-ids="hiddenIds"
              :locked-ids="lockedIds"
              :show-crosshair="showCrosshair"
              :assist-mode="assistMode"
              :assist-points="assistPoints"
              :assist-box="assistBox"
              :preview-objects="previewObjects"
              :pending-candidates="flatPendingCandidates"
              :show-pending-candidates="showPendingOnCanvas"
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
              :point-index="pointIndex"
              :hidden-ids="hiddenIds"
              :locked-ids="lockedIds"
              :selected-ids="selectedIds"
              :show-crosshair="showCrosshair"
              :show-skeleton="showSkeleton"
              :assist-mode="assistMode"
              :assist-points="assistPoints"
              :assist-box="assistBox"
              :preview-objects="previewObjects"
              :pending-candidates="flatPendingCandidates"
              :show-pending-candidates="showPendingOnCanvas"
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

        <footer class="ann-editor-bottombar">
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

          <div class="ann-editor-bottombar__viewport ann-row-actions">
            <Button size="sm" variant="secondary" icon-only :aria-label="text('缩小', 'Zoom out')" @click="activeCanvas?.zoomOut()">
              <ZoomOut :size="14" />
            </Button>
            <span class="ann-zoom-readout">{{ Math.round(scale * 100) }}%</span>
            <Button size="sm" variant="secondary" icon-only :aria-label="text('放大', 'Zoom in')" @click="activeCanvas?.zoomIn()">
              <ZoomIn :size="14" />
            </Button>
            <span class="ann-ctx-sep" aria-hidden="true" />
            <Button size="sm" variant="secondary" :aria-label="text('适应窗口', 'Fit image')" @click="activeCanvas?.fit()">
              <Maximize :size="14" />
              {{ text('适应窗口', 'Fit') }}
            </Button>
            <Button size="sm" variant="secondary" @click="activeCanvas?.zoom100?.()">
              1:1
            </Button>
          </div>

          <div class="ann-editor-bottombar__meta ann-row-actions">
            <span class="annotation-muted" :title="text('原图尺寸', 'Image size')">{{ `${sample.width}×${sample.height}` }}</span>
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
          </div>
        </footer>
      </section>

      <EditorRightPanel
        :job="job"
        :sample="sample"
        :draft="draft"
        :selected-id="selected"
        :hidden-ids="hiddenIds"
        :locked-ids="lockedIds"
        :selected-ids="selectedIds"
        :read-only="readOnly"
        :review-mode="reviewMode"
        :can-review="session.hasScopes(['annotations:review'])"
        :semantic-busy="semanticBusy"
        :saving="saving"
        :dirty="dirty"
        :conflict="conflict"
        :point-index="pointIndex"
        :records="records"
        :return-reason="returnReason"
        :show-assist-tab="showAssistTab"
        :pending-candidate-count="pendingCandidateCount"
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
        @clear-classification="edit({ ...clone(draft), objects: [] })"
        @change-box="changeBox"
        @change-angle="changeAngle"
        @place-point="placePoint"
        @set-visibility="setVisibility"
        @open-skip="skipReason = draft.reason; skipOpen = true"
        @unskip="unskip"
        @update:return-reason="returnReason = $event"
        @submit-return="review('return')"
      >
        <template #assist>
          <AnnotationAssistPanel
            :job="job"
            :sample="sample"
            :read-only="readOnly"
            :candidate-groups="candidateGroups"
            :candidates-loading="candidatesLoading"
            :deciding="deciding"
            :show-pending-on-canvas="showPendingOnCanvas"
            :quick-sources="quickSources"
            :quick-busy="quickBusy"
            :interactive-supported="interactiveSupported"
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
            @update:show-pending-on-canvas="showPendingOnCanvas = $event"
            @update:selected-assist-runtime-id="selectedAssistRuntimeId = $event"
            @update:selected-propagation-runtime-id="selectedPropagationRuntimeId = $event"
            @refresh-candidates="refreshSampleCandidates()"
            @decide-candidate="decideCandidate"
            @quick-predict="handleQuickPredict"
            @refresh-assist-sources="refreshAssistSources()"
            @start-assist="assistMode = $event"
            @stop-assist="resetAssistState(true)"
            @set-prompt-mode="assistMode = $event; assistPoints = []; assistBox = null; previewObjects = []"
            @clear-prompts="cancelAssistPreview()"
            @accept-preview="acceptAssistPreview()"
            @cancel-preview="cancelAssistPreview()"
            @refresh-propagation-sources="refreshPropagationSources()"
            @propagate-keyframe="handlePropagateKeyframe($event)"
          />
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
      v-if="returnOpen"
      :title="text('退回复核', 'Return annotation')"
      :confirm-label="text('确认退回', 'Return')"
      :cancel-label="text('取消', 'Cancel')"
      :confirm-disabled="!returnReason.trim()"
      confirm-variant="danger"
      @confirm="review('return')"
      @cancel="returnOpen = false"
    >
      <label class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('退回原因', 'Reason') }}</span>
        <textarea v-model="returnReason" maxlength="2000" />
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
  height: 100%;
  min-height: 0;
  gap: 10px;
  overflow: hidden;
}
.ann-editor-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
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
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}
.ann-editor-title {
  font-size: 14px;
  font-weight: 650;
  color: var(--am-text-strong);
  max-width: min(360px, 34vw);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-file-pill {
  padding: 2px 8px;
  border: 1px solid var(--am-border);
  border-radius: 5px;
  background: var(--am-surface-soft);
  font-size: 12px;
  color: var(--am-text);
  max-width: 220px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-editor-workspace {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr) 288px;
  gap: 10px;
  flex: 1;
  min-height: 0;
}
.ann-editor-workspace.is-queue-collapsed {
  grid-template-columns: 42px minmax(0, 1fr) 288px;
}
.ann-editor-center {
  display: grid;
  grid-template-rows: auto minmax(200px, 1fr) auto;
  gap: 8px;
  min-height: 0;
  min-width: 0;
}
.ann-editor-center.is-semantic {
  grid-template-rows: minmax(220px, 1fr) auto;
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
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  overflow: hidden;
  background: var(--am-page);
}
.ann-editor-bottombar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 10px;
  padding: 6px 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  font-size: 12px;
}
.ann-editor-bottombar__nav,
.ann-editor-bottombar__viewport,
.ann-editor-bottombar__meta {
  display: inline-flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 4px;
  white-space: nowrap;
  flex: 0 0 auto;
}
.ann-editor-bottombar :deep(.ui-button--sm:not(.ui-button--icon-only)) {
  padding-inline: 8px;
}
.ann-nav-pill {
  padding: 2px 6px;
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
  border: 1px solid var(--am-border);
  color: var(--am-text-muted);
  font-variant-numeric: tabular-nums;
}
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

@media (max-width: 1440px) {
  .ann-editor-workspace {
    grid-template-columns: 200px minmax(0, 1fr) 268px;
  }
  .ann-editor-workspace.is-queue-collapsed {
    grid-template-columns: 42px minmax(0, 1fr) 268px;
  }
}

@media (max-width: 1080px) {
  .ann-editor-workspace {
    grid-template-columns: 184px minmax(0, 1fr) 248px;
  }
  .ann-editor-workspace.is-queue-collapsed {
    grid-template-columns: 42px minmax(0, 1fr) 248px;
  }
}

@media (max-width: 820px) {
  .ann-editor-workspace,
  .ann-editor-workspace.is-queue-collapsed {
    grid-template-columns: minmax(0, 1fr) 248px;
  }
  .ann-editor-workspace > :first-child {
    display: none;
  }
}
</style>
