<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  Database,
  Layers,
  LayoutGrid,
  List,
  Pencil,
  Play,
  RefreshCw,
  Save,
  ShieldCheck,
  Sparkles,
} from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useSessionStore } from '@/app/stores/session.store'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import Select from '@/shared/ui/components/Select.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import TabList from '@/shared/ui/navigation/TabList.vue'
import { apiRequest } from '@/shared/api/http-client'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import * as api from '../services/annotation.service'
import { lastSample } from '../services/last-sample'
import AnnotationImage from '../components/AnnotationImage.vue'
import AnnotationRulesPanel from '../components/AnnotationRulesPanel.vue'
import AnnotationVersionsPanel from '../components/AnnotationVersionsPanel.vue'
import AutoAnnotationPanel from '../components/AutoAnnotationPanel.vue'
import AnnotationHandoffDrawer from '../components/AnnotationHandoffDrawer.vue'
import AnnotationQualityDrawer from '../components/AnnotationQualityDrawer.vue'
import ConvertToSemanticDialog from '../components/ConvertToSemanticDialog.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import '../annotations.css'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const feedback = useFeedbackStore()
const { text, status, typeName } = useAnnotationText()

const jobId = computed(() => String(route.params.jobId))
const job = ref<api.AnnotationJob | null>(null)
const samples = ref<api.AnnotationSample[]>([])
const records = ref<Awaited<ReturnType<typeof api.listRecords>>['items']>([])
const error = ref('')
const loading = ref(false)
const busy = ref(false)
const filter = ref('')
const sampleQuery = ref('')
const appliedSampleQuery = ref('')
const sampleSort = ref<'ordinal_asc' | 'ordinal_desc' | 'name_asc' | 'name_desc' | 'status'>('ordinal_asc')
const viewMode = ref<'grid' | 'list'>('grid')
const offset = ref(0)
const limit = ref(40)
const total = ref(0)
const activeTask = ref('')
const progress = ref<number | null>(null)
const openingEditor = ref(false)

function resolveInitialTab() {
  if (route.path.endsWith('/versions')) return 'versions'
  if (route.path.endsWith('/rules')) return 'rules'
  if (route.path.endsWith('/auto-label')) return 'auto'
  if (route.path.endsWith('/records')) return 'records'
  return String(route.query.tab || 'samples')
}

const tab = ref(resolveInitialTab())
watch(
  () => [route.path, route.query.tab],
  () => {
    tab.value = resolveInitialTab()
  },
)

const saveDialogOpen = ref(false)
const handoffOpen = ref(false)
const qualityOpen = ref(false)
const convertSemanticOpen = ref(false)
const description = ref('')
const restoreTarget = ref<api.AnnotationVersion | null>(null)
const versionsRefresh = ref(0)

const selectedSamples = ref<string[]>([])
const selectedTargets = new Map<string, number>()
watch(selectedSamples, ids => {
  for (const item of samples.value) {
    if (ids.includes(item.id) && !selectedTargets.has(item.id)) {
      selectedTargets.set(item.id, item.revision)
    }
  }
  for (const id of selectedTargets.keys()) {
    if (!ids.includes(id)) selectedTargets.delete(id)
  }
})

const batchRequest = ref<api.BatchReviewRequest | null>(null)
const batchPreview = ref<Awaited<ReturnType<typeof api.batchReview>> | null>(null)
const batchAction = ref<api.BatchReviewRequest['action']>(
  session.hasScopes(['annotations:review']) ? 'approve' : 'submit',
)
const batchReason = ref('')

const writable = computed(() => session.hasScopes(['annotations:write']))
const reviewable = computed(() => session.hasScopes(['annotations:review']))
const publishable = computed(() => session.hasScopes(['annotations:publish', 'datasets:write']))
const canRun = computed(
  () =>
    session.hasScopes(['annotations:read', 'annotations:run']) &&
    (session.hasScopes(['models:read']) || session.hasScopes(['workflows:read'])),
)

const tabs = computed(() => [
  { id: 'samples', label: text('样本', 'Samples'), count: totalSamplesCount.value || undefined },
  {
    id: 'auto',
    label: text('自动标注', 'Auto annotation'),
    disabled:
      job.value?.state !== 'available' ||
      !['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(job.value.task_type),
  },
  { id: 'rules', label: text('类别与规则', 'Classes & rules'), count: job.value?.rules.categories.length },
  { id: 'versions', label: text('版本', 'Versions') },
  { id: 'records', label: text('记录', 'Records') },
])

const totalSamplesCount = computed(() =>
  job.value ? Object.values(job.value.counts).reduce((a, b) => a + b, 0) : 0,
)

const statusTabs = computed(() => [
  { id: '', label: text('全部', 'All'), count: totalSamplesCount.value },
  ...['unannotated', 'draft', 'pending_review', 'approved', 'returned', 'skipped'].map(s => ({
    id: s,
    label: status(s),
    count: job.value?.counts[s] ?? 0,
  })),
])

const sortOptions = computed(() => [
  { value: 'ordinal_asc', label: text('按序号正序', 'Order ascending') },
  { value: 'ordinal_desc', label: text('按序号倒序', 'Order descending') },
  { value: 'name_asc', label: text('按文件名 A–Z', 'Filename A–Z') },
  { value: 'name_desc', label: text('按文件名 Z–A', 'Filename Z–A') },
  { value: 'status', label: text('按样本状态', 'By status') },
])

let dialogRequestId = crypto.randomUUID()
let epoch = 0
let timer: ReturnType<typeof setTimeout> | undefined
let searchTimer: ReturnType<typeof setTimeout> | undefined

async function load() {
  const ticket = ++epoch
  error.value = ''
  loading.value = true
  try {
    const value = await api.getJob(jobId.value)
    if (ticket !== epoch) return
    job.value = value
    if (value.preparation && ['queued', 'running', 'paused'].includes(value.preparation.state) && !activeTask.value) {
      void poll(value.preparation.task_id)
    }
    if (tab.value === 'samples') {
      const page = await api.listSamples(value.id, filter.value, offset.value, {
        q: appliedSampleQuery.value,
        sort: sampleSort.value,
        limit: limit.value,
      })
      if (ticket === epoch) {
        samples.value = page.items
        total.value = page.total
      }
    }
    if (tab.value === 'versions') versionsRefresh.value++
    if (tab.value === 'records') {
      const result = await api.listRecords(value.id)
      if (ticket === epoch) records.value = result.items
    }
  } catch (e) {
    if (ticket === epoch) error.value = (e as Error).message
  } finally {
    if (ticket === epoch) loading.value = false
  }
}

async function poll(task: string) {
  clearTimeout(timer)
  activeTask.value = task
  try {
    const operation = await apiRequest<{ state: string; error: string | null; progress: { percent?: number } }>(
      `${api.jobPath(jobId.value)}/operations/${encodeURIComponent(task)}`,
    )
    progress.value = operation.progress?.percent ?? null
    if (['succeeded', 'failed', 'timed_out', 'cancelled'].includes(operation.state)) {
      activeTask.value = ''
      await load()
      if (operation.error) error.value = operation.error
      else feedback.success(text('后台操作已完成', 'Operation completed'))
      return
    }
    timer = setTimeout(() => void poll(task), 1000)
  } catch (e) {
    activeTask.value = ''
    error.value = (e as Error).message
  }
}

watch([jobId, tab, filter, appliedSampleQuery, sampleSort, offset, limit], () => void load(), { immediate: true })
watch([saveDialogOpen, restoreTarget, description], () => {
  dialogRequestId = crypto.randomUUID()
})
watch([filter, appliedSampleQuery, sampleSort, jobId], () => {
  offset.value = 0
  selectedSamples.value = []
  selectedTargets.clear()
})
watch(sampleQuery, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    appliedSampleQuery.value = sampleQuery.value.trim()
  }, 240)
})
watch([batchAction, batchReason], () => {
  batchPreview.value = null
  batchRequest.value = null
})

if (typeof route.query.task === 'string') void poll(route.query.task)
onBeforeUnmount(() => {
  epoch++
  clearTimeout(timer)
  clearTimeout(searchTimer)
})

function switchTab(nextTab: string) {
  tab.value = nextTab
  const nextQuery = { ...route.query }
  delete nextQuery.tab
  const targetPath =
    nextTab === 'samples'
      ? `/annotations/${encodeURIComponent(jobId.value)}`
      : nextTab === 'auto'
        ? `/annotations/${encodeURIComponent(jobId.value)}/auto-label`
        : `/annotations/${encodeURIComponent(jobId.value)}/${nextTab}`
  void router.replace({ path: targetPath, query: nextQuery })
}

function selectPageSamples() {
  const next = new Set(selectedSamples.value)
  for (const s of samples.value) {
    if (next.size >= 100) break
    next.add(s.id)
    selectedTargets.set(s.id, s.revision)
  }
  selectedSamples.value = [...next]
}

const allPageSelected = computed(() =>
  samples.value.length > 0 && samples.value.every(s => selectedSamples.value.includes(s.id)),
)

function toggleSelectPage() {
  if (allPageSelected.value) {
    const pageIds = new Set(samples.value.map(s => s.id))
    selectedSamples.value = selectedSamples.value.filter(id => !pageIds.has(id))
    return
  }
  selectPageSamples()
}

function clearSelection() {
  selectedSamples.value = []
  selectedTargets.clear()
}

async function continueAnnotation() {
  if (!job.value || openingEditor.value) return
  openingEditor.value = true
  try {
    const pendingStatus = ['returned', 'draft', 'unannotated'].find(s => job.value!.counts[s])
    const remembered = filter.value ? '' : lastSample(session.currentUser?.principal_id, job.value.project_id, job.value.id)
    const sampleId =
      remembered ||
      samples.value[0]?.id ||
      (await api.listSamples(job.value.id, filter.value || pendingStatus, 0, { limit: 1 })).items[0]?.id
    if (sampleId) {
      await openSampleEditor(sampleId)
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    openingEditor.value = false
  }
}

function openSampleEditor(sampleId: string) {
  return router.push({
    path: `/annotations/${encodeURIComponent(jobId.value)}/samples/${encodeURIComponent(sampleId)}`,
    ...(filter.value ? { query: { status: filter.value } } : {}),
  })
}

function openSampleReview(sampleId: string) {
  return router.push({
    path: `/annotations/${encodeURIComponent(jobId.value)}/review`,
    query: { sample: sampleId },
  })
}

function sourceSummary(current: api.AnnotationJob & { source: { source_job_name?: string } }) {
  if (current.source.kind === 'image_batch') return text('未标注图片 ZIP', 'Image ZIP')
  if (current.source.kind === 'instance_segmentation_conversion') {
    return current.source.source_job_name
      ? `${text('实例分割转换', 'Instance -> semantic')} · ${current.source.source_job_name}`
      : text('实例分割转换', 'Instance -> semantic')
  }
  const name = current.source.dataset_id || text('数据集', 'Dataset')
  return current.source.version_number ? `${name} v${current.source.version_number}` : name
}

function jobStatusTone(stateValue: string): StatusBadgeTone {
  if (stateValue === 'available') return 'success'
  if (stateValue === 'preparing') return 'info'
  if (stateValue.startsWith('preparation_')) return 'danger'
  return 'neutral'
}

function sampleBadgeTone(sampleStatus: string): StatusBadgeTone {
  if (sampleStatus === 'approved') return 'success'
  if (sampleStatus === 'pending_review' || sampleStatus === 'draft') return 'warning'
  if (sampleStatus === 'returned') return 'danger'
  return 'neutral'
}

function pendingSamplesCount(current: api.AnnotationJob) {
  return ['unannotated', 'draft', 'returned'].reduce((sum, key) => sum + (current.counts[key] ?? 0), 0)
}

function handoffMenuLabel(taskTypeValue: api.AnnotationType) {
  if (taskTypeValue === 'obb') return text('外部 YOLO-OBB 交接', 'External YOLO-OBB handoff')
  if (taskTypeValue === 'semantic-segmentation') return text('外部语义掩膜交接', 'External mask handoff')
  return text('外部 COCO 交接', 'External COCO handoff')
}

const headerMenuItems = computed(() => [
  ...(job.value?.state === 'available'
    ? [{ id: 'quality', label: text('质量预检', 'Quality check'), icon: ShieldCheck }]
    : []),
  ...(writable.value && job.value?.state === 'available' && !activeTask.value
    ? [{ id: 'save-version', label: text('保存标注版本', 'Save version'), icon: Save }]
    : []),
  ...(publishable.value && job.value?.state === 'available'
    ? [{
        id: 'publish',
        label: text('生成数据集版本', 'Publish dataset version'),
        icon: Database,
        disabled: !(job.value.counts.approved ?? 0),
      }]
    : []),
  ...(reviewable.value && (job.value?.counts.pending_review ?? 0) > 0
    ? [{ id: 'review', label: text('进入复核队列', 'Open review queue'), icon: Sparkles }]
    : []),
  ...(writable.value &&
  job.value?.state === 'available' &&
  ['detection', 'segmentation', 'pose', 'obb', 'semantic-segmentation'].includes(job.value.task_type)
    ? [{ id: 'handoff', label: handoffMenuLabel(job.value.task_type), icon: Database }]
    : []),
  ...(writable.value &&
  job.value?.state === 'available' &&
  job.value.task_type === 'segmentation'
    ? [{ id: 'convert-semantic', label: text('转为语义分割作业', 'Convert to semantic job'), icon: Layers }]
    : []),
  { id: 'rules', label: text('类别与规则设置', 'Classes & rules'), icon: Pencil },
])

function handleHeaderMenu(action: string) {
  if (action === 'quality') qualityOpen.value = true
  if (action === 'save-version') {
    description.value = ''
    saveDialogOpen.value = true
  }
  if (action === 'publish') void router.push(`/annotations/${encodeURIComponent(jobId.value)}/publish`)
  if (action === 'review') void router.push(`/annotations/${encodeURIComponent(jobId.value)}/review`)
  if (action === 'handoff') handoffOpen.value = true
  if (action === 'convert-semantic') convertSemanticOpen.value = true
  if (action === 'rules') switchTab('rules')
}

function handleSemanticCreated(result: { job_id: string; task_id: string }) {
  convertSemanticOpen.value = false
  feedback.success(text('已创建语义分割转换任务', 'Semantic conversion queued'))
  void router.push({
    path: `/annotations/${encodeURIComponent(result.job_id)}`,
    query: { task: result.task_id },
  })
}

async function confirmSaveVersion() {
  if (!job.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await api.saveVersion(jobId.value, job.value.revision, description.value, dialogRequestId)
    saveDialogOpen.value = false
    feedback.success(text('已开始生成标注版本', 'Saving annotation version'))
    void poll(result.task_id)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function confirmRestore() {
  if (!job.value || !restoreTarget.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await api.restoreVersion(jobId.value, restoreTarget.value.id, job.value.revision, dialogRequestId)
    restoreTarget.value = null
    feedback.success(text('已开始恢复版本为草稿', 'Restoring version as draft'))
    void poll(result.task_id)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function goPublishVersion(version: api.AnnotationVersion) {
  void router.push({
    path: `/annotations/${encodeURIComponent(jobId.value)}/publish`,
    query: { versionId: version.id },
  })
}

async function retryPreparation() {
  if (!job.value) return
  try {
    const result = await api.retryPreparation(jobId.value, job.value.revision)
    void poll(result.task_id)
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function cancel() {
  try {
    await api.cancelOperation(jobId.value, activeTask.value)
    await load()
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function previewBatch() {
  if (!job.value) return
  error.value = ''
  try {
    batchRequest.value = {
      request_id: crypto.randomUUID(),
      expected_rules_revision: job.value.rules_revision,
      action: batchAction.value,
      reason: batchReason.value,
      samples: selectedSamples.value.map(id => ({ sample_id: id, expected_revision: selectedTargets.get(id)! })),
    }
    batchPreview.value = await api.batchReview(jobId.value, batchRequest.value, true)
  } catch (e) {
    error.value = (e as Error).message
    batchRequest.value = null
  }
}

async function confirmBatch() {
  if (!batchRequest.value) return
  busy.value = true
  try {
    await api.batchReview(jobId.value, batchRequest.value)
    batchPreview.value = null
    clearSelection()
    feedback.success(text('批量操作已完成', 'Batch action applied'))
    await load()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="annotation-page" :class="{ 'paged-workbench': tab === 'samples' }">
    <header class="ann-page-header ann-job-header">
      <div class="ann-page-header__left ann-job-header__left">
        <Button variant="secondary" @click="router.push('/annotations')">
          <ArrowLeft :size="15" />
          {{ text('返回工作台', 'Back to jobs') }}
        </Button>
        <h1 class="ann-page-header__title ann-job-title" :title="job?.name || text('标注作业', 'Annotation job')">
          {{ job?.name || text('标注作业', 'Annotation job') }}
        </h1>
        <span v-if="job" class="ann-type-pill">{{ typeName(job.task_type) }}</span>
        <StatusBadge v-if="job" with-dot :tone="jobStatusTone(job.state)" :label="status(job.state)" />
      </div>

      <div class="ann-page-header__actions">
        <Button variant="secondary" :disabled="loading" :loading="loading" @click="load">
          <RefreshCw v-if="!loading" :size="15" />
          {{ text('刷新', 'Refresh') }}
        </Button>
        <Button
          v-if="writable && job?.state === 'available'"
          variant="primary"
          :loading="openingEditor"
          :disabled="!totalSamplesCount"
          @click="continueAnnotation"
        >
          <Play :size="15" />
          {{ text('继续标注', 'Continue annotating') }}
        </Button>
        <Button
          v-else-if="reviewable && (job?.counts.pending_review ?? 0) > 0"
          variant="primary"
          @click="router.push(`/annotations/${encodeURIComponent(jobId)}/review`)"
        >
          {{ text('开始复核', 'Start review') }}
        </Button>
        <ResourceMenu
          v-if="job"
          :label="text('更多操作', 'More actions')"
          :items="headerMenuItems"
          @action="handleHeaderMenu"
        />
      </div>
    </header>

    <div v-if="job" class="ann-stats-strip">
      <div class="ann-stats-strip__item ann-stats-strip__item--wide">
        <strong :title="sourceSummary(job)">{{ sourceSummary(job) }}</strong>
        <span>{{ text('数据来源', 'Source') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong>{{ totalSamplesCount }}</strong>
        <span>{{ text('样本总计', 'Images') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong>{{ pendingSamplesCount(job) }}</strong>
        <span>{{ text('待标注', 'Pending') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong>{{ job.counts.approved ?? 0 }} / {{ job.approved_negative_count ?? 0 }}</strong>
        <span>{{ text('已通过 / 无目标', 'Approved / Neg') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong>r{{ job.revision }}</strong>
        <span>{{ text('当前修订', 'Revision') }}</span>
      </div>
      <div class="ann-stats-strip__item ann-stats-strip__item--wide">
        <strong>{{ formatSystemDateTime(job.updated_at, 'minutes') }}</strong>
        <span>{{ text('更新时间', 'Updated') }}</span>
      </div>
    </div>

    <TabList :model-value="tab" :tabs="tabs" :label="text('标注作业', 'Annotation job')" variant="underline" @update:model-value="switchTab" />

    <InlineError v-if="error" :message="error" />

    <section v-if="activeTask" class="annotation-panel annotation-operation" role="status">
      <TaskProgress
        :percent="progress"
        :indeterminate="progress === null"
        :label="text('后台操作进行中', 'Background operation in progress')"
      />
      <Button v-if="writable" variant="secondary" @click="cancel">{{ text('取消操作', 'Cancel') }}</Button>
    </section>

    <InlineMessage
      v-if="job?.state.startsWith('preparation_')"
      tone="danger"
      :message="job.preparation?.error || text('样本准备未完成', 'Preparation did not finish')"
    >
      <template #actions>
        <Button v-if="writable" size="sm" variant="secondary" :disabled="!!activeTask" @click="retryPreparation">
          {{ text('重新准备样本', 'Retry preparation') }}
        </Button>
      </template>
    </InlineMessage>

    <PageLoading v-if="loading && !job" />

    <template v-else-if="job && tab === 'samples'">
      <div class="ann-count-tabs" role="tablist" :aria-label="text('样本状态筛选', 'Sample status filter')">
        <button
          v-for="item in statusTabs"
          :key="item.id || 'all'"
          type="button"
          role="tab"
          :aria-selected="filter === item.id"
          class="ann-count-pill"
          :class="{ 'is-active': filter === item.id }"
          @click="filter = item.id"
        >
          <strong>{{ item.label }}</strong>
          <span>{{ item.count }}</span>
        </button>
      </div>

      <div class="ann-filter-toolbar">
        <SearchField
          v-model="sampleQuery"
          style="min-width: 210px; max-width: 300px"
          :placeholder="text('搜索文件名', 'Search filename')"
          :aria-label="text('搜索文件名', 'Search filename')"
          :clear-label="text('清除搜索', 'Clear search')"
        />
        <Select
          v-model="sampleSort"
          fit-options
          floating
          :aria-label="text('排序方式', 'Sort by')"
          :options="sortOptions"
        />
        <Button
          v-if="(writable || reviewable || canRun) && samples.length"
          size="sm"
          variant="secondary"
          @click="toggleSelectPage"
        >
          {{ allPageSelected ? text('取消本页', 'Unselect page') : text('选择本页', 'Select page') }}
        </Button>
        <span class="grow" />
        <div class="ann-view-controls">
          <Button
            icon-only
            size="sm"
            variant="secondary"
            :class="{ 'is-active': viewMode === 'grid' }"
            :aria-pressed="viewMode === 'grid'"
            :aria-label="text('网格视图', 'Grid view')"
            @click="viewMode = 'grid'"
          >
            <LayoutGrid :size="16" />
          </Button>
          <Button
            icon-only
            size="sm"
            variant="secondary"
            :class="{ 'is-active': viewMode === 'list' }"
            :aria-pressed="viewMode === 'list'"
            :aria-label="text('列表视图', 'List view')"
            @click="viewMode = 'list'"
          >
            <List :size="16" />
          </Button>
        </div>
      </div>

      <div
        v-if="(writable || reviewable || canRun) && selectedSamples.length > 0"
        class="ann-selection-strip has-selection"
      >
        <div class="ann-selection-strip__summary">
          <span>{{ text('已选', 'Selected') }} <strong>{{ selectedSamples.length }}</strong> {{ text('张', 'items') }}</span>
          <Button size="sm" variant="ghost" @click="clearSelection">
            {{ text('取消选择', 'Clear') }}
          </Button>
        </div>

        <div class="ann-selection-strip__actions">
          <Select
            v-if="writable || reviewable"
            v-model="batchAction"
            floating
            fit-options
            :aria-label="text('批量操作', 'Batch action')"
            :options="[
              ...(writable ? [{ value: 'submit', label: text('批量提交复核', 'Submit selected') }] : []),
              ...(reviewable
                ? [
                    { value: 'approve', label: text('批量通过', 'Approve selected') },
                    { value: 'return', label: text('批量退回', 'Return selected') },
                  ]
                : []),
            ]"
          />
          <input
            v-if="batchAction === 'return'"
            v-model="batchReason"
            :aria-label="text('退回原因', 'Return reason')"
            :placeholder="text('请填写退回原因', 'Return reason')"
            maxlength="2000"
            style="min-width: 180px"
          />
          <Button
            v-if="writable || reviewable"
            size="sm"
            variant="secondary"
            :disabled="batchAction === 'return' && !batchReason.trim()"
            @click="previewBatch"
          >
            {{ text('检查资格并执行', 'Check & apply') }}
          </Button>
          <Button
            v-if="canRun && ['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(job.task_type)"
            size="sm"
            variant="secondary"
            @click="switchTab('auto')"
          >
            {{ text('自动标注所选', 'Auto-label selected') }}
          </Button>
        </div>
      </div>

      <div class="paged-list">
        <div v-if="samples.length && viewMode === 'grid'" class="ann-sample-grid paged-list__scroll">
          <article
            v-for="sample in samples"
            :key="sample.id"
            class="ann-sample-card"
            :class="{ 'is-selected': selectedSamples.includes(sample.id) }"
          >
            <label
              v-if="canRun || writable || reviewable"
              class="annotation-sample-select"
              :title="text('选中样本', 'Select sample')"
            >
              <input
                v-model="selectedSamples"
                type="checkbox"
                :value="sample.id"
                :disabled="!selectedSamples.includes(sample.id) && selectedSamples.length >= 100"
                :aria-label="text('选择样本', 'Select sample') + ' ' + sample.file_name"
              />
            </label>
            <button
              type="button"
              class="ann-sample-card__media"
              @click="openSampleEditor(sample.id)"
            >
              <AnnotationImage
                :job="jobId"
                :sample="sample.id"
                :alt="sample.file_name"
                :preview="sample"
                :categories="job.rules.categories"
                :classification="job.task_type === 'classification'"
              />
            </button>
            <div class="ann-sample-card__footer">
              <div class="ann-sample-card__head">
                <strong class="ann-sample-card__name" :title="sample.file_name">{{ sample.file_name }}</strong>
                <div class="ann-sample-card__tail">
                  <ResourceMenu
                    :label="text('样本操作', 'Sample actions') + ' ' + sample.file_name"
                    :items="[
                      { id: 'open', label: text('打开编辑', 'Open editor') },
                      ...(sample.status === 'pending_review' && reviewable
                        ? [{ id: 'review', label: text('进入复核', 'Review sample') }]
                        : []),
                    ]"
                    @action="$event === 'review' ? openSampleReview(sample.id) : openSampleEditor(sample.id)"
                  />
                </div>
              </div>
              <div class="ann-sample-card__meta">
                <span class="ann-sample-card__counts">#{{ sample.ordinal + 1 }} · {{ sample.draft.objects.length }} {{ text('对象', 'obj') }}</span>
                <StatusBadge :tone="sampleBadgeTone(sample.status)" :label="status(sample.status)" />
              </div>
            </div>
          </article>
        </div>

        <ResourceTable
          v-else-if="samples.length && viewMode === 'list'"
          class="ann-table-wrap ann-table paginated-table"
          :label="text('样本列表', 'Sample list')"
        >
          <thead>
            <tr>
              <th v-if="canRun || writable || reviewable" style="width: 38px">
                <input
                  type="checkbox"
                  :checked="allPageSelected"
                  :aria-label="text('全选本页样本', 'Select all samples on page')"
                  @change="toggleSelectPage"
                />
              </th>
              <th style="width: 64px">{{ text('序号', '#') }}</th>
              <th>{{ text('文件名', 'File name') }}</th>
              <th style="width: 120px">{{ text('分辨率', 'Resolution') }}</th>
              <th style="width: 104px">{{ text('状态', 'Status') }}</th>
              <th style="width: 84px; text-align: right">{{ text('对象数', 'Objects') }}</th>
              <th style="width: 96px">{{ text('操作', 'Action') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="sample in samples"
              :key="sample.id"
              class="is-clickable"
              :class="{ 'is-selected': selectedSamples.includes(sample.id) }"
              @click="openSampleEditor(sample.id)"
            >
              <td v-if="canRun || writable || reviewable" @click.stop>
                <input
                  v-model="selectedSamples"
                  type="checkbox"
                  :value="sample.id"
                  :disabled="!selectedSamples.includes(sample.id) && selectedSamples.length >= 100"
                  :aria-label="text('选择样本', 'Select sample') + ' ' + sample.file_name"
                />
              </td>
              <td class="ann-num">#{{ sample.ordinal + 1 }}</td>
              <td :title="sample.file_name">
                <button
                  type="button"
                  class="resource-table__row-action"
                  @click.stop="openSampleEditor(sample.id)"
                >
                  <strong>{{ sample.file_name }}</strong>
                </button>
              </td>
              <td class="ann-num">{{ sample.width }} × {{ sample.height }}</td>
              <td><StatusBadge :tone="sampleBadgeTone(sample.status)" :label="status(sample.status)" /></td>
              <td class="ann-num" style="text-align: right">{{ sample.draft.objects.length }}</td>
              <td @click.stop>
                <div class="ann-row-actions">
                  <Button
                    size="sm"
                    variant="secondary"
                    @click="openSampleEditor(sample.id)"
                  >
                    {{ text('编辑', 'Edit') }}
                  </Button>
                </div>
              </td>
            </tr>
          </tbody>
        </ResourceTable>

        <EmptyState
          v-else
          :title="job.state === 'preparing' ? text('正在准备样本…', 'Preparing samples…') : text('当前筛选下没有样本', 'No samples match this filter')"
        />

        <PaginationControls
          v-if="samples.length || offset > 0"
          :offset="offset"
          :limit="limit"
          :item-count="samples.length"
          :total-count="total"
          :page-sizes="[20, 40, 80]"
          :disabled="loading"
          @previous="offset = Math.max(0, offset - limit)"
          @next="offset += limit"
          @go="offset = $event"
          @update:limit="limit = $event; offset = 0"
        />
      </div>
    </template>

    <AutoAnnotationPanel
      v-if="job && tab === 'auto'"
      :key="job.id"
      :job="job"
      :selected-samples="selectedSamples"
      :can-run="canRun"
      :can-write="writable"
      @changed="load"
    />

    <AnnotationRulesPanel v-if="job && tab === 'rules'" :job="job" @updated="load" />

    <AnnotationVersionsPanel
      v-if="tab === 'versions' && job?.id === jobId"
      :key="jobId"
      :job="job"
      :refresh="versionsRefresh"
      :blocked="job.state !== 'available' || !!activeTask"
      @save="description = ''; error = ''; saveDialogOpen = true"
      @restore="restoreTarget = $event"
      @publish="goPublishVersion"
    />

    <ResourceTable v-if="tab === 'records'" class="ann-table-wrap ann-table" :label="text('操作记录', 'Activity records')">
      <thead>
        <tr>
          <th>{{ text('操作类型', 'Action') }}</th>
          <th>{{ text('操作人', 'Actor') }}</th>
          <th>{{ text('时间', 'Date') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-if="!records.length">
          <td colspan="3" class="annotation-muted">{{ text('暂无操作记录', 'No activity records yet') }}</td>
        </tr>
        <tr v-for="record in records" :key="record.id">
          <td>{{ record.action }}</td>
          <td>{{ record.actor }}</td>
          <td class="ann-num">{{ formatSystemDateTime(record.created_at, 'minutes') }}</td>
        </tr>
      </tbody>
    </ResourceTable>

    <ConfirmDialog
      v-if="saveDialogOpen"
      :title="text('保存标注版本', 'Save annotation version')"
      :confirm-label="text('确认保存', 'Save')"
      :cancel-label="text('取消', 'Cancel')"
      :busy="busy"
      confirm-variant="primary"
      @cancel="saveDialogOpen = false"
      @confirm="confirmSaveVersion"
    >
      <InlineError v-if="error" :message="error" />
      <label class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('版本说明', 'Version description') }}</span>
        <textarea v-model="description" maxlength="2000" :placeholder="text('可选说明', 'Optional notes')" />
      </label>
    </ConfirmDialog>

    <ConfirmDialog
      v-if="restoreTarget"
      :title="text('恢复为当前草稿', 'Restore as current draft')"
      :message="text(`恢复前会先保存当前草稿为一个历史版本，再将 v${restoreTarget.number} 恢复为新的草稿修订。恢复后样本需重新复核。`, `Current drafts will be preserved in a snapshot before restoring v${restoreTarget.number} as new drafts requiring review.`)"
      :confirm-label="text('确认恢复', 'Restore')"
      :cancel-label="text('取消', 'Cancel')"
      :busy="busy"
      confirm-variant="primary"
      @cancel="restoreTarget = null"
      @confirm="confirmRestore"
    >
      <InlineError v-if="error" :message="error" />
    </ConfirmDialog>

    <ConfirmDialog
      v-if="batchPreview"
      :title="text('批量操作资格检查', 'Batch action eligibility check')"
      :confirm-label="
        batchAction === 'submit'
          ? text('确认提交复核', 'Submit for review')
          : batchAction === 'return'
            ? text('确认退回', 'Return')
            : text('确认通过复核', 'Approve')
      "
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="primary"
      :confirm-disabled="!!batchPreview.rejected.length"
      :busy="busy"
      @confirm="confirmBatch"
      @cancel="batchPreview = null"
    >
      <InlineError v-if="error" :message="error" />
      <p>
        {{ text('可提交', 'Eligible') }}: <strong>{{ batchPreview.eligible }}</strong> / {{ batchPreview.total }}
        <template v-if="batchPreview.rejected.length">
          · {{ text('排除', 'Excluded') }}: <strong>{{ batchPreview.rejected.length }}</strong>
        </template>
      </p>
      <ul v-if="batchPreview.rejected.length" class="ann-rejected-list">
        <li v-for="rejected in batchPreview.rejected" :key="rejected.sample_id">
          <span>{{ rejected.sample_id }}</span> · {{ rejected.reason }}
        </li>
      </ul>
    </ConfirmDialog>

    <AnnotationHandoffDrawer
      v-if="handoffOpen && job"
      :job="job"
      :selected-sample-ids="selectedSamples"
      @close="handoffOpen = false"
      @applied="load()"
    />

    <AnnotationQualityDrawer
      v-if="job"
      :open="qualityOpen"
      :job="job"
      @close="qualityOpen = false"
    />

    <ConvertToSemanticDialog
      v-if="convertSemanticOpen && job"
      :job="job"
      @close="convertSemanticOpen = false"
      @created="handleSemanticCreated"
    />
  </section>
</template>

<style scoped>
.ann-job-header {
  flex-wrap: nowrap;
}
.ann-job-header__left {
  flex: 1 1 auto;
  flex-wrap: nowrap;
  min-width: 0;
}
.ann-job-title {
  flex: 0 1 auto;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-job-header :deep(.status-badge) {
  flex-shrink: 0;
}
.ann-page-header__actions {
  flex-shrink: 0;
  flex-wrap: nowrap;
}
@media (max-width: 900px) {
  .ann-job-header,
  .ann-job-header__left {
    flex-wrap: wrap;
  }
}
.annotation-operation {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 16px;
  align-items: center;
  padding: 14px 18px;
}
.annotation-operation :deep(.task-progress__track) {
  height: 10px;
}
.ann-selection-bar {
  padding: 12px 16px;
}
.ann-num {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.ann-rejected-list {
  margin: 8px 0 0;
  padding-inline-start: 18px;
  font-size: 13px;
  color: var(--am-text-muted);
  display: grid;
  gap: 4px;
  max-height: 180px;
  overflow: auto;
}
</style>
