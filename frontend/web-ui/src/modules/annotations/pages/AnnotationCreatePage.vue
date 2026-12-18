<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Check, CheckCircle2, Film, Plus, Trash2 } from '@lucide/vue'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import Select from '@/shared/ui/components/Select.vue'
import WizardFooter from '@/shared/ui/components/WizardFooter.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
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
const editingFrame = ref(false)
const edits = ref<Record<number, FrameEdit>>({})
const retained = computed(() => (videoResult.value?.extracted_frames ?? 0) - Object.values(edits.value).filter(item => item.excluded).length)
const checkedCount = ref(0)
const submission = new AbortController()
onBeforeUnmount(() => submission.abort())
watch(videoResult, () => {
  edits.value = {}
  showOriginalVideo.value = false
  editingFrame.value = false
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
const wizardBody = ref<HTMLElement | null>(null)
const reviewVideo = ref(false)
let frameListScroll = 0

function setFrameEditing(active: boolean) {
  if (active) frameListScroll = wizardBody.value?.scrollTop ?? 0
  editingFrame.value = active
}

watch(editingFrame, active => {
  if (step.value === 2 && wizardBody.value) wizardBody.value.scrollTop = active ? 0 : frameListScroll
}, { flush: 'post' })

const steps = computed(() => [
  ...(sourceTab.value === 'video'
    ? [text('选择视频', 'Choose video'), text('采样与去重', 'Sampling'), text('抽帧结果', 'Frames')]
    : sourceTab.value === 'dataset'
      ? [text('选择版本', 'Choose version'), text('样本范围', 'Sample range')]
      : [text('选择图片', 'Choose images')]),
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
watch([step, sourceTab], () => {
  if (wizardBody.value) wizardBody.value.scrollTop = 0
  reviewVideo.value = false
})
const canGoAuto = computed(() => ['classification', 'detection', 'segmentation', 'obb', 'pose', 'anomaly'].includes(taskType.value))
const sourceVersionLabel = computed(() => {
  const version = selectedVersion.value
  return version ? `${version.display_name || version.dataset_id} v${version.version_number}` : '—'
})

function fileSizeLabel(bytes: number) {
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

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
    await router.push({
      path: `/annotations/${encodeURIComponent(result.job_id)}`,
      query: {
        ...(goAutoAfterCreate.value && canGoAuto.value ? { tab: 'auto' } : {}),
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
  <section class="annotation-page ann-create-page paged-workbench">
    <header class="ann-page-header">
      <div class="ann-page-header__left">
        <Button variant="secondary" :disabled="busy" @click="router.push(backPath)">
          <ArrowLeft :size="15" />
          {{ origin ? text('返回数据集', 'Back to dataset') : text('返回', 'Back') }}
        </Button>
        <h1 class="ann-page-header__title">{{ text('新建标注作业', 'New annotation job') }}</h1>
      </div>
    </header>

    <ol class="ann-stepper ann-wizard-steps" :aria-label="text('操作步骤', 'Steps')">
      <li
        v-for="(label, index) in steps"
        :key="label"
        class="ann-step"
        :class="{ 'is-active': step === index, 'is-done': step > index, 'ann-step--last': index === steps.length - 1 }"
        :aria-current="step === index ? 'step' : undefined"
      >
        <span class="ann-step__num" aria-hidden="true">
          <Check v-if="step > index" :size="18" />
          <template v-else>{{ index + 1 }}</template>
        </span>
        <span class="ann-wizard-step-label">{{ label }}</span>
        <span v-if="index < steps.length - 1" class="ann-step__line" :class="{ 'is-active': step > index }" aria-hidden="true" />
      </li>
    </ol>

    <InlineError v-if="error" :message="error" />
    <InlineMessage v-if="capabilityError" tone="danger" :message="capabilityError">
      <template #actions>
        <Button size="sm" variant="secondary" @click="capabilityRetry++">{{ text('重试', 'Retry') }}</Button>
      </template>
    </InlineMessage>

    <div ref="wizardBody" class="ann-create-columns paged-workbench__scroll" :aria-busy="busy">
      <section v-show="step < configStep" class="annotation-panel ann-create-col">
        <div v-if="step === 0 && !origin" class="ann-create-field">
          <span class="ann-field-heading">{{ text('数据来源', 'Data source') }}</span>
          <SegmentedButtonGroup
            v-model="sourceTab"
            :label="text('数据来源类型', 'Data source type')"
            :options="sourceTabOptions"
            :disabled="busy || videoBusy"
          />
        </div>

        <template v-if="sourceTab === 'upload'">
          <div class="ann-create-field">
            <span class="ann-field-heading">{{ text('上传方式', 'Upload method') }}</span>
            <SegmentedButtonGroup
              v-model="uploadSubMode"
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
              class="ann-source-file"
              :model-value="file"
              :label="text('选择或拖拽图片 ZIP 压缩包', 'Choose or drop image ZIP')"
              :description="text('支持标准图片文件打包后的 .zip 文件，服务端自动解压校验。', 'Supports .zip image archives; server will extract and validate images.')"
              accept=".zip"
              icon="archive"
              :show-label="false"
              show-clear
              :disabled="busy"
              @update:model-value="handleFileUpdate"
            />
          </template>

          <template v-else>
            <div class="ann-create-field">
              <span class="ann-field-heading">{{ text('图片批次', 'Image batch') }}</span>
              <Select
                v-model="existingId"
                class="ann-batch-select"
                floating
                :disabled="batchLoading || busy"
                :aria-label="text('选择已有图片批次', 'Select image batch')"
                :placeholder="text('请选择已有图片批次', 'Select existing image batch')"
                :options="batchPage.map(b => ({ value: b.id, label: b.file_name, description: b.sample_count === null ? text('待验证', 'Pending validation') : `${b.sample_count} ${text('张', 'images')}` }))"
              />
            </div>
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
          <FilePicker
            v-if="step === 0"
            class="ann-source-file"
            :model-value="videoFile"
            :label="text('选择或拖拽现场视频文件', 'Choose or drop site video')"
            description=".mp4 / .avi / .mov / .mkv / .webm"
            accept=".mp4,.avi,.mov,.mkv,.webm"
            icon="upload"
            :show-label="false"
            show-clear
            :disabled="videoBusy || busy"
            @update:model-value="handleVideoFileUpdate"
          />
          <AnnotationVideoPlayer v-if="step === 0 || (step === 2 && showOriginalVideo && !editingFrame)" :file="videoFile" />

          <template v-if="step === 1">
          <h2 class="ann-col-title">{{ text('抽帧参数', 'Frame extraction settings') }}</h2>
          <div class="ann-video-setup">
          <div class="ann-video-settings">
          <div class="ann-video-grid">
            <div class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('采样方式', 'Sampling mode') }}</span>
              <SegmentedButtonGroup
                v-model="videoExtractMode"
                :disabled="videoBusy || busy"
                :label="text('采样方式', 'Sampling mode')"
                :options="[
                  { value: 'interval_frames', label: text('每 N 帧', 'Every N frames') },
                  { value: 'target_fps', label: text('目标 FPS', 'Target FPS') },
                ]"
              />
            </div>
            <label v-if="videoExtractMode === 'interval_frames'" class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('帧间隔', 'Frame interval') }}</span>
              <input v-model.number="videoFrameInterval" type="number" min="1" max="10000" :disabled="videoBusy || busy" />
            </label>
            <label v-else class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('目标 FPS', 'Target FPS') }}</span>
              <input v-model.number="videoTargetFps" type="number" min="0.1" max="60" step="0.5" :disabled="videoBusy || busy" />
            </label>
            <label class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('开始时间（秒）', 'Start time (s)') }}</span>
              <input v-model="videoStartSec" type="number" min="0" step="0.5" :disabled="videoBusy || busy" :placeholder="text('从头开始', '0')" />
            </label>
            <label class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('结束时间（秒）', 'End time (s)') }}</span>
              <input v-model="videoEndSec" type="number" min="0" step="0.5" :disabled="videoBusy || busy" :placeholder="text('直到末尾', 'End')" />
            </label>
            <label class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('最大图片数', 'Max frames') }}</span>
              <input v-model.number="videoMaxFrames" type="number" min="1" max="2000" :disabled="videoBusy || busy" />
            </label>
            <div class="ann-drawer-field">
              <span class="ann-drawer-field__label">{{ text('输出格式', 'Image format') }}</span>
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
          </div>

          <div class="ann-video-dedup-row">
            <label class="ann-inline-check">
              <input v-model="videoDedupEnabled" type="checkbox" :disabled="videoBusy || busy" />
              <span>{{ text('启用近似帧去重', 'Deduplicate similar frames') }}</span>
            </label>
            <label v-if="videoDedupEnabled" class="ann-video-threshold">
              <span>{{ text('去重阈值', 'Diff threshold') }}</span>
              <input v-model.number="videoDedupThreshold" type="number" min="0.5" max="50" step="0.5" :disabled="videoBusy || busy" />
            </label>
          </div>
          </div>
          <div v-if="videoFile" class="ann-video-preview">
            <p><Film :size="20" aria-hidden="true" /> <strong>{{ videoFile.name }}</strong></p>
            <AnnotationVideoPlayer :file="videoFile" />
          </div>
          </div>

          <div v-if="videoResult" class="ann-row-actions">
            <Button
              size="sm"
              variant="secondary"
              :disabled="busy"
              @click="startVideoExtraction"
            >
              {{ text('重新抽帧', 'Re-extract frames') }}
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

          <div v-if="step === 2 && videoResult && !editingFrame" class="ann-row-actions">
            <Button size="sm" variant="secondary" @click="showOriginalVideo = !showOriginalVideo">
              {{ showOriginalVideo ? text('收起源视频', 'Hide source video') : text('预览源视频', 'Preview source video') }}
            </Button>
            <Button size="sm" variant="secondary" @click="step = 1">{{ text('调整参数并重新抽帧', 'Adjust parameters and extract again') }}</Button>
          </div>
          <AnnotationFrameResults
            v-if="videoResult"
            v-show="step === 2"
            v-model="edits"
            :project="projects.selectedProjectId"
            :batch="videoResult.image_batch_id"
            :count="videoResult.extracted_frames"
            @editing="setFrameEditing"
          />
          <div v-if="videoResult && !editingFrame" class="ann-check-pills">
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
            <h2 class="ann-col-title">{{ origin ? text('来源版本', 'Source version') : text('选择数据集版本', 'Select dataset version') }}</h2>
            <dl v-if="origin && selectedVersion" class="ann-review-list">
              <div><dt>{{ text('数据集', 'Dataset') }}</dt><dd>{{ selectedVersion.display_name || selectedVersion.dataset_id }}</dd></div>
              <div><dt>{{ text('版本', 'Version') }}</dt><dd>v{{ selectedVersion.version_number }}</dd></div>
              <div><dt>{{ text('标注类型', 'Annotation type') }}</dt><dd>{{ typeName(selectedVersion.task_type) }}</dd></div>
              <div><dt>{{ text('样本数', 'Samples') }}</dt><dd>{{ selectedVersion.sample_count }}</dd></div>
            </dl>
            <ResourceTable v-else-if="versions.length" class="ann-table ann-version-table" :label="text('数据集版本', 'Dataset versions')">
              <thead>
                <tr>
                  <th scope="col" class="ann-version-radio"><span class="visually-hidden">{{ text('选择', 'Select') }}</span></th>
                  <th scope="col">{{ text('数据集名称', 'Dataset name') }}</th>
                  <th scope="col">{{ text('版本', 'Version') }}</th>
                  <th scope="col">{{ text('标注类型', 'Annotation type') }}</th>
                  <th scope="col">{{ text('样本数', 'Samples') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="version in versions"
                  :key="version.dataset_version_id"
                  class="is-clickable"
                  :class="{ 'is-selected': selected === version.dataset_version_id }"
                  @click="selected = version.dataset_version_id"
                >
                  <td class="ann-version-radio">
                    <input
                      v-model="selected"
                      type="radio"
                      name="annotation-source-version"
                      :value="version.dataset_version_id"
                      :aria-label="`${version.display_name || version.dataset_id} v${version.version_number}`"
                    />
                  </td>
                  <td>{{ version.display_name || version.dataset_id }}</td>
                  <td>v{{ version.version_number }}</td>
                  <td>{{ typeName(version.task_type) }}</td>
                  <td>{{ version.sample_count }}</td>
                </tr>
              </tbody>
            </ResourceTable>
            <div v-if="versionError || versionLoading || versionDetailsLoading || !versionTotal || (selectedVersion && !versionDetailsReady)" class="annotation-toolbar">
              <span v-if="versionError" role="alert" class="annotation-error grow">{{ versionError }}</span>
              <span v-else role="status" class="annotation-muted grow">
                {{
                  versionLoading
                    ? text('正在读取版本…', 'Loading versions…')
                    : versionDetailsLoading
                      ? text('正在读取类别…', 'Loading classes…')
                    : versionTotal
                      ? text('未能读取版本类别', 'Could not load version classes')
                      : text('没有可选版本', 'No available versions')
                }}
              </span>
              <Button v-if="versionError" size="sm" @click="reload++">{{ text('重新读取', 'Reload') }}</Button>
              <Button v-else-if="selectedVersion && !versionDetailsReady && !versionDetailsLoading" size="sm" @click="detailsRetry++">{{ text('重新读取类别', 'Reload classes') }}</Button>
            </div>
            <PaginationControls
              v-if="versionOffset || versionTotal > pageSize"
              :offset="versionOffset"
              :limit="pageSize"
              :item-count="versions.length"
              :total-count="versionTotal"
              :page-sizes="[]"
              :disabled="busy || versionLoading"
              @previous="versionOffset -= pageSize"
              @next="versionOffset += pageSize"
              @go="versionOffset = $event"
            />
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

      <section v-show="step === configStep" class="annotation-panel ann-create-col">
        <h2 class="visually-hidden">{{ steps[configStep] }}</h2>
        <label class="ann-create-field">
          <span class="ann-field-heading">{{ text('作业名称', 'Job name') }} <span class="ann-required" aria-hidden="true">*</span></span>
          <input
            v-model="name"
            maxlength="255"
            required
            :placeholder="text('例如：产线检测-01', 'e.g. Defect labeling 01')"
          />
        </label>

        <div class="ann-create-field">
          <span class="ann-field-heading">{{ text('标注类型', 'Annotation type') }} <span class="ann-required" aria-hidden="true">*</span></span>
          <Select
            v-model="taskType"
            floating
            :aria-label="text('标注类型', 'Annotation type')"
            :options="types.map(t => ({ value: t, label: typeName(t) }))"
          />
        </div>

        <div v-if="sourceTab === 'dataset'" class="ann-copy-options">
          <label class="ann-inline-check">
            <input v-model="copy" :disabled="!compatible" :aria-describedby="selectedVersion ? 'ann-copy-source' : undefined" type="checkbox" />
            <span>{{ text('复制已有标注', 'Copy existing annotations') }}</span>
          </label>
          <small v-if="selectedVersion" id="ann-copy-source" class="annotation-muted">
            {{ compatible
              ? `${sourceVersionLabel} · ${typeName(selectedVersion.task_type)}`
              : text(`来源标注类型为「${typeName(selectedVersion.task_type)}」，所选作业类型无法复制这些标注。`, `The source uses ${typeName(selectedVersion.task_type)}. Its annotations cannot be copied to the selected task type.`) }}
          </small>
        </div>

        <div class="ann-form-block">
          <div class="ann-page-header">
            <h3 class="ann-col-title">{{ text('类别定义', 'Classes') }}</h3>
            <Button class="ann-add-class" variant="secondary" @click="addCategory">
              <Plus :size="14" />
              {{ text('添加类别', 'Add class') }}
            </Button>
          </div>
          <ResourceTable class="ann-table-wrap ann-table ann-category-table" :label="text('标注类别定义表', 'Class definitions table')">
            <thead>
              <tr>
                <th scope="col" class="ann-category-color">{{ text('颜色', 'Color') }}</th>
                <th scope="col">{{ text('类别名称', 'Name') }}</th>
                <th scope="col" class="ann-category-key">{{ text('快捷键', 'Shortcut') }}</th>
                <th scope="col" class="ann-category-actions"><span class="visually-hidden">{{ text('操作', 'Actions') }}</span></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(category, idx) in rules.categories" :key="category.id">
                <td>
                  <AnnotationColorPicker
                    v-model="category.color"
                    :aria-label="text(`类别 ${idx + 1} 颜色 ${category.color}`, `Class ${idx + 1} color ${category.color}`)"
                  />
                </td>
                <td>
                  <input
                    v-model="category.name"
                    class="ann-cell-input"
                    :aria-label="text(`类别 ${idx + 1} 名称`, `Class ${idx + 1} name`)"
                    required
                    :placeholder="text('输入类别名称', 'Class name')"
                  />
                </td>
                <td>
                  <input
                    v-model="category.shortcut"
                    maxlength="8"
                    class="ann-cell-input"
                    :aria-label="text(`类别 ${idx + 1} 快捷键`, `Class ${idx + 1} shortcut`)"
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
            rows="3"
            maxlength="10000"
            :placeholder="text('用于向团队成员提示边界框或掩膜口径要求', 'Optional shared labeling guidelines')"
          />
        </label>

        <label
          v-if="canGoAuto"
          class="ann-inline-check"
        >
          <input v-model="goAutoAfterCreate" type="checkbox" />
          <span>{{ text('创建后进入完全自动标注', 'Open full auto-label tab after creation') }}</span>
        </label>
      </section>
      <section v-if="step === steps.length - 1" class="annotation-panel ann-create-col">
        <h2 class="ann-col-title">{{ text('作业信息', 'Job details') }}</h2>
        <dl class="ann-review-list">
          <div><dt>{{ text('作业名称', 'Job name') }}</dt><dd>{{ name }}</dd></div>
          <div><dt>{{ text('标注类型', 'Annotation type') }}</dt><dd>{{ typeName(taskType) }}</dd></div>
          <template v-if="sourceTab === 'dataset'">
            <div><dt>{{ text('来源版本', 'Source version') }}</dt><dd>{{ sourceVersionLabel }}</dd></div>
            <div>
              <dt>{{ text('样本范围', 'Sample range') }}</dt>
              <dd>
                {{ range === 'subset'
                  ? text(`指定样本 · ${sampleIds.length} / ${selectedVersion?.sample_count} 张`, `Selected samples · ${sampleIds.length} / ${selectedVersion?.sample_count}`)
                  : text(`全部样本 · ${selectedVersion?.sample_count} 张`, `All samples · ${selectedVersion?.sample_count}`) }}
              </dd>
            </div>
            <div><dt>{{ text('复制已有标注', 'Copy annotations') }}</dt><dd>{{ copy && compatible ? text('是', 'Yes') : text('否', 'No') }}</dd></div>
          </template>
          <template v-else-if="sourceTab === 'video' && videoResult">
            <div><dt>{{ text('数据来源', 'Data source') }}</dt><dd>{{ text('视频抽帧', 'Video frames') }}</dd></div>
            <div>
              <dt>{{ text('源视频', 'Source video') }}</dt>
              <dd class="ann-review-with-action">
                <span>{{ videoFile?.name }}</span>
                <Button size="sm" :aria-expanded="reviewVideo" @click="reviewVideo = !reviewVideo">
                  {{ reviewVideo ? text('收起源视频', 'Hide source video') : text('预览源视频', 'Preview source video') }}
                </Button>
              </dd>
            </div>
            <div>
              <dt>{{ text('原始图片批次', 'Original image batch') }}</dt>
              <dd>{{ videoResult.file_name }} · {{ text(`${videoResult.extracted_frames} 张`, `${videoResult.extracted_frames} images`) }}</dd>
            </div>
            <div>
              <dt>{{ text('本次作业图片', 'Job images') }}</dt>
              <dd class="ann-review-with-action">
                <span>{{ text(`${retained} 张`, `${retained} images`) }}</span>
                <Button size="sm" variant="ghost" @click="step = 2">{{ text('查看图片', 'Review images') }}</Button>
              </dd>
            </div>
          </template>
          <template v-else>
            <div><dt>{{ text('数据来源', 'Data source') }}</dt><dd>{{ uploadSubMode === 'new' ? text('本地图片包', 'Local image ZIP') : text('已上传批次', 'Existing image batch') }}</dd></div>
            <div>
              <dt>{{ text('文件', 'File') }}</dt>
              <dd>
                {{ uploadSubMode === 'new'
                  ? file && `${file.name} · ${fileSizeLabel(file.size)}`
                  : existingBatch && `${existingBatch.file_name} · ${fileSizeLabel(existingBatch.size_bytes)}` }}
                · {{ text(`${checkedCount} 张`, `${checkedCount} images`) }}
              </dd>
            </div>
          </template>
          <div>
            <dt>{{ text('类别', 'Classes') }}</dt>
            <dd class="ann-review-classes">
              <span v-for="category in rules.categories" :key="category.id">
                <span class="ann-color-dot" aria-hidden="true" :style="{ backgroundColor: category.color }" />
                {{ category.name }}<template v-if="category.shortcut"> ({{ category.shortcut }})</template>
              </span>
            </dd>
          </div>
          <div>
            <dt>{{ text('标注规范', 'Annotation guidelines') }}</dt>
            <dd class="ann-review-instructions">{{ rules.instructions.trim() || '—' }}</dd>
          </div>
          <div v-if="canGoAuto">
            <dt>{{ text('创建后进入完全自动标注', 'Open auto-label after creation') }}</dt>
            <dd>{{ goAutoAfterCreate ? text('是', 'Yes') : text('否', 'No') }}</dd>
          </div>
        </dl>
        <AnnotationVideoPlayer v-if="reviewVideo" :file="videoFile" />
      </section>
    </div>
    <WizardFooter v-if="!editingFrame" class="ann-create-actions">
      <template #start>
        <Button v-if="step === 0" :disabled="busy" @click="router.push(backPath)">
          {{ text('取消', 'Cancel') }}
        </Button>
        <Button v-else :disabled="busy || videoBusy" @click="sourceChanged && !selected ? reselectVersion() : step--">
          {{ text('上一步', 'Previous') }}
        </Button>
      </template>
      <Button
        v-if="sourceTab === 'video' && step === 1 && videoBusy && videoTaskId"
        @click="cancelVideoExtraction"
      >
        {{ text('取消抽帧', 'Cancel extraction') }}
      </Button>
      <Button
        v-if="sourceTab === 'video' && step === 1 && !videoResult"
        variant="primary"
        :disabled="!projects.selectedProjectId || !videoFile || busy"
        :loading="videoBusy"
        @click="startVideoExtraction"
      >
        {{ text('开始抽帧', 'Extract frames') }}
      </Button>
      <Button
        v-else-if="step < steps.length - 1"
        variant="primary"
        :disabled="!stepReady || videoBusy"
        :loading="busy"
        @click="advance"
      >
        {{ text('下一步', 'Next') }}
      </Button>
      <Button v-else variant="primary" :disabled="!canSubmit" :loading="busy" @click="create">
        {{ text('创建作业', 'Create job') }}
      </Button>
    </WizardFooter>
  </section>
</template>

<style scoped>
.annotation-page.ann-create-page {
  container: annotation-create / inline-size;
  gap: clamp(12px, 2vh, 22px);
}
.ann-wizard-steps {
  flex: none;
  padding: 6px clamp(0px, 4cqi, 52px);
  border: 0;
  background: transparent;
}
.ann-wizard-steps .ann-step__num {
  inline-size: 34px;
  block-size: 34px;
}
.ann-wizard-steps .is-active,
.ann-wizard-steps .is-done {
  color: var(--am-text-strong);
  font-weight: 650;
}
.ann-wizard-steps .is-done .ann-step__num {
  color: var(--am-on-action);
  background: var(--am-brand-primary);
}
.ann-wizard-step-label { overflow-wrap: anywhere; }
.ann-wizard-steps .ann-step__line {
  min-inline-size: 5px;
  margin-inline: 4px 10px;
}
.ann-create-page > .ann-create-columns {
  flex: 1 1 0;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  border: 1px solid var(--am-border);
  background: var(--am-surface);
  border-radius: var(--am-radius-md);
}

.ann-create-col {
  border: 0;
  border-radius: 0;
  padding: clamp(14px, 2cqi, 24px);
  min-width: 0;
  align-content: start;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: clamp(12px, 1.8cqi, 22px);
}
.ann-col-title {
  margin: 0;
  font-size: 17px;
  font-weight: 600;
  color: var(--am-text-strong);
}
.ann-create-field {
  display: grid;
  grid-template-columns: clamp(96px, 14%, 128px) minmax(0, 1fr);
  align-items: center;
  gap: 10px;
}
.ann-create-field > * { min-inline-size: 0; }
.ann-create-field :deep(.ui-segments) {
  max-inline-size: 100%;
  flex-wrap: wrap;
}
.ann-create-field :deep(.ui-segment) {
  min-inline-size: 0;
  max-inline-size: 100%;
  white-space: normal;
  text-align: center;
}
.ann-create-field :deep(.ui-select__button) { min-height: 36px; }
.ann-batch-select { inline-size: min(100%, 320px); }
.ann-source-file:not(.file-picker--has-file) :deep(.file-picker__dropzone) {
  min-block-size: clamp(178px, 34vh, 340px);
  grid-template-columns: minmax(0, 1fr);
  place-content: center;
  justify-items: center;
  text-align: center;
}
.ann-source-file:not(.file-picker--has-file) :deep(.file-picker__actions) {
  justify-content: center;
}
.ann-source-file.file-picker--has-file :deep(.file-picker__files li) {
  display: grid;
  gap: 4px;
}
.ann-version-table {
  width: 100%;
  border-radius: var(--am-radius-sm);
}
.ann-version-table :deep(table) { min-width: 0; }
.ann-version-table td { overflow-wrap: anywhere; }
.ann-version-radio { width: 44px; text-align: center; }
.ann-version-radio input,
.ann-inline-check input { accent-color: var(--am-brand-primary); }
.ann-version-table tbody tr.is-selected { background: var(--am-row-selected); }
.ann-copy-options {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 14px;
}
.ann-copy-options small { overflow-wrap: anywhere; }
.ann-required { color: var(--am-danger-icon); }
.ann-add-class {
  border-color: var(--am-brand-primary);
  color: var(--am-action-primary-strong);
}
.ann-category-color { width: clamp(64px, 13cqi, 132px); }
.ann-category-key { width: clamp(74px, 20cqi, 240px); }
.ann-category-actions { width: 52px; }
.ann-category-table td { overflow: visible; }
.ann-category-table td:last-child { text-align: center; }
.ann-category-table td:nth-child(2) input { max-inline-size: 440px; }
.ann-category-table td:nth-child(3) input { max-inline-size: 135px; }
.ann-category-table :deep(.ann-color-trigger) {
  inline-size: 32px;
  block-size: 32px;
  padding: 2px;
}
.ann-category-table :deep(.ann-color-trigger__hex) { display: none; }
.ann-category-table :deep(.ann-color-trigger__swatch) {
  inline-size: 100%;
  block-size: 100%;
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
.ann-video-setup {
  display: grid;
  grid-template-columns: minmax(250px, 2fr) minmax(0, 3fr);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
}
.ann-video-settings,
.ann-video-preview {
  display: grid;
  align-content: start;
  gap: 12px;
  min-inline-size: 0;
  padding: clamp(10px, 1.4cqi, 18px);
}
.ann-video-preview {
  border-inline-start: 1px solid var(--am-border);
}
.ann-video-preview p {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 10px;
  overflow-wrap: anywhere;
}
.ann-video-preview p svg { flex: none; }
.ann-video-grid {
  display: grid;
  gap: 12px;
}
.ann-video-grid .ann-drawer-field {
  grid-template-columns: 98px minmax(0, 1fr);
  align-items: center;
}
.ann-video-grid :deep(.ui-segments) {
  display: flex;
  width: 100%;
}
.ann-video-grid :deep(.ui-segment) {
  flex: 1 1 auto;
  padding-inline: 6px;
  white-space: normal;
  text-align: center;
}
.ann-video-grid input { min-inline-size: 0; }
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
.ann-review-list {
  display: grid;
  margin: 0;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
}
.ann-review-list > div {
  display: grid;
  grid-template-columns: minmax(110px, 24%) minmax(0, 1fr);
  align-items: center;
  padding: 10px 14px;
  gap: 10px;
  border-block-end: 1px solid var(--am-border);
}
.ann-review-list > div:last-child { border-block-end: 0; }
.ann-review-list dt { color: var(--am-text-muted); }
.ann-review-list dd {
  margin: 0;
  color: var(--am-text-strong);
  overflow-wrap: anywhere;
}
.ann-review-instructions { white-space: pre-wrap; }
.ann-review-classes,
.ann-review-classes > span,
.ann-review-with-action {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 12px;
}
.ann-review-classes .ann-color-dot { inline-size: 18px; block-size: 18px; }
.ann-review-with-action { justify-content: space-between; }
.ui-wizard-footer.ann-create-actions {
  padding: 0;
  border: 0;
  background: transparent;
}
.ann-create-actions :deep(button) { min-inline-size: 104px; }
.ann-create-actions :deep(.ui-button--primary) { min-inline-size: 128px; }

@container annotation-create (width < 650px) {
  .ann-wizard-steps { padding-inline: 0; }
  .ann-wizard-steps .ann-step { gap: 4px; }
  .ann-wizard-steps .ann-step__num { inline-size: 24px; block-size: 24px; }
  .ann-wizard-steps .ann-step__line { margin-inline: 2px 4px; }
  .ann-video-setup { grid-template-columns: minmax(0, 1fr); }
  .ann-video-preview {
    border-inline-start: 0;
    border-block-start: 1px solid var(--am-border);
  }
}
@container annotation-create (width < 450px) {
  .ann-create-field { grid-template-columns: minmax(0, 1fr); gap: 5px; }
  .ann-category-actions { width: 40px; }
}
</style>
