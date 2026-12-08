<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  Check,
  ChevronsLeft,
  ChevronsRight,
  Edit3,
  Maximize2,
  SlidersHorizontal,
  Sparkles,
  X,
  ZoomIn,
  ZoomOut,
} from '@lucide/vue'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import Select from '@/shared/ui/components/Select.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import { useImageViewerViewport } from '@/shared/ui/image-viewer/useImageViewerViewport'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { useAnnotationText } from '../composables/useAnnotationText'
import AnnotationImage from '../components/AnnotationImage.vue'
import * as baseApi from '../services/annotation.service'
import * as api from '../services/auto-annotation.service'
import { candidateAnchor, obbTransform, polygonPoints } from '../services/candidate-geometry'
import '../annotations.css'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const { text, status } = useAnnotationText()

const jobId = computed(() => String(route.params.jobId ?? ''))
const runId = computed(() => String(route.params.runId ?? ''))

const job = ref<baseApi.AnnotationJob | null>(null)
const run = ref<api.AutoAnnotationRun | null>(null)
const rows = ref<api.AutoAnnotationSample[]>([])
const total = ref(0)
const offset = ref(0)
const limit = 20
const statusFilter = ref('')
const sortFilter = ref<api.AutoAnnotationSampleSort>('ordinal')
const categoryFilter = ref<string>('all')
const sampleId = ref('')
const queueCollapsed = ref(false)
const rightTab = ref<'candidates' | 'info'>('candidates')
const checked = ref<string[]>([])
const hoveredId = ref<string | null>(null)
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const imageUrl = ref('')
const bulkDialogOpen = ref(false)
const bulkCategory = ref<string>('all')
const bulkMinScore = ref<number>(0)
const bulkResult = ref<api.BulkDecideResponse | null>(null)

const viewportRef = ref<HTMLElement | null>(null)
let imageAbort: AbortController | undefined
let disposed = false

const canWrite = computed(() => session.hasScopes(['annotations:write']))

const currentSample = computed(
  () => rows.value.find(item => item.sample_id === sampleId.value) ?? rows.value[0] ?? null,
)
const currentIndex = computed(() =>
  currentSample.value ? rows.value.findIndex(item => item.sample_id === currentSample.value?.sample_id) : -1,
)

const imageWidth = computed(() => currentSample.value?.width ?? 0)
const imageHeight = computed(() => currentSample.value?.height ?? 0)

const {
  scale,
  imageFrameStyle,
  fitImage,
  showOriginalSize,
  zoomIn,
  zoomOut,
  startPan,
  handleWheel,
} = useImageViewerViewport({
  viewportRef,
  imageWidth,
  imageHeight,
})

const invScale = computed(() => 1 / Math.max(0.15, scale.value))

function formatCandidateScore(score: number | null) {
  return score === null || score === undefined
    ? text('未提供分数', 'No score')
    : `${(score * 100).toFixed(1)}%`
}

function candidateBadgeLabel(cand: api.AnnotationCandidate) {
  const name = categoryFor(cand.object.category_id)?.name ?? cand.model_label
  return cand.score === null || cand.score === undefined
    ? name
    : `${name} · ${Math.round(cand.score * 100)}%`
}

function candidateBadgeWidth(cand: api.AnnotationCandidate) {
  const label = candidateBadgeLabel(cand)
  return Math.max(68, label.length * 7.2 + 12) * invScale.value
}

const categoryMap = computed(
  () => new Map(job.value?.rules.categories.map(c => [c.id, c]) ?? []),
)

const statusOptions = computed(() => [
  { value: '', label: text('全部样本', 'All samples') },
  { value: 'pending', label: text('含待审候选', 'Pending review') },
  { value: 'zero_candidates', label: text('零候选', 'Zero candidates') },
  { value: 'succeeded', label: text('推理成功', 'Succeeded') },
  { value: 'failed', label: text('推理失败', 'Failed') },
])

const sortOptions = computed(() => [
  { value: 'ordinal', label: text('按样本序号', 'Sample order') },
  { value: 'lowest_confidence', label: text('低置信度优先', 'Lowest confidence first') },
  { value: 'most_candidates', label: text('候选数最多优先', 'Most candidates first') },
])

const categoryOptions = computed(() => [
  { value: 'all', label: text('全部类别', 'All classes') },
  ...(job.value?.rules.categories
    .filter(c => c.enabled)
    .map(c => ({ value: String(c.id), label: c.name })) ?? []),
])

const inspectorTabs = computed(() => [
  {
    id: 'candidates',
    label: text('候选列表', 'Candidates'),
    count: currentSample.value?.candidates.length,
  },
  { id: 'info', label: text('运行信息', 'Run info') },
])

const filteredCandidates = computed(() => {
  const list = currentSample.value?.candidates ?? []
  if (categoryFilter.value === 'all') return list
  const targetId = Number(categoryFilter.value)
  return list.filter(item => item.object.category_id === targetId)
})

const pendingCandidates = computed(() =>
  filteredCandidates.value.filter(item => item.state === 'pending'),
)

const draftObjects = computed(() => currentSample.value?.draft.objects ?? [])

function categoryFor(id: number) {
  return categoryMap.value.get(id)
}

function candidateStateLabel(state: string) {
  const map: Record<string, string> = {
    pending: text('待审阅', 'Pending'),
    accepted: text('已转草稿', 'Accepted'),
    rejected: text('已拒绝', 'Rejected'),
    stale: text('已失效', 'Stale'),
    succeeded: text('成功', 'Succeeded'),
    failed: text('失败', 'Failed'),
    cancelled: text('已取消', 'Cancelled'),
    queued: text('待处理', 'Queued'),
  }
  return map[state] ?? status(state)
}

function candidateStateTone(state: string): StatusBadgeTone {
  if (state === 'accepted' || state === 'succeeded') return 'success'
  if (state === 'stale' || state === 'cancelled') return 'warning'
  if (state === 'rejected' || state === 'failed') return 'danger'
  return 'info'
}

function toggleChecked(candidateId: string) {
  if (!canWrite.value) return
  if (checked.value.includes(candidateId)) {
    checked.value = checked.value.filter(id => id !== candidateId)
  } else {
    checked.value = [...checked.value, candidateId]
  }
}

async function load() {
  if (!jobId.value || !runId.value) return
  loading.value = true
  error.value = ''
  try {
    const [jobRes, runRes, pageRes] = await Promise.all([
      job.value?.id === jobId.value ? Promise.resolve(job.value) : baseApi.getJob(jobId.value),
      api.getRun(jobId.value, runId.value),
      api.runSamples(
        jobId.value,
        runId.value,
        offset.value,
        limit,
        statusFilter.value,
        ...(sortFilter.value !== 'ordinal' ? [sortFilter.value] : []),
      ),
    ])
    if (disposed) return
    job.value = jobRes
    run.value = runRes
    rows.value = pageRes.items
    total.value = pageRes.total
    const querySample = typeof route.query.sample === 'string' ? route.query.sample : ''
    if (querySample && rows.value.some(item => item.sample_id === querySample)) {
      sampleId.value = querySample
    } else if (!rows.value.some(item => item.sample_id === sampleId.value)) {
      sampleId.value = rows.value[0]?.sample_id ?? ''
    }
  } catch (cause) {
    if (!disposed) error.value = (cause as Error).message
  } finally {
    if (!disposed) loading.value = false
  }
}

async function loadSampleImage() {
  imageAbort?.abort()
  if (imageUrl.value) {
    URL.revokeObjectURL(imageUrl.value)
    imageUrl.value = ''
  }
  if (!currentSample.value || !jobId.value) return
  const controller = new AbortController()
  imageAbort = controller
  try {
    const blob = await baseApi.getImage(
      jobId.value,
      currentSample.value.sample_id,
      controller.signal,
    )
    if (!controller.signal.aborted && !disposed) {
      imageUrl.value = URL.createObjectURL(blob)
      requestAnimationFrame(() => fitImage())
    }
  } catch {
    if (!controller.signal.aborted && !disposed) imageUrl.value = ''
  }
}

function selectSample(nextId: string) {
  sampleId.value = nextId
  checked.value = []
}

function stepSample(delta: number) {
  if (currentIndex.value < 0) return
  const next = rows.value[currentIndex.value + delta]
  if (next) selectSample(next.sample_id)
}

async function decideIds(candidateIds: string[], action: 'accept' | 'reject') {
  const target = currentSample.value
  if (!target || !candidateIds.length || busy.value || !canWrite.value) return
  busy.value = true
  error.value = ''
  try {
    await api.decideCandidates(jobId.value, runId.value, target, candidateIds, action)
    checked.value = []
    await load()
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}

function openBulkDialog() {
  bulkCategory.value = categoryFilter.value
  bulkMinScore.value = 0
  bulkDialogOpen.value = true
}

async function confirmBulkAccept() {
  if (!run.value || busy.value || !canWrite.value) return
  busy.value = true
  error.value = ''
  bulkDialogOpen.value = false
  try {
    const summary = await api.bulkDecideCandidates(jobId.value, runId.value, {
      action: 'accept',
      category_id: bulkCategory.value === 'all' ? null : Number(bulkCategory.value),
      min_score: bulkMinScore.value > 0 ? bulkMinScore.value : null,
    })
    bulkResult.value = summary
    checked.value = []
    await load()
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}

async function markAsNegative() {
  const target = currentSample.value
  if (!target || !job.value || busy.value || !canWrite.value || target.draft.objects.length > 0) return
  busy.value = true
  error.value = ''
  try {
    const cleanDraft = JSON.parse(JSON.stringify(target.draft)) as baseApi.Draft
    cleanDraft.disposition = 'negative'
    cleanDraft.reason = ''
    await baseApi.saveDraft(
      jobId.value,
      target.sample_id,
      target.revision,
      job.value.rules_revision,
      cleanDraft,
    )
    await load()
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}

function openEditor(targetSampleId?: string) {
  const sid = targetSampleId || currentSample.value?.sample_id
  if (!sid) return
  void router.push(
    `/annotations/${encodeURIComponent(jobId.value)}/samples/${encodeURIComponent(sid)}`,
  )
}

function onKeydown(event: KeyboardEvent) {
  const tag = (event.target as HTMLElement | null)?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
  if (event.key === 'ArrowLeft') {
    event.preventDefault()
    stepSample(-1)
  } else if (event.key === 'ArrowRight') {
    event.preventDefault()
    stepSample(1)
  } else if (event.key === '[') {
    queueCollapsed.value = !queueCollapsed.value
  }
}

watch([jobId, runId], () => {
  offset.value = 0
  statusFilter.value = ''
  sortFilter.value = 'ordinal'
  checked.value = []
  bulkResult.value = null
  void load()
})
watch([offset, statusFilter, sortFilter], () => {
  checked.value = []
  void load()
})
watch(() => currentSample.value?.sample_id, () => {
  checked.value = []
  hoveredId.value = null
  void loadSampleImage()
})

if (typeof window !== 'undefined') window.addEventListener('keydown', onKeydown)
onBeforeUnmount(() => {
  disposed = true
  imageAbort?.abort()
  if (imageUrl.value) URL.revokeObjectURL(imageUrl.value)
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKeydown)
})
void load()
</script>

<template>
  <section class="ann-editor-page">
    <!-- 顶部栏 -->
    <header class="ann-editor-topbar annotation-panel">
      <div class="ann-editor-topbar__left">
        <Button
          size="sm"
          variant="ghost"
          @click="router.push(`/annotations/${encodeURIComponent(jobId)}/auto-label/runs/${encodeURIComponent(runId)}`)"
        >
          <ArrowLeft :size="15" />
          {{ text('返回运行详情', 'Back to run') }}
        </Button>
        <strong class="ann-editor-jobname">{{ job?.name || text('候选审阅', 'Candidate review') }}</strong>
        <span v-if="run" class="annotation-badge">{{ run.source.name }}</span>
        <span v-if="currentSample" class="ann-editor-filename">{{ currentSample.file_name }}</span>
        <span class="annotation-muted">{{ rows.length ? `${currentIndex + 1 + offset}/${total}` : `0/${total}` }}</span>
      </div>

      <div class="ann-editor-topbar__right">
        <Button
          v-if="canWrite && (run?.candidate_counts?.pending ?? 0) > 0"
          size="sm"
          variant="secondary"
          :disabled="busy"
          @click="openBulkDialog"
        >
          <Sparkles :size="14" />
          {{ text('接受筛选结果（转草稿）', 'Accept filtered to draft') }}
        </Button>
        <Button
          v-if="canWrite && pendingCandidates.length"
          size="sm"
          variant="primary"
          :disabled="busy"
          @click="decideIds(pendingCandidates.map(item => item.id), 'accept')"
        >
          <Check :size="14" />
          {{ text(`接受当前图全部 (${pendingCandidates.length})`, `Accept all (${pendingCandidates.length})`) }}
        </Button>
        <Button
          v-if="currentSample"
          size="sm"
          variant="ghost"
          @click="openEditor()"
        >
          <Edit3 :size="14" />
          {{ text('打开编辑器', 'Open editor') }}
        </Button>
      </div>
    </header>

    <InlineError :message="error || null" />

    <div v-if="bulkResult" class="ann-bulk-banner annotation-panel" role="status">
      <div class="ann-bulk-banner__main">
        <strong>
          {{
            text(
              `批量转草稿完成：写入 ${bulkResult.succeeded_samples} 张样本（${bulkResult.applied_candidates} 个候选），冲突 ${bulkResult.conflicted_samples} 张，跳过 ${bulkResult.skipped_samples} 张`,
              `Bulk accept complete: ${bulkResult.succeeded_samples} samples (${bulkResult.applied_candidates} candidates), ${bulkResult.conflicted_samples} conflicts, ${bulkResult.skipped_samples} skipped`,
            )
          }}
        </strong>
        <small v-if="bulkResult.conflicted_samples" class="annotation-muted">
          {{
            text(
              '冲突样本已受人工保护跳过：' +
                bulkResult.items
                  .filter(item => item.status === 'conflict')
                  .map(item => item.file_name)
                  .join('、'),
              'Conflicted samples preserved: ' +
                bulkResult.items
                  .filter(item => item.status === 'conflict')
                  .map(item => item.file_name)
                  .join(', '),
            )
          }}
        </small>
      </div>
      <Button size="sm" variant="ghost" @click="bulkResult = null">
        {{ text('关闭', 'Dismiss') }}
      </Button>
    </div>

    <!-- 主体三栏：左可折叠队列 + 中央叠加画布 + 右侧候选检查 -->
    <div class="ann-editor-body" :class="{ 'is-queue-collapsed': queueCollapsed }">
      <aside v-if="queueCollapsed" class="ann-queue-collapsed annotation-panel">
        <button
          type="button"
          class="ann-queue-expand-btn"
          :aria-label="text('展开样本队列', 'Expand queue')"
          @click="queueCollapsed = false"
        >
          <ChevronsRight :size="16" />
          <span class="ann-queue-collapsed__label">{{ text('队列', 'Queue') }}</span>
          <small>{{ total }}</small>
        </button>
      </aside>

      <aside v-else class="ann-queue annotation-panel">
        <header class="ann-queue__header">
          <strong>{{ text('审阅队列', 'Review queue') }} ({{ total }})</strong>
          <button
            type="button"
            class="ann-icon-btn"
            :aria-label="text('折叠样本队列', 'Collapse queue')"
            @click="queueCollapsed = true"
          >
            <ChevronsLeft :size="16" />
          </button>
        </header>

        <div class="ann-review-filters">
          <Select
            :model-value="statusFilter"
            floating
            :options="statusOptions"
            :aria-label="text('样本状态筛选', 'Sample status filter')"
            @update:model-value="statusFilter = String($event); offset = 0"
          />
          <Select
            :model-value="sortFilter"
            floating
            :options="sortOptions"
            :aria-label="text('队列排序', 'Queue sort')"
            @update:model-value="sortFilter = $event as api.AutoAnnotationSampleSort; offset = 0"
          />
          <Select
            :model-value="categoryFilter"
            floating
            :options="categoryOptions"
            :aria-label="text('类别筛选', 'Class filter')"
            @update:model-value="categoryFilter = String($event)"
          />
        </div>

        <div class="ann-queue__list">
          <button
            v-for="item in rows"
            :key="item.sample_id"
            type="button"
            class="ann-queue-item"
            :class="{ 'is-current': currentSample?.sample_id === item.sample_id }"
            @click="selectSample(item.sample_id)"
          >
            <AnnotationImage
              class="ann-queue-thumb"
              :job="jobId"
              :sample="item.sample_id"
              :alt="item.file_name"
            />
            <div class="ann-queue-item__meta">
              <strong :title="item.file_name">{{ item.file_name }}</strong>
              <div class="ann-queue-item__row">
                <span>#{{ (item.ordinal ?? 0) + 1 }}</span>
                <span v-if="item.min_score !== null && item.min_score !== undefined">
                  {{ text('最低', 'min') }} {{ Math.round(item.min_score * 100) }}%
                </span>
                <StatusBadge
                  :tone="candidateStateTone(item.state)"
                  :label="
                    item.state === 'failed'
                      ? text('失败', 'Failed')
                      : text(`${item.candidates.length} 候选`, `${item.candidates.length} cand`)
                  "
                />
              </div>
            </div>
          </button>
        </div>

        <div v-if="total > limit" class="ann-queue__pager">
          <Button size="sm" variant="ghost" :disabled="offset <= 0 || loading" @click="offset = Math.max(0, offset - limit)">
            {{ text('上一页', 'Prev') }}
          </Button>
          <Button size="sm" variant="ghost" :disabled="offset + rows.length >= total || loading" @click="offset += limit">
            {{ text('下一页', 'Next') }}
          </Button>
        </div>
      </aside>

      <!-- 中央预览与虚线候选对比画布 -->
      <section class="ann-editor-stage annotation-panel">
        <div class="ann-context-bar">
          <span class="ann-legend-item">
            <i class="ann-legend-line is-solid" />
            {{ text(`已有草稿 ${draftObjects.length}`, `Draft ${draftObjects.length}`) }}
          </span>
          <span class="ann-legend-item">
            <i class="ann-legend-line is-dashed" />
            {{ text(`待审候选 ${pendingCandidates.length}`, `Pending ${pendingCandidates.length}`) }}
          </span>
          <span v-if="job?.task_type === 'classification' && currentSample" class="annotation-muted">
            {{
              text(
                `当前草稿标签：${draftObjects[0] ? categoryFor(draftObjects[0].category_id)?.name ?? draftObjects[0].category_id : '无'}`,
                `Draft label: ${draftObjects[0] ? categoryFor(draftObjects[0].category_id)?.name ?? draftObjects[0].category_id : 'None'}`,
              )
            }}
          </span>
        </div>

        <div
          ref="viewportRef"
          class="ann-review-viewport"
          tabindex="0"
          @wheel.prevent="handleWheel"
          @mousedown="startPan"
        >
          <div v-if="currentSample && imageUrl" class="ann-review-frame" :style="imageFrameStyle">
            <img :src="imageUrl" :alt="currentSample.file_name" draggable="false" />
            <svg
              v-if="job?.task_type !== 'classification'"
              :viewBox="`0 0 ${currentSample.width} ${currentSample.height}`"
              class="ann-review-overlay"
            >
              <!-- 已有草稿：实线 -->
              <template v-for="obj in draftObjects" :key="obj.id">
                <g v-if="obj.polygons?.length">
                  <polygon
                    v-for="(poly, pIdx) in obj.polygons"
                    :key="`${obj.id}-${pIdx}`"
                    :points="polygonPoints(poly)"
                    fill="rgb(16 185 129 / 0.12)"
                    :stroke="categoryFor(obj.category_id)?.color || '#10b981'"
                    stroke-width="2"
                    vector-effect="non-scaling-stroke"
                  />
                </g>
                <g v-else-if="obj.bbox">
                  <rect
                    :x="obj.bbox[0]"
                    :y="obj.bbox[1]"
                    :width="obj.bbox[2]"
                    :height="obj.bbox[3]"
                    :transform="obbTransform(obj)"
                    fill="none"
                    :stroke="categoryFor(obj.category_id)?.color || '#10b981'"
                    stroke-width="2"
                    vector-effect="non-scaling-stroke"
                  />
                  <template v-if="job?.task_type === 'pose' && obj.keypoints?.length">
                    <line
                      v-for="([a, b], edgeIdx) in job.rules.skeleton"
                      :key="`${obj.id}-edge-${edgeIdx}`"
                      v-show="obj.keypoints[a]?.[2] && obj.keypoints[b]?.[2]"
                      :x1="obj.keypoints[a]?.[0] ?? 0"
                      :y1="obj.keypoints[a]?.[1] ?? 0"
                      :x2="obj.keypoints[b]?.[0] ?? 0"
                      :y2="obj.keypoints[b]?.[1] ?? 0"
                      :stroke="categoryFor(obj.category_id)?.color || '#10b981'"
                      stroke-width="1.5"
                      vector-effect="non-scaling-stroke"
                    />
                    <circle
                      v-for="([kx, ky, kv], kpIdx) in obj.keypoints"
                      :key="`${obj.id}-kp-${kpIdx}`"
                      v-show="kv > 0"
                      :cx="kx"
                      :cy="ky"
                      :r="4 * invScale"
                      :fill="kv === 2 ? (categoryFor(obj.category_id)?.color || '#10b981') : 'transparent'"
                      :stroke="categoryFor(obj.category_id)?.color || '#10b981'"
                      stroke-width="2"
                      vector-effect="non-scaling-stroke"
                    />
                  </template>
                </g>
              </template>
              <!-- 候选对象：虚线 + 标签 + 分数 -->
              <template v-for="cand in filteredCandidates" :key="cand.id">
                <g
                  v-if="cand.object.bbox || cand.object.polygons?.length"
                  class="ann-cand-shape"
                  :class="{ 'is-highlighted': hoveredId === cand.id || checked.includes(cand.id) }"
                  @click.stop="toggleChecked(cand.id)"
                  @mouseenter="hoveredId = cand.id"
                  @mouseleave="hoveredId = null"
                >
                  <template v-if="cand.object.polygons?.length">
                    <polygon
                      v-for="(poly, pIdx) in cand.object.polygons"
                      :key="`${cand.id}-${pIdx}`"
                      :points="polygonPoints(poly)"
                      :fill="hoveredId === cand.id || checked.includes(cand.id) ? 'rgb(59 130 246 / 0.22)' : 'rgb(59 130 246 / 0.08)'"
                      :stroke="categoryFor(cand.object.category_id)?.color || '#3b82f6'"
                      :stroke-width="hoveredId === cand.id || checked.includes(cand.id) ? 3 : 2"
                      :stroke-dasharray="cand.state === 'accepted' ? undefined : '6 4'"
                      vector-effect="non-scaling-stroke"
                    />
                  </template>
                  <rect
                    v-else-if="cand.object.bbox"
                    :x="cand.object.bbox[0]"
                    :y="cand.object.bbox[1]"
                    :width="cand.object.bbox[2]"
                    :height="cand.object.bbox[3]"
                    :transform="obbTransform(cand.object)"
                    :fill="hoveredId === cand.id || checked.includes(cand.id) ? 'rgb(59 130 246 / 0.14)' : 'transparent'"
                    :stroke="categoryFor(cand.object.category_id)?.color || '#3b82f6'"
                    :stroke-width="hoveredId === cand.id || checked.includes(cand.id) ? 3 : 2"
                    :stroke-dasharray="cand.state === 'accepted' ? undefined : '6 4'"
                    vector-effect="non-scaling-stroke"
                  />
                  <template v-if="job?.task_type === 'pose' && cand.object.keypoints?.length">
                    <line
                      v-for="([a, b], edgeIdx) in job.rules.skeleton"
                      :key="`${cand.id}-edge-${edgeIdx}`"
                      v-show="cand.object.keypoints[a]?.[2] && cand.object.keypoints[b]?.[2]"
                      :x1="cand.object.keypoints[a]?.[0] ?? 0"
                      :y1="cand.object.keypoints[a]?.[1] ?? 0"
                      :x2="cand.object.keypoints[b]?.[0] ?? 0"
                      :y2="cand.object.keypoints[b]?.[1] ?? 0"
                      :stroke="categoryFor(cand.object.category_id)?.color || '#3b82f6'"
                      stroke-width="1.5"
                      vector-effect="non-scaling-stroke"
                    />
                    <circle
                      v-for="([kx, ky, kv], kpIdx) in cand.object.keypoints"
                      :key="`${cand.id}-kp-${kpIdx}`"
                      v-show="kv > 0"
                      :cx="kx"
                      :cy="ky"
                      :r="4 * invScale"
                      :fill="kv === 2 ? (categoryFor(cand.object.category_id)?.color || '#3b82f6') : 'transparent'"
                      :stroke="categoryFor(cand.object.category_id)?.color || '#3b82f6'"
                      stroke-width="2"
                      vector-effect="non-scaling-stroke"
                    />
                  </template>
                  <template v-if="candidateAnchor(cand.object)">
                    <rect
                      :x="candidateAnchor(cand.object)![0]"
                      :y="candidateAnchor(cand.object)![1] < 22 * invScale ? candidateAnchor(cand.object)![1] + 2 * invScale : candidateAnchor(cand.object)![1] - 20 * invScale"
                      :width="candidateBadgeWidth(cand)"
                      :height="18 * invScale"
                      :rx="4 * invScale"
                      :fill="categoryFor(cand.object.category_id)?.color || '#3b82f6'"
                    />
                    <text
                      :x="candidateAnchor(cand.object)![0] + 6 * invScale"
                      :y="candidateAnchor(cand.object)![1] < 22 * invScale ? candidateAnchor(cand.object)![1] + 15 * invScale : candidateAnchor(cand.object)![1] - 6.5 * invScale"
                      fill="#ffffff"
                      :font-size="11.5 * invScale"
                      font-weight="600"
                    >
                      {{ candidateBadgeLabel(cand) }}
                    </text>
                  </template>
                </g>
              </template>
            </svg>
          </div>
          <EmptyState
            v-else
            style="margin: auto"
            :title="rows.length ? text('正在加载样本图像…', 'Loading sample image…') : text('当前筛选下没有可审阅样本', 'No samples match filter')"
          />
        </div>

        <footer class="ann-editor-bottombar">
          <div class="ann-row-actions">
            <Button size="sm" variant="secondary" :disabled="currentIndex <= 0" @click="stepSample(-1)">
              {{ text('上一张', 'Previous') }}
            </Button>
            <Button size="sm" variant="secondary" :disabled="currentIndex < 0 || currentIndex >= rows.length - 1" @click="stepSample(1)">
              {{ text('下一张', 'Next') }}
            </Button>
            <Button size="sm" variant="ghost" @click="fitImage">
              <Maximize2 :size="14" />
              {{ text('适应窗口', 'Fit') }}
            </Button>
            <Button size="sm" variant="ghost" @click="showOriginalSize">1:1</Button>
            <Button size="sm" variant="ghost" :aria-label="text('缩小', 'Zoom out')" @click="zoomOut">
              <ZoomOut :size="14" />
            </Button>
            <span class="ann-zoom-label">{{ Math.round(scale * 100) }}%</span>
            <Button size="sm" variant="ghost" :aria-label="text('放大', 'Zoom in')" @click="zoomIn">
              <ZoomIn :size="14" />
            </Button>
          </div>
          <span v-if="currentSample" class="annotation-muted">
            {{ currentSample.width }} × {{ currentSample.height }} · {{ text(`草稿修订 r${currentSample.revision}`, `Draft r${currentSample.revision}`) }}
          </span>
        </footer>
      </section>

      <!-- 右侧候选检查与零候选处置面板 -->
      <aside class="ann-right-panel annotation-panel">
        <TabList
          v-model="rightTab"
          :tabs="inspectorTabs"
          :label="text('候选审阅面板', 'Candidate panel')"
          variant="underline"
          class="ann-right-panel__tabs"
        />

        <div class="ann-right-panel__body">
          <template v-if="rightTab === 'candidates' && currentSample">
            <div v-if="currentSample.state === 'failed'" class="ann-panel-block ann-error-box">
              <strong>{{ text('推理执行失败', 'Sample failed') }}</strong>
              <p>{{ currentSample.error || text('该样本未能完成推理', 'Prediction failed for this sample') }}</p>
              <Button size="sm" variant="secondary" @click="openEditor()">
                {{ text('转人工标注', 'Annotate manually') }}
              </Button>
            </div>

            <div
              v-else-if="currentSample.state === 'succeeded' && currentSample.candidates.length === 0"
              class="ann-panel-block"
            >
              <InlineMessage
                tone="warning"
                :title="text('模型未发现目标（0 个候选）', 'No candidates found (0)')"
                :message="text('模型未返回满足阈值的候选，需人工确认是否为无目标样本。', 'Model returned no predictions. Confirm manually whether this image has objects.')"
              />
              <div class="ann-zero-actions">
                <Button size="sm" variant="primary" @click="openEditor()">
                  <Edit3 :size="14" />
                  {{ text('人工标注', 'Annotate manually') }}
                </Button>
                <Button
                  v-if="canWrite"
                  size="sm"
                  variant="secondary"
                  :disabled="busy || draftObjects.length > 0 || currentSample.draft.disposition === 'negative'"
                  @click="markAsNegative"
                >
                  {{
                    currentSample.draft.disposition === 'negative'
                      ? text('已标为无目标', 'Marked negative')
                      : text('标为无目标（空图）', 'Mark no objects')
                  }}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  @click="router.push(`/annotations/${encodeURIComponent(jobId)}/auto-label`)"
                >
                  <SlidersHorizontal :size="14" />
                  {{ text('调整配置并重跑', 'Adjust & rerun') }}
                </Button>
              </div>
            </div>

            <template v-else>
              <div v-if="canWrite && pendingCandidates.length" class="ann-cand-toolbar">
                <Button
                  size="sm"
                  variant="ghost"
                  @click="checked = pendingCandidates.map(item => item.id)"
                >
                  {{ text('全选待审', 'Select pending') }}
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  :disabled="!checked.length || busy"
                  @click="decideIds(checked, 'accept')"
                >
                  {{ text(`接受所选 (${checked.length})`, `Accept (${checked.length})`) }}
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  :disabled="!checked.length || busy"
                  @click="decideIds(checked, 'reject')"
                >
                  {{ text('拒绝所选', 'Reject') }}
                </Button>
              </div>

              <div class="ann-cand-list">
                <article
                  v-for="(cand, idx) in filteredCandidates"
                  :key="cand.id"
                  class="ann-cand-card"
                  :class="{ 'is-active': hoveredId === cand.id || checked.includes(cand.id) }"
                  @mouseenter="hoveredId = cand.id"
                  @mouseleave="hoveredId = null"
                >
                  <div class="ann-cand-card__top">
                    <label class="ann-check-inline">
                      <input
                        v-if="canWrite && cand.state === 'pending'"
                        v-model="checked"
                        type="checkbox"
                        :value="cand.id"
                      />
                      <span
                        class="ann-color-dot"
                        :style="{ background: categoryFor(cand.object.category_id)?.color || '#3b82f6' }"
                      />
                      <strong>{{ categoryFor(cand.object.category_id)?.name || cand.model_label }} #{{ idx + 1 }}</strong>
                    </label>
                    <StatusBadge
                      :tone="candidateStateTone(cand.state)"
                      :label="candidateStateLabel(cand.state)"
                    />
                  </div>
                  <div class="ann-cand-card__meta">
                    <span>{{ cand.model_label }} · {{ formatCandidateScore(cand.score) }}</span>
                    <div v-if="canWrite && cand.state === 'pending'" class="ann-row-actions">
                      <button
                        type="button"
                        class="ann-mini-btn is-ok"
                        :title="text('接受并写入草稿', 'Accept to draft')"
                        :disabled="busy"
                        @click="decideIds([cand.id], 'accept')"
                      >
                        <Check :size="13" />
                      </button>
                      <button
                        type="button"
                        class="ann-mini-btn is-bad"
                        :title="text('拒绝候选', 'Reject')"
                        :disabled="busy"
                        @click="decideIds([cand.id], 'reject')"
                      >
                        <X :size="13" />
                      </button>
                    </div>
                  </div>
                </article>
              </div>
            </template>
          </template>

          <template v-else-if="rightTab === 'info' && run">
            <dl class="ann-kv-list">
              <template v-if="run.source.kind === 'workflow-app'">
                <div><dt>{{ text('应用名称', 'Workflow App') }}</dt><dd>{{ run.source.name }}</dd></div>
                <div><dt>{{ text('应用版本', 'Version') }}</dt><dd>{{ run.source.display_version || run.source.workflow_app_version_id || '—' }}</dd></div>
                <div><dt>{{ text('图像输入', 'Image input') }}</dt><dd>{{ run.image_input || '—' }}</dd></div>
                <div><dt>{{ text('输出结果', 'Output') }}</dt><dd>{{ run.output_binding || '—' }}</dd></div>
              </template>
              <template v-else>
                <div><dt>{{ text('部署名称', 'Deployment') }}</dt><dd>{{ run.source.name }}</dd></div>
                <div><dt>{{ text('模型版本', 'Version') }}</dt><dd>{{ run.source.model_version_id }}</dd></div>
                <div><dt>{{ text('推理后端', 'Backend') }}</dt><dd>{{ run.source.backend }}</dd></div>
              </template>
              <div><dt>{{ text('阈值', 'Threshold') }}</dt><dd>{{ run.score_threshold ?? text('未限制', 'None') }}</dd></div>
              <div><dt>{{ text('运行状态', 'Status') }}</dt><dd>{{ candidateStateLabel(run.state) }}</dd></div>
              <div><dt>{{ text('创建时间', 'Created') }}</dt><dd>{{ formatSystemDateTime(run.created_at, 'minutes') }}</dd></div>
            </dl>
          </template>
        </div>
      </aside>
    </div>

    <ConfirmDialog
      v-if="bulkDialogOpen"
      :title="text('接受筛选候选并写入草稿', 'Accept filtered candidates to draft')"
      :confirm-label="text('确认一键转草稿', 'Accept to draft')"
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="primary"
      @confirm="confirmBulkAccept"
      @cancel="bulkDialogOpen = false"
    >
      <div class="ann-bulk-dialog">
        <p class="annotation-muted">
          {{
            text(
              '满足以下条件的待审候选将写入各样本草稿，不自动通过复核；已存在人工修改或跳过/复核中的样本会自动隔离跳过。',
              'Matching pending candidates will be written to sample drafts (never auto-approved). Manually edited or locked samples will be preserved safely.',
            )
          }}
        </p>
        <label class="field">
          <span>{{ text('目标类别范围', 'Target class scope') }}</span>
          <Select
            :model-value="bulkCategory"
            floating
            :options="categoryOptions"
            :aria-label="text('批量接受类别筛选', 'Bulk accept category filter')"
            @update:model-value="bulkCategory = String($event)"
          />
        </label>
        <label class="field">
          <span>{{ text('最低分数过滤（0 表示不额外限制）', 'Minimum score filter') }}</span>
          <input
            v-model.number="bulkMinScore"
            type="number"
            min="0"
            max="1"
            step="0.05"
            :aria-label="text('批量接受最低分数', 'Bulk accept min score')"
          />
        </label>
      </div>
    </ConfirmDialog>
  </section>
</template>

<style scoped>
.ann-editor-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  gap: 10px;
  overflow: hidden;
  padding: 12px;
  box-sizing: border-box;
}
.ann-editor-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 6px 10px;
}
.ann-editor-topbar__left,
.ann-editor-topbar__right {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}
.ann-editor-jobname {
  font-size: 14px;
  font-weight: 650;
  color: var(--am-text-strong);
  max-width: 220px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-editor-filename {
  padding: 2px 8px;
  border: 1px solid var(--am-border);
  border-radius: 5px;
  background: var(--am-surface-muted);
  font-size: 12px;
  max-width: 220px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-editor-body {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr) 288px;
  gap: 10px;
  flex: 1;
  min-height: 0;
}
.ann-editor-body.is-queue-collapsed {
  grid-template-columns: 42px minmax(0, 1fr) 288px;
}
.ann-queue-collapsed {
  display: flex;
  align-items: stretch;
  padding: 4px;
  min-height: 0;
}
.ann-queue-expand-btn {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: flex-start;
  gap: 10px;
  width: 100%;
  padding: 10px 4px;
  border: 0;
  border-radius: var(--am-radius-sm);
  background: transparent;
  color: var(--am-text);
  cursor: pointer;
}
.ann-queue-expand-btn:hover {
  background: var(--am-hover-surface);
}
.ann-queue-collapsed__label {
  writing-mode: vertical-rl;
  font-size: 12px;
  font-weight: 600;
  color: var(--am-text-muted);
}
.ann-queue {
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr) auto;
  padding: 0;
  min-height: 0;
  overflow: hidden;
}
.ann-queue__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 10px 8px;
  font-size: 13px;
}
.ann-icon-btn {
  width: 26px;
  height: 26px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--am-text-muted);
  cursor: pointer;
}
.ann-queue__list {
  overflow-y: auto;
  padding: 6px;
  display: grid;
  align-content: start;
  gap: 6px;
}
.ann-queue-item {
  display: grid;
  grid-template-columns: 52px minmax(0, 1fr);
  gap: 8px;
  align-items: center;
  padding: 6px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface);
  text-align: left;
  cursor: pointer;
}
.ann-queue-item:hover {
  background: var(--am-hover-surface);
}
.ann-queue-item.is-current {
  border-color: var(--am-brand-primary);
  background: var(--am-row-selected);
}
.ann-queue-thumb {
  width: 52px;
  height: 40px;
  border-radius: 4px;
  overflow: hidden;
  background: var(--am-surface-muted);
}
.ann-queue-thumb :deep(img) {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.ann-queue-item__meta {
  display: grid;
  gap: 4px;
  min-width: 0;
  font-size: 12px;
}
.ann-queue-item__meta strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ann-queue-item__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  font-size: 11px;
  color: var(--am-text-muted);
}
.ann-editor-stage {
  display: grid;
  grid-template-rows: auto minmax(200px, 1fr) auto;
  gap: 8px;
  min-height: 0;
  min-width: 0;
  padding: 8px;
}
.ann-editor-bottombar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 6px 10px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  background: var(--am-surface);
  font-size: 12px;
}
.ann-bulk-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  background: color-mix(in srgb, var(--am-brand-primary) 8%, var(--am-surface));
  border-color: color-mix(in srgb, var(--am-brand-primary) 28%, var(--am-border));
}
.ann-bulk-banner__main {
  display: grid;
  gap: 3px;
  font-size: 13px;
}
.ann-review-filters {
  display: grid;
  gap: 8px;
  padding: 0 10px 8px;
}
.ann-queue__pager {
  display: flex;
  justify-content: space-between;
  padding: 6px 10px;
  border-top: 1px solid var(--am-border);
}
.ann-review-viewport {
  position: relative;
  flex: 1;
  min-height: 0;
  overflow: hidden;
  display: flex;
  background: var(--am-canvas-bg, var(--am-surface-muted));
  border: 1px solid var(--am-border);
  border-radius: 8px;
  cursor: grab;
}
.ann-review-frame {
  position: absolute;
  top: 50%;
  left: 50%;
  transform-origin: center center;
}
.ann-review-frame img {
  display: block;
  width: 100%;
  height: 100%;
  user-select: none;
}
.ann-review-overlay {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}
.ann-cand-shape {
  cursor: pointer;
}
.ann-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-legend-line {
  width: 18px;
  height: 0;
  border-top: 2px solid #10b981;
}
.ann-legend-line.is-dashed {
  border-top-color: #3b82f6;
  border-top-style: dashed;
}
.ann-zoom-label {
  min-width: 44px;
  text-align: center;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.ann-right-panel {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  padding: 0;
  min-height: 0;
  overflow: hidden;
}
.ann-right-panel__tabs {
  padding: 4px 8px 0;
  border-bottom: 1px solid var(--am-border);
  width: 100%;
  box-sizing: border-box;
  overflow: hidden;
}
.ann-right-panel__tabs :deep(.local-tabs--underline) {
  display: flex;
  width: 100%;
  gap: 2px;
  overflow-x: visible;
}
.ann-right-panel__tabs :deep(.local-tabs__tab) {
  flex: 1 1 0;
  min-width: 0;
  min-height: 40px;
  padding-inline: 6px;
}
.ann-right-panel__body {
  overflow-y: auto;
  overflow-x: hidden;
  padding: 12px;
  display: grid;
  align-content: start;
  gap: 10px;
}
.ann-cand-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.ann-cand-list {
  display: grid;
  gap: 8px;
}
.ann-cand-card {
  display: grid;
  gap: 6px;
  padding: 8px 10px;
  border: 1px solid var(--am-border);
  border-radius: 8px;
  background: var(--am-surface-muted);
}
.ann-cand-card.is-active {
  border-color: var(--am-brand-primary);
  background: color-mix(in srgb, var(--am-brand-primary) 8%, var(--am-surface));
}
.ann-cand-card__top,
.ann-cand-card__meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
}
.ann-check-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  cursor: pointer;
}
.ann-mini-btn {
  width: 24px;
  height: 24px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--am-border);
  border-radius: 6px;
  background: var(--am-surface);
  cursor: pointer;
}
.ann-mini-btn.is-ok { color: #059669; }
.ann-mini-btn.is-bad { color: #dc2626; }
.ann-zero-actions {
  display: grid;
  gap: 8px;
}
.ann-kv-list {
  display: grid;
  gap: 8px;
  margin: 0;
}
.ann-kv-list > div {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
}
.ann-kv-list dt { color: var(--am-text-muted); }
.ann-kv-list dd { margin: 0; font-weight: 500; text-align: right; word-break: break-all; }
.ann-bulk-dialog {
  display: grid;
  gap: 12px;
}
@media (max-width: 1440px) {
  .ann-editor-body {
    grid-template-columns: 200px minmax(0, 1fr) 268px;
  }
  .ann-editor-body.is-queue-collapsed {
    grid-template-columns: 42px minmax(0, 1fr) 268px;
  }
}
@media (max-width: 1080px) {
  .ann-editor-body {
    grid-template-columns: 184px minmax(0, 1fr) 248px;
  }
  .ann-editor-body.is-queue-collapsed {
    grid-template-columns: 42px minmax(0, 1fr) 248px;
  }
}
@media (max-width: 820px) {
  .ann-editor-body,
  .ann-editor-body.is-queue-collapsed {
    grid-template-columns: minmax(0, 1fr) 248px;
  }
  .ann-editor-body > :first-child {
    display: none;
  }
}
</style>
