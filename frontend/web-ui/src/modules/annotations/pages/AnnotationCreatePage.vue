<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, CheckCircle2, Film, Plus, Trash2 } from '@lucide/vue'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import Select from '@/shared/ui/components/Select.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import AnnotationColorPicker from '../components/AnnotationColorPicker.vue'
import AnnotationFrameResults from '../components/AnnotationFrameResults.vue'
import AnnotationVideoPlayer from '../components/AnnotationVideoPlayer.vue'
import AnnotationSourceSamples from '../components/AnnotationSourceSamples.vue'
import {
  listDatasetVersionPage,
  getDatasetWorkspace,
  type DatasetVersion,
} from '@/modules/datasets/services/dataset-workspace.service'
import {
  cancelVideoBatchOperation,
  createJob,
  editedFrameBatch,
  listBatchMembers,
  type FrameEdit,
  getAnnotationCapabilities,
  getVideoBatchOperation,
  listImageBatches,
  uploadImages,
  uploadVideoBatch,
  type AnnotationType,
  type ImageBatch,
  type Rules,
  type VideoBatchExtractResult,
} from '../services/annotation.service'
import { useAnnotationText } from '../composables/useAnnotationText'
import '../annotations.css'

type SourceTab = 'upload' | 'video' | 'dataset'

const { text, typeName } = useAnnotationText()
const projects = useProjectStore()
const session = useSessionStore()
const feedback = useFeedbackStore()
const route = useRoute()
const router = useRouter()

const sourceTab = ref<SourceTab>('upload')
const uploadSubMode = ref<'new' | 'existing'>('new')
const name = ref('')
const selected = ref('')
const taskType = ref<AnnotationType>('detection')
const versions = ref<DatasetVersion[]>([])
const file = ref<File | null>(null)
const copy = ref(false)
const busy = ref(false)
const error = ref('')
const batchId = ref('')
const goAutoAfterCreate = ref(false)

const palette = ['#3385ff', '#f59e0b', '#10b981', '#c262ec', '#ef4444', '#06b6d4']

function initialRules(): Rules {
  return {
    categories: [{ id: 0, name: '', color: '#3385ff', shortcut: '1', description: '', enabled: true }],
    instructions: '',
    keypoint_names: [],
    skeleton: [],
  }
}

const rules = ref<Rules>(initialRules())

const origin = computed(() => {
  const { dataset, version, project } = route.query
  return project === projects.selectedProjectId &&
    typeof dataset === 'string' &&
    typeof version === 'string' &&
    dataset &&
    version
    ? { dataset, version }
    : null
})

const backPath = computed(() =>
  origin.value
    ? '/datasets/' + encodeURIComponent(origin.value.dataset) + '/versions/' + encodeURIComponent(origin.value.version)
    : '/annotations',
)

const types = ref<AnnotationType[]>([])
const capabilityError = ref('')
const capabilityRetry = ref(0)

watch(
  [capabilityRetry, () => session.currentUser?.principal_id],
  async (_, __, invalidate) => {
    const abort = new AbortController()
    invalidate(() => abort.abort())
    types.value = []
    capabilityError.value = ''
    try {
      const result = await getAnnotationCapabilities(abort.signal)
      if (!abort.signal.aborted) {
        types.value = result.task_types
        if (types.value.length && !types.value.includes(taskType.value)) taskType.value = types.value[0]!
      }
    } catch (cause) {
      if (!abort.signal.aborted) capabilityError.value = (cause as Error).message
    }
  },
  { immediate: true },
)

const selectedVersion = computed(() => versions.value.find(v => v.dataset_version_id === selected.value))
const skeletonInput = ref('')

function setSkeleton(value: string) {
  skeletonInput.value = value
  rules.value.skeleton = value.trim()
    ? value.split(',').map(edge => {
        const [a, b] = edge.trim().split('-').map(Number)
        return [(a ?? 0) - 1, (b ?? 0) - 1] as [number, number]
      })
    : []
}

const poseRulesReady = computed(() => {
  if (taskType.value !== 'pose') return true
  const { keypoint_names: names, skeleton } = rules.value
  return (
    names.length > 0 &&
    new Set(names).size === names.length &&
    (!skeletonInput.value.trim() || /^\s*\d+\s*-\s*\d+\s*(,\s*\d+\s*-\s*\d+\s*)*$/.test(skeletonInput.value)) &&
    skeleton.every(
      ([a, b]) =>
        Number.isInteger(a) && Number.isInteger(b) && a >= 0 && b >= 0 && a < names.length && b < names.length && a !== b,
    ) &&
    new Set(skeleton.map(([a, b]) => [Math.min(a, b), Math.max(a, b)].join('-'))).size === skeleton.length
  )
})

const sampleIds = ref<string[]>([])
const existingId = ref('')
const batchPage = ref<ImageBatch[]>([])
const batchOffset = ref(0)
const batchTotal = ref(0)
const batchLoading = ref(false)
const batchError = ref('')
const batchRetry = ref(0)
const existingBatch = computed(() => batchPage.value.find(item => item.id === existingId.value))

const videoFile = ref<File | null>(null)
const videoExtractMode = ref<'interval_frames' | 'target_fps'>('interval_frames')
const videoFrameInterval = ref(15)
const videoTargetFps = ref(1)
const videoStartSec = ref('')
const videoEndSec = ref('')
const videoMaxFrames = ref(300)
const videoDedupEnabled = ref(true)
const videoDedupThreshold = ref(4)
const videoImageFormat = ref<'jpg' | 'png'>('jpg')
const videoTaskId = ref('')
const videoProgress = ref<number | null>(null)
const videoBusy = ref(false)
const videoError = ref('')
const videoResult = ref<VideoBatchExtractResult | null>(null)
const showOriginalVideo = ref(false)
const edits = ref<Record<number, FrameEdit>>({})
const retained = computed(() => (videoResult.value?.extracted_frames ?? 0) - Object.values(edits.value).filter(item => item.excluded).length)
const checkedCount = ref(0)
const submission = new AbortController()
onBeforeUnmount(() => submission.abort())
watch(videoResult, () => {
  edits.value = {}
  showOriginalVideo.value = false
})
let videoPollTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false

watch(
  [sourceTab, uploadSubMode, () => projects.selectedProjectId, batchOffset, batchRetry],
  async (_, __, invalidate) => {
    const abort = new AbortController()
    invalidate(() => abort.abort())
    existingId.value = ''
    batchPage.value = []
    batchTotal.value = 0
    batchError.value = ''
    batchLoading.value = false
    if (sourceTab.value !== 'upload' || uploadSubMode.value !== 'existing' || !projects.selectedProjectId) return
    batchLoading.value = true
    try {
      const result = await listImageBatches(projects.selectedProjectId, batchOffset.value, abort.signal)
      if (!abort.signal.aborted) {
        batchPage.value = result.items
        batchTotal.value = result.total
      }
    } catch (cause) {
      if (!abort.signal.aborted) batchError.value = (cause as Error).message
    } finally {
      if (!abort.signal.aborted) batchLoading.value = false
    }
  },
)

const versionOffset = ref(0)
const versionTotal = ref(0)
const versionLoading = ref(false)
const reload = ref(0)
const versionError = ref('')
const pageSize = 30
const canReadDatasets = computed(() => session.hasScopes(['datasets:read']))
const versionDetailsReady = ref(false)
const versionDetailsLoading = ref(false)
const detailsRetry = ref(0)
const sourceChanged = ref(false)
const range = ref<'all' | 'subset' | ''>('all')

const sourceTabOptions = computed(() => [
  { value: 'upload', label: text('上传图片包', 'Upload Images') },
  { value: 'video', label: text('视频自动抽帧', 'Video Frames') },
  ...(canReadDatasets.value ? [{ value: 'dataset', label: text('复用已有数据集', 'Dataset') }] : []),
])

const compatible = computed(() => selectedVersion.value?.task_type === taskType.value)
const sourceKind = computed<'dataset_version_snapshot' | 'image_batch'>(() =>
  sourceTab.value === 'dataset' ? 'dataset_version_snapshot' : 'image_batch',
)

const sourceReady = computed(() => {
  if (!projects.selectedProjectId) return false
  if (sourceTab.value === 'dataset') {
    return versionDetailsReady.value && !!selectedVersion.value?.sample_count &&
      (range.value === 'all' || (range.value === 'subset' && sampleIds.value.length > 0))
  }
  if (sourceTab.value === 'video') {
    return !!videoResult.value?.image_batch_id && !videoBusy.value && retained.value > 0
  }
  return uploadSubMode.value === 'existing' ? !!existingBatch.value : !!file.value
})

const canSubmit = computed(() => {
  if (!sourceReady.value || !types.value.includes(taskType.value)) return false
  const names = rules.value.categories.map(c => c.name.trim())
  return (
    !!name.value.trim() &&
    names.length > 0 &&
    names.every(Boolean) &&
    new Set(names).size === names.length &&
    poseRulesReady.value
  )
})

const step = ref(0)
const steps = computed(() => [
  text('选择来源', 'Source'),
  ...(sourceTab.value === 'video' ? [text('设置抽帧', 'Extract frames'), text('整理图片', 'Review images')] : []),
  ...(sourceTab.value === 'dataset' ? [text('选择样本', 'Sample range')] : []),
  text('作业与类别', 'Job and classes'),
  text('确认创建', 'Confirm'),
])
const configStep = computed(() => steps.value.length - 2)
const stepReady = computed(() => {
  if (step.value === configStep.value) return canSubmit.value
  if (step.value === 0 && sourceTab.value === 'dataset') return versionDetailsReady.value && !!selectedVersion.value?.sample_count
  if (step.value === 0 && sourceTab.value === 'video') return !!videoFile.value
  return sourceReady.value
})
watch([sourceTab, () => projects.selectedProjectId], () => { step.value = 0 })
let epoch = 0

watch(
  [() => projects.selectedProjectId, origin, canReadDatasets],
  ([_project, nextOrigin, hasDatasets]) => {
    epoch++
    step.value = 0
    error.value = ''
    sourceChanged.value = false
    range.value = 'all'
    sampleIds.value = []
    copy.value = false
    goAutoAfterCreate.value = false
    rules.value = initialRules()
    skeletonInput.value = ''
    name.value = ''
    taskType.value = 'detection'
    versionOffset.value = 0
    file.value = null
    batchId.value = ''
    checkedCount.value = 0
    uploadSubMode.value = 'new'
    batchOffset.value = 0
    clearTimeout(videoPollTimer)
    videoFile.value = null
    videoTaskId.value = ''
    videoProgress.value = null
    videoBusy.value = false
    videoError.value = ''
    videoResult.value = null
    busy.value = false
    selected.value = ''
    sourceTab.value = nextOrigin && hasDatasets ? 'dataset' : 'upload'
  },
  { immediate: true, flush: 'sync' },
)

watch(
  [() => projects.selectedProjectId, versionOffset, reload, origin, canReadDatasets],
  async (_, __, invalidate) => {
    const abort = new AbortController()
    invalidate(() => abort.abort())
    versions.value = []
    selected.value = ''
    versionError.value = ''
    versionTotal.value = 0
    versionLoading.value = false
    if (!projects.selectedProjectId || !canReadDatasets.value) return
    versionLoading.value = true
    try {
      if (origin.value) {
        const fixed = await getDatasetWorkspace(origin.value.dataset, origin.value.version, abort.signal)
        if (abort.signal.aborted) return
        if (fixed.project_id !== projects.selectedProjectId) {
          throw new Error(text('来源不属于当前项目', 'The source belongs to another project'))
        }
        versions.value = [fixed]
        versionTotal.value = 1
        selected.value = fixed.dataset_version_id
        return
      }
      const page = await listDatasetVersionPage(
        { project_id: projects.selectedProjectId, offset: versionOffset.value, limit: pageSize },
        abort.signal,
      )
      if (!abort.signal.aborted) {
        versions.value = page.items
        versionTotal.value = page.total
      }
    } catch (cause) {
      if (!abort.signal.aborted) versionError.value = (cause as Error).message
    } finally {
      if (!abort.signal.aborted) versionLoading.value = false
    }
  },
  { immediate: true },
)

watch(
  [sourceTab, selected, detailsRetry],
  async ([tab, verId], _, invalidate) => {
    versionDetailsReady.value = false
    versionDetailsLoading.value = false
    range.value = sourceChanged.value ? '' : 'all'
    sampleIds.value = []
    copy.value = false
    if (tab !== 'dataset' || !verId) return
    const v = selectedVersion.value
    if (!v) return
    error.value = ''
    versionDetailsLoading.value = true
    const abort = new AbortController()
    invalidate(() => abort.abort())
    try {
      const details = await getDatasetWorkspace(v.dataset_id, v.dataset_version_id, abort.signal)
      if (abort.signal.aborted || verId !== selected.value || sourceTab.value !== 'dataset') return
      if (details.metadata.content_revision !== v.metadata.content_revision) {
        resetChangedSource()
        return
      }
      taskType.value = (types.value.length === 0 || types.value.includes(v.task_type as AnnotationType))
        ? v.task_type as AnnotationType
        : types.value[0]!
      rules.value.categories = details.categories.map((c, i) => ({
        id: c.category_id,
        name: c.name,
        color: palette[i % palette.length]!,
        shortcut: i < 9 ? String(i + 1) : '',
        description: '',
        enabled: true,
      }))
      rules.value.keypoint_names = []
      setSkeleton('')
      if (v.task_type === 'pose' && details.categories.length) {
        const schemas = details.metadata.pose_category_schemas as
          | Record<string, { keypoints?: string[]; skeleton?: [number, number][] }>
          | undefined
        const schema = schemas?.[String(details.categories[0]!.category_id)]
        if (schema?.keypoints) {
          rules.value.keypoint_names = [...schema.keypoints]
          setSkeleton((schema.skeleton ?? []).map(edge => edge.join('-')).join(', '))
        }
      }
      if (!rules.value.categories.length) addCategory()
      if (!name.value.trim()) {
        name.value = `${v.dataset_id} v${v.version_number} ${text('标注作业', 'job')}`
      }
      versionDetailsReady.value = true
    } catch (cause) {
      if (!abort.signal.aborted) error.value = (cause as Error).message
    } finally {
      if (!abort.signal.aborted) versionDetailsLoading.value = false
    }
  },
  { flush: 'sync' },
)

function resetChangedSource() {
  sourceChanged.value = true
  step.value = 1
  selected.value = ''
  range.value = ''
  sampleIds.value = []
  copy.value = false
}

function reselectVersion() {
  step.value = 0
  reload.value++
}

watch(existingBatch, batch => {
  if (sourceTab.value === 'upload' && uploadSubMode.value === 'existing' && batch && !name.value.trim()) {
    name.value = batch.file_name.replace(/\.zip$/i, '')
  }
})

watch(taskType, () => {
  if (!compatible.value) copy.value = false
})

function handleFileUpdate(next: File | File[] | null) {
  file.value = Array.isArray(next) ? (next[0] ?? null) : next
  batchId.value = ''
  checkedCount.value = 0
  error.value = ''
  if (file.value && !name.value.trim()) {
    name.value = file.value.name.replace(/\.zip$/i, '')
  }
}

function handleVideoFileUpdate(next: File | File[] | null) {
  videoFile.value = Array.isArray(next) ? (next[0] ?? null) : next
  videoResult.value = null
  videoError.value = ''
  if (videoFile.value && !name.value.trim()) {
    name.value = videoFile.value.name.replace(/\.(mp4|avi|mov|mkv|webm)$/i, '')
  }
}

async function startVideoExtraction() {
  const project = projects.selectedProjectId
  if (!project || !videoFile.value || videoBusy.value) return
  const parsedStart = String(videoStartSec.value).trim() ? Number(videoStartSec.value) : null
  const parsedEnd = String(videoEndSec.value).trim() ? Number(videoEndSec.value) : null
  if (parsedStart !== null && (!Number.isFinite(parsedStart) || parsedStart < 0)) {
    videoError.value = text('开始秒数无效', 'Invalid start time')
    return
  }
  if (parsedEnd !== null && (!Number.isFinite(parsedEnd) || parsedEnd <= 0 || (parsedStart !== null && parsedEnd <= parsedStart))) {
    videoError.value = text('结束秒数必须大于开始秒数', 'End time must be greater than start time')
    return
  }

  const clampedMaxFrames = Math.min(2000, Math.max(1, Math.round(Number(videoMaxFrames.value) || 300)))
  videoMaxFrames.value = clampedMaxFrames
  videoBusy.value = true
  videoError.value = ''
  videoResult.value = null
  videoProgress.value = 0
  clearTimeout(videoPollTimer)
  const ticket = epoch

  try {
    const submitted = await uploadVideoBatch(project, videoFile.value, {
      mode: videoExtractMode.value,
      frame_interval: Math.max(1, Math.min(10000, Math.round(Number(videoFrameInterval.value) || 15))),
      target_fps: Math.max(0.1, Math.min(60, Number(videoTargetFps.value) || 1)),
      start_sec: parsedStart,
      end_sec: parsedEnd,
      max_frames: clampedMaxFrames,
      dedup_enabled: videoDedupEnabled.value,
      dedup_threshold: Math.max(0.5, Math.min(50, Number(videoDedupThreshold.value) || 4)),
      image_format: videoImageFormat.value,
    })
    if (disposed || ticket !== epoch) return
    videoTaskId.value = submitted.task_id
    const poll = async () => {
      if (disposed || ticket !== epoch || !videoTaskId.value) return
      try {
        const op = await getVideoBatchOperation(project, submitted.task_id)
        if (disposed || ticket !== epoch) return
        if (typeof op.progress?.percent === 'number') {
          videoProgress.value = op.progress.percent
        }
        if (['queued', 'running', 'paused'].includes(op.state)) {
          videoPollTimer = setTimeout(() => void poll(), 700)
          return
        }
        videoBusy.value = false
        videoTaskId.value = ''
        if (op.state === 'succeeded' && op.result) {
          videoProgress.value = 100
          videoResult.value = op.result
          if (!name.value.trim()) {
            name.value = op.result.file_name.replace(/\.zip$/i, '')
          }
          feedback.success(text(`已从视频抽取 ${op.result.extracted_frames} 帧图片`, `Extracted ${op.result.extracted_frames} frames`))
        } else if (op.state === 'cancelled') {
          videoError.value = text('视频抽帧已取消', 'Video extraction cancelled')
        } else {
          videoError.value = op.error || text('视频抽帧失败', 'Video extraction failed')
        }
      } catch (cause) {
        if (disposed || ticket !== epoch) return
        videoBusy.value = false
        videoTaskId.value = ''
        videoError.value = (cause as Error).message
      }
    }
    void poll()
  } catch (cause) {
    if (ticket === epoch) {
      videoBusy.value = false
      videoError.value = (cause as Error).message
    }
  }
}

async function cancelVideoExtraction() {
  const project = projects.selectedProjectId
  if (!project || !videoTaskId.value) return
  try {
    await cancelVideoBatchOperation(project, videoTaskId.value)
  } catch (cause) {
    videoError.value = (cause as Error).message
  }
}

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(videoPollTimer)
})

function addCategory() {
  const idx = rules.value.categories.length
  rules.value.categories.push({
    id: Math.max(-1, ...rules.value.categories.map(c => c.id)) + 1,
    name: '',
    color: palette[idx % palette.length]!,
    shortcut: idx < 9 ? String(idx + 1) : '',
    description: '',
    enabled: true,
  })
}

function removeCategory(index: number) {
  if (rules.value.categories.length <= 1) return
  rules.value.categories.splice(index, 1)
}

async function advance() {
  if (!stepReady.value || busy.value) return
  if (step.value === 0 && sourceTab.value === 'upload') {
    busy.value = true
    error.value = ''
    const ticket = epoch
    try {
      let batch = existingId.value
      if (uploadSubMode.value === 'new' && file.value) {
        if (!batchId.value) {
          const uploaded = await uploadImages(projects.selectedProjectId, file.value)
          if (ticket !== epoch) return
          batchId.value = uploaded.image_batch_id
        }
        batch = batchId.value
      }
      const page = await listBatchMembers(projects.selectedProjectId, batch, 0, 1, submission.signal)
      if (disposed || ticket !== epoch) return
      checkedCount.value = page.total
    } catch (cause) { if (ticket === epoch) error.value = (cause as Error).message; return }
    finally { if (ticket === epoch) busy.value = false }
  }
  step.value++
}
let requestId = crypto.randomUUID()
let lastConfig = ''

async function create() {
  if (busy.value || !canSubmit.value) return
  const ticket = epoch
  const project = projects.selectedProjectId
  busy.value = true
  error.value = ''
  try {
    const version = sourceTab.value === 'dataset' ? selectedVersion.value : undefined
    if (version) {
      const fresh = await getDatasetWorkspace(version.dataset_id, version.dataset_version_id, submission.signal)
      if (disposed || ticket !== epoch) return
      if (fresh.metadata.content_revision !== version.metadata.content_revision) {
        resetChangedSource()
        return
      }
    }
    if (sourceTab.value === 'upload' && uploadSubMode.value === 'new' && file.value && !batchId.value) {
      const uploaded = await uploadImages(project, file.value)
      if (ticket !== epoch) return
      batchId.value = uploaded.image_batch_id
    }
    const imageBatchId =
      sourceTab.value === 'video'
        ? await editedFrameBatch(project, videoResult.value!.image_batch_id, videoResult.value!.extracted_frames, edits.value, submission.signal)
        : sourceTab.value === 'upload'
          ? uploadSubMode.value === 'existing'
            ? existingId.value
            : batchId.value
          : null

    if (disposed || ticket !== epoch) return
    const config = {
      project_id: project,
      name: name.value.trim(),
      task_type: taskType.value,
      source_kind: sourceKind.value,
      dataset_version_id: sourceTab.value === 'dataset' ? selected.value : null,
      expected_content_revision:
        sourceTab.value === 'dataset' ? String(selectedVersion.value?.metadata.content_revision ?? '') : null,
      image_batch_id: imageBatchId,
      copy_annotations: sourceTab.value === 'dataset' && compatible.value && copy.value,
      sample_ids: sourceTab.value === 'dataset' && range.value === 'subset' ? sampleIds.value : [],
      rules: {
        ...rules.value,
        anomaly_region_required: (taskType.value === 'anomaly' && rules.value.anomaly_region_required) || undefined,
      },
    }
    const signature = JSON.stringify(config)
    if (signature !== lastConfig) {
      requestId = crypto.randomUUID()
      lastConfig = signature
    }
    const result = await createJob({ ...config, request_id: requestId })
    if (disposed || ticket !== epoch) return
    const autoSupported = ['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(taskType.value)
    await router.push({
      path: `/annotations/${encodeURIComponent(result.job_id)}`,
      query: {
        ...(goAutoAfterCreate.value && autoSupported ? { tab: 'auto' } : {}),
        task: result.task_id,
      },
    })
  } catch (e) {
    if (ticket === epoch) error.value = (e as Error).message
  } finally {
    if (ticket === epoch) busy.value = false
  }
}
</script>

<template>
  <section class="annotation-page ann-create-page">
    <header class="ann-page-header">
      <div class="ann-page-header__left">
        <Button variant="secondary" @click="router.push(backPath)">
          <ArrowLeft :size="15" />
          {{ text('返回', 'Back') }}
        </Button>
        <h1 class="ann-page-header__title">{{ text('新建标注作业', 'New annotation job') }}</h1>
      </div>
      <div class="ann-create-actions">
        <Button variant="secondary" :disabled="busy" @click="router.push(backPath)">
          {{ text('取消', 'Cancel') }}
        </Button>
        <Button v-if="step > 0" variant="secondary" :disabled="busy || videoBusy" @click="sourceChanged && !selected ? reselectVersion() : step--">{{ text('上一步', 'Back') }}</Button>
        <Button v-if="step < steps.length - 1" variant="primary" :disabled="!stepReady || busy || videoBusy" @click="advance">{{ text('下一步', 'Next') }}</Button>
        <Button v-else variant="primary" :disabled="!canSubmit" :loading="busy" @click="create">
          {{ text('创建作业', 'Create job') }}
        </Button>
      </div>
    </header>

    <InlineError v-if="error" :message="error" />
    <InlineMessage v-if="capabilityError" tone="danger" :message="capabilityError">
      <template #actions>
        <Button size="sm" variant="secondary" @click="capabilityRetry++">{{ text('重试', 'Retry') }}</Button>
      </template>
    </InlineMessage>

    <ol class="ann-wizard-steps">
      <li v-for="(label, index) in steps" :key="label" :aria-current="step === index ? 'step' : undefined">{{ index + 1 }} · {{ label }}</li>
    </ol>
    <div class="ann-create-columns" :aria-busy="busy">
      <!-- 左栏 (~60%)：数据来源选择与配置 -->
      <section v-show="step < configStep" class="annotation-panel ann-create-col">
        <div class="ann-col-head">
          <h2 class="ann-col-title">{{ steps[step] }}</h2>
          <SegmentedButtonGroup
            v-if="step === 0 && !origin"
            v-model="sourceTab"
            :label="text('数据来源类型', 'Data source type')"
            :options="sourceTabOptions"
            :disabled="busy || videoBusy"
          />
        </div>

        <template v-if="sourceTab === 'upload'">
          <div class="ann-submode-row">
            <SegmentedButtonGroup
              v-model="uploadSubMode"
              size="sm"
              :label="text('上传方式', 'Upload method')"
              :disabled="busy"
              :options="[
                { value: 'new', label: text('上传新图片包', 'Upload new ZIP') },
                { value: 'existing', label: text('选用已上传批次', 'Reuse existing batch') },
              ]"
            />
          </div>

          <template v-if="uploadSubMode === 'new'">
            <FilePicker
              :model-value="file"
              :label="text('选择或拖拽图片 ZIP 压缩包', 'Choose or drop image ZIP')"
              :description="text('支持标准图片文件打包后的 .zip 文件，服务端自动解压校验。', 'Supports .zip image archives; server will extract and validate images.')"
              accept=".zip"
              icon="archive"
              show-clear
              :disabled="busy"
              @update:model-value="handleFileUpdate"
            />
            <div v-if="file" class="ann-check-pills">
              <StatusBadge
                with-dot
                tone="success"
                :label="`${file.name} · ${text('下一步校验图片包', 'Validate on next step')}`"
              />
            </div>
          </template>

          <template v-else>
            <Select
              v-model="existingId"
              :disabled="batchLoading || busy"
              :aria-label="text('选择已有图片批次', 'Select image batch')"
              :placeholder="text('请选择已有图片批次', 'Select existing image batch')"
              :options="batchPage.map(b => ({ value: b.id, label: b.file_name, description: b.sample_count === null ? text('待验证', 'Pending validation') : `${b.sample_count} ${text('张', 'images')}` }))"
            />
            <InlineMessage v-if="batchError" tone="danger" :message="batchError">
              <template #actions><Button size="sm" @click="batchRetry++">{{ text('重试', 'Retry') }}</Button></template>
            </InlineMessage>
            <div v-else-if="batchLoading || !batchPage.length" class="annotation-muted" role="status">
              {{ batchLoading ? text('正在读取…', 'Loading…') : text('暂无已上传的图片批次', 'No image batches uploaded yet') }}
            </div>
            <PaginationControls
              v-if="batchOffset || batchTotal > 20"
              :offset="batchOffset"
              :limit="20"
              :item-count="batchPage.length"
              :total-count="batchTotal"
              :page-sizes="[]"
              :disabled="batchLoading"
              @previous="batchOffset -= 20"
              @next="batchOffset += 20"
              @go="batchOffset = $event"
            />
          </template>
        </template>

        <template v-else-if="sourceTab === 'video'">
          <AnnotationVideoPlayer v-if="step < 2 || (step === 2 && showOriginalVideo)" :file="videoFile" />
          <FilePicker
            v-if="step === 0"
            :model-value="videoFile"
            :label="text('选择或拖拽现场视频文件', 'Choose or drop site video')"
            :description="text('支持 .mp4 / .avi / .mov / .mkv / .webm，按配置自动抽帧后进入标准图片标注流程。', 'Supports .mp4 / .avi / .mov / .mkv / .webm; extracted frames feed directly into image annotation.')"
            accept=".mp4,.avi,.mov,.mkv,.webm"
            icon="upload"
            show-clear
            :disabled="videoBusy || busy"
            @update:model-value="handleVideoFileUpdate"
          />

          <template v-if="step === 1">
          <div class="ann-video-grid">
            <div class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('采样方式', 'Sampling mode') }}</span>
              <Select
                v-model="videoExtractMode"
                floating
                :disabled="videoBusy || busy"
                :aria-label="text('采样方式', 'Sampling mode')"
                :options="[
                  { value: 'interval_frames', label: text('按固定帧间隔抽取', 'Every N frames') },
                  { value: 'target_fps', label: text('按目标 FPS 抽取', 'Target FPS') },
                ]"
              />
            </div>
            <label v-if="videoExtractMode === 'interval_frames'" class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('帧间隔 (每 N 帧取 1 帧)', 'Frame interval') }}</span>
              <input v-model.number="videoFrameInterval" type="number" min="1" max="10000" :disabled="videoBusy || busy" />
            </label>
            <label v-else class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('目标每秒帧数 (FPS)', 'Target FPS') }}</span>
              <input v-model.number="videoTargetFps" type="number" min="0.1" max="60" step="0.5" :disabled="videoBusy || busy" />
            </label>
            <label class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('最大抽帧上限 (默认 300，上限 2000)', 'Max frames (1–2000)') }}</span>
              <input v-model.number="videoMaxFrames" type="number" min="1" max="2000" :disabled="videoBusy || busy" />
            </label>
            <div class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('输出图片格式', 'Image format') }}</span>
              <Select
                v-model="videoImageFormat"
                floating
                :disabled="videoBusy || busy"
                :aria-label="text('输出图片格式', 'Image format')"
                :options="[
                  { value: 'jpg', label: 'JPG' },
                  { value: 'png', label: 'PNG' },
                ]"
              />
            </div>
            <label class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('起始秒数 (可选)', 'Start sec (optional)') }}</span>
              <input v-model="videoStartSec" type="number" min="0" step="0.5" :disabled="videoBusy || busy" :placeholder="text('从头开始', '0')" />
            </label>
            <label class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('结束秒数 (可选)', 'End sec (optional)') }}</span>
              <input v-model="videoEndSec" type="number" min="0" step="0.5" :disabled="videoBusy || busy" :placeholder="text('直到末尾', 'End')" />
            </label>
          </div>

          <div class="ann-video-dedup-row">
            <label class="ann-inline-check">
              <input v-model="videoDedupEnabled" type="checkbox" :disabled="videoBusy || busy" />
              <span>{{ text('启用近似帧去重 (默认开启，跳过静止重复画面)', 'Deduplicate near-identical frames') }}</span>
            </label>
            <label v-if="videoDedupEnabled" class="ann-video-threshold">
              <span>{{ text('去重灵敏度阈值', 'Diff threshold') }}</span>
              <input v-model.number="videoDedupThreshold" type="number" min="0.5" max="50" step="0.5" :disabled="videoBusy || busy" />
            </label>
          </div>

          <div class="ann-row-actions">
            <Button
              size="sm"
              variant="primary"
              :disabled="!videoFile || videoBusy || busy"
              :loading="videoBusy"
              @click="startVideoExtraction"
            >
              <Film :size="14" />
              {{ videoResult ? text('重新抽帧', 'Re-extract frames') : text('开始抽帧', 'Extract frames') }}
            </Button>
            <Button
              v-if="videoBusy && videoTaskId"
              size="sm"
              variant="secondary"
              @click="cancelVideoExtraction"
            >
              {{ text('取消抽帧', 'Cancel') }}
            </Button>
          </div>

          <div v-if="videoBusy" class="ann-video-progress">
            <TaskProgress
              :percent="videoProgress"
              :indeterminate="videoProgress === null"
              :label="text('后台正在抽取视频帧并打包受管批次…', 'Extracting frames in background…')"
            />
          </div>

          </template>
          <InlineError v-if="videoError" :message="videoError" />

          <div v-if="step === 2 && videoResult" class="ann-row-actions">
            <Button size="sm" variant="secondary" @click="showOriginalVideo = !showOriginalVideo">
              {{ showOriginalVideo ? text('收起源视频', 'Hide source video') : text('预览源视频', 'Preview source video') }}
            </Button>
            <Button size="sm" variant="secondary" @click="step = 1">{{ text('调整参数并重新抽帧', 'Adjust parameters and extract again') }}</Button>
          </div>
          <AnnotationFrameResults v-if="videoResult" v-show="step === 2" v-model="edits" :project="projects.selectedProjectId" :batch="videoResult.image_batch_id" :count="videoResult.extracted_frames" />
          <div v-if="videoResult" class="ann-check-pills">
            <span class="ann-check-pill is-ok">
              <CheckCircle2 :size="14" aria-hidden="true" />
              {{ videoResult.file_name }} · {{ text(`已抽取 ${videoResult.extracted_frames} 帧`, `Extracted ${videoResult.extracted_frames} frames`) }}
              <template v-if="videoResult.skipped_duplicates">
                · {{ text(`已跳过重复帧 ${videoResult.skipped_duplicates} 张`, `Skipped ${videoResult.skipped_duplicates} duplicate(s)`) }}
              </template>
            </span>
          </div>
        </template>

        <template v-else>
          <div class="ann-form-block">
            <template v-if="step === 0">
            <span class="ann-field-heading">{{ text('选择数据集版本', 'Select dataset version') }}</span>
            <p v-if="origin && selectedVersion" class="ann-field-heading">
              {{ selectedVersion.dataset_id }} v{{ selectedVersion.version_number }} · {{ typeName(selectedVersion.task_type) }} ·
              {{ selectedVersion.sample_count }} {{ text('张', 'images') }}
            </p>
            <Select
              v-else-if="!origin"
              v-model="selected"
              :disabled="versionLoading || busy"
              :aria-label="text('数据集版本', 'Dataset version')"
              :placeholder="text('请选择数据集版本', 'Select dataset version')"
              :options="versions.map(v => ({ value: v.dataset_version_id, label: `${v.dataset_id} v${v.version_number} · ${v.sample_count} ${text('张', 'images')}` }))"
            />
            <div class="annotation-toolbar">
              <span v-if="versionError" role="alert" class="annotation-error grow">{{ versionError }}</span>
              <span v-else role="status" class="annotation-muted grow">
                {{
                  versionLoading
                    ? text('正在读取版本…', 'Loading versions…')
                    : versionDetailsLoading
                      ? text('正在读取类别…', 'Loading classes…')
                    : versionTotal
                      ? `${versionOffset + 1}–${Math.min(versionOffset + pageSize, versionTotal)} / ${versionTotal}`
                      : text('没有可选版本', 'No available versions')
                }}
              </span>
              <Button v-if="versionError" size="sm" @click="reload++">{{ text('重新读取', 'Reload') }}</Button>
              <Button v-else-if="selectedVersion && !versionDetailsReady && !versionDetailsLoading" size="sm" @click="detailsRetry++">{{ text('重新读取类别', 'Reload classes') }}</Button>
              <Button
                v-if="versionOffset || versionTotal > pageSize"
                size="sm"
                :disabled="busy || versionLoading || !versionOffset"
                @click="versionOffset -= pageSize"
              >
                {{ text('上一页', 'Previous') }}
              </Button>
              <Button
                v-if="versionOffset || versionTotal > pageSize"
                size="sm"
                :disabled="busy || versionLoading || versionOffset + pageSize >= versionTotal"
                @click="versionOffset += pageSize"
              >
                {{ text('下一页', 'Next') }}
              </Button>
            </div>

            </template>
            <InlineMessage v-if="step === 1 && sourceChanged && !selectedVersion" tone="warning"
              :message="text('来源版本已变化，请重新选择范围。', 'The source changed. Select the range again.')">
              <template #actions><Button size="sm" @click="reselectVersion">{{ text('重新选择版本', 'Select version again') }}</Button></template>
            </InlineMessage>
            <fieldset v-if="step === 1" class="ann-dataset-options" :disabled="!versionDetailsReady">
              <legend>{{ text('样本范围', 'Sample range') }}</legend>
              <label class="ann-inline-check">
                <input v-model="range" type="radio" value="all" />
                <span>{{ text('使用版本全部样本', 'Use every sample in the version') }}{{ selectedVersion ? ` (${selectedVersion.sample_count})` : '' }}</span>
              </label>
              <label class="ann-inline-check">
                <input v-model="range" type="radio" value="subset" />
                <span>{{ text('选择指定样本', 'Select specific samples') }}</span>
              </label>
            </fieldset>

            <AnnotationSourceSamples
              v-if="range === 'subset' && selectedVersion"
              v-show="step === 1"
              :key="selected"
              v-model="sampleIds"
              :dataset="selectedVersion.dataset_id"
              :version="selected"
            />
          </div>
        </template>
      </section>

      <!-- 右栏 (~40%)：基础配置、类别与立即创建 -->
      <section v-show="step === configStep" class="annotation-panel ann-create-col">
        <h2 class="ann-col-title">{{ steps[configStep] }}</h2>
        <template v-if="sourceTab === 'dataset'">
          <label class="ann-inline-check">
            <input v-model="copy" :disabled="!compatible" type="checkbox" />
            <span>{{ text('复制已有标注', 'Copy existing annotations') }}</span>
          </label>
          <small v-if="!compatible && selectedVersion" class="annotation-muted">
            {{ text(`来源标注类型为「${typeName(selectedVersion.task_type)}」，所选作业类型无法复制这些标注。`, `The source uses ${typeName(selectedVersion.task_type)}. Its annotations cannot be copied to the selected task type.`) }}
          </small>
        </template>

        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('作业名称', 'Job name') }} *</span>
          <input
            v-model="name"
            maxlength="255"
            :placeholder="text('例如：产线检测-01', 'e.g. Defect labeling 01')"
          />
        </label>

        <div class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('标注类型', 'Annotation type') }} *</span>
          <Select
            v-model="taskType"
            :aria-label="text('标注类型', 'Annotation type')"
            :options="types.map(t => ({ value: t, label: typeName(t) }))"
          />
        </div>

        <div class="ann-form-block">
          <div class="ann-page-header">
            <span class="ann-field-heading">{{ text('类别定义', 'Classes') }}</span>
            <Button size="sm" variant="secondary" @click="addCategory">
              <Plus :size="14" />
              {{ text('添加类别', 'Add class') }}
            </Button>
          </div>
          <ResourceTable embedded class="ann-table-wrap ann-table" :label="text('标注类别定义表', 'Class definitions table')">
            <thead>
              <tr>
                <th style="width: 112px">{{ text('颜色', 'Color') }}</th>
                <th>{{ text('类别名称', 'Name') }} *</th>
                <th style="width: 64px">{{ text('键', 'Key') }}</th>
                <th style="width: 48px">{{ text('删', 'Del') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(category, idx) in rules.categories" :key="category.id">
                <td>
                  <AnnotationColorPicker
                    v-model="category.color"
                    :aria-label="text('类别颜色', 'Class color')"
                  />
                </td>
                <td>
                  <input
                    v-model="category.name"
                    class="ann-cell-input"
                    :placeholder="text('输入类别名称', 'Class name')"
                  />
                </td>
                <td>
                  <input
                    v-model="category.shortcut"
                    maxlength="8"
                    class="ann-cell-input"
                    :placeholder="String(idx + 1)"
                  />
                </td>
                <td>
                  <Button
                    size="sm"
                    variant="ghost"
                    icon-only
                    :disabled="rules.categories.length <= 1"
                    :aria-label="text('删除类别', 'Remove class')"
                    @click="removeCategory(idx)"
                  >
                    <Trash2 :size="14" />
                  </Button>
                </td>
              </tr>
            </tbody>
          </ResourceTable>
        </div>

        <label v-if="taskType === 'anomaly'" class="ann-inline-check">
          <input v-model="rules.anomaly_region_required" type="checkbox" />
          <span>{{ text('异常样本必须标注缺陷区域', 'Require defect region on anomalous samples') }}</span>
        </label>

        <div v-if="taskType === 'pose'" class="ann-form-grid-two">
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('关键点名称（逗号分隔）', 'Keypoints (comma separated)') }}</span>
            <input
              :value="rules.keypoint_names.join(', ')"
              placeholder="head, shoulder_l, shoulder_r"
              @change="rules.keypoint_names = ($event.target as HTMLInputElement).value.split(',').map(s => s.trim()).filter(Boolean)"
            />
          </label>
          <label class="ann-drawer-field">
            <span class="ann-drawer-field__label">{{ text('骨架连线（1起始）', 'Skeleton edges (1-based)') }}</span>
            <input
              :value="skeletonInput"
              placeholder="1-2, 2-3"
              @input="setSkeleton(($event.target as HTMLInputElement).value)"
            />
          </label>
        </div>

        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('标注规范说明 (可选)', 'Annotation guidelines (optional)') }}</span>
          <textarea
            v-model="rules.instructions"
            rows="2"
            maxlength="10000"
            :placeholder="text('用于向团队成员提示边界框或掩膜口径要求', 'Optional shared labeling guidelines')"
          />
        </label>

        <label
          v-if="['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(taskType)"
          class="ann-inline-check"
        >
          <input v-model="goAutoAfterCreate" type="checkbox" />
          <span>{{ text('创建后前往编辑器的「自动标注」模式', 'Open full auto-label tab after creation') }}</span>
        </label>


      </section>
      <section v-if="step === steps.length - 1" class="annotation-panel ann-create-col">
        <h2 class="ann-col-title">{{ name }}</h2>
        <dl class="ann-review-list">
          <dt>{{ text('来源', 'Source') }}</dt><dd>{{ sourceTab === 'dataset' ? selectedVersion?.dataset_id + ' v' + selectedVersion?.version_number : sourceTab === 'video' ? videoFile?.name : existingBatch?.file_name || file?.name }}</dd>
          <dt>{{ text('样本数', 'Samples') }}</dt><dd>{{ sourceTab === 'dataset' ? (range === 'subset' ? sampleIds.length : selectedVersion?.sample_count) : sourceTab === 'video' ? retained : checkedCount }}</dd>
          <dt>{{ text('标注类型', 'Task type') }}</dt><dd>{{ typeName(taskType) }}</dd>
          <dt>{{ text('类别', 'Classes') }}</dt><dd>{{ rules.categories.map(c => c.name).join(' · ') }}</dd>
          <template v-if="sourceTab === 'dataset'"><dt>{{ text('复制已有标注', 'Copy annotations') }}</dt><dd>{{ copy && compatible ? text('是','Yes') : text('否','No') }}</dd></template>
        </dl>
      </section>
    </div>
  </section>
</template>

<style scoped>
.ann-wizard-steps { display: flex; flex-wrap: wrap; gap: 20px; margin: 0; padding: 8px 0; list-style: none; color: var(--am-text-muted); }
.ann-wizard-steps [aria-current] { color: var(--am-text-strong); font-weight: 650; }
.ann-review-list { display: grid; grid-template-columns: max-content 1fr; gap: 14px 24px; margin: 0; }
.ann-review-list dd { margin: 0; }

.ann-create-page {
  max-width: 1280px;
}
.ann-create-columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0;
  align-items: stretch;
  border: 1px solid var(--am-border);
  background: var(--am-surface);
  border-radius: var(--am-radius-md);
}

.ann-create-col {
  border: 0;
  min-width: 0;
  align-content: start;
  display: grid;
  gap: 16px;
}
.ann-col-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.ann-col-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--am-text-strong);
}
.ann-submode-row {
  display: flex;
  align-items: center;
}
.ann-dataset-options {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 20px;
  min-width: 0;
  border: 0;
  margin: 0;
  padding: 0;
}
.ann-form-block {
  display: grid;
  gap: 10px;
}
.ann-field-heading {
  font-size: 13px;
  font-weight: 600;
  color: var(--am-text-strong);
}
.ann-form-grid-two {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px;
}
.ann-inline-check {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--am-text);
  cursor: pointer;
}
.ann-cell-input {
  width: 100%;
  box-sizing: border-box;
}
.ann-video-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
}
.ann-video-dedup-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 18px;
}
.ann-video-threshold {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--am-text);
}
.ann-video-threshold input {
  width: 84px;
}
.ann-video-progress {
  padding: 8px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-create-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}

@media (max-width: 1024px) {

  .ann-create-columns {
    grid-template-columns: 1fr;
  }
}
</style>
