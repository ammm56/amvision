<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  Layers,
  LayoutGrid,
  List,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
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
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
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
import AnnotationQualityDrawer from '../components/AnnotationQualityDrawer.vue'
import AnnotationRulesPanel from '../components/AnnotationRulesPanel.vue'
import AnnotationVersionsPanel from '../components/AnnotationVersionsPanel.vue'
import AppendSamplesDrawer from '../components/AppendSamplesDrawer.vue'
import AutoAnnotationPanel from '../components/AutoAnnotationPanel.vue'
import ConvertToSemanticDialog from '../components/ConvertToSemanticDialog.vue'
import { useAnnotationText } from '../composables/useAnnotationText'
import '../annotations.css'

type JobTab = 'samples' | 'auto' | 'versions'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const feedback = useFeedbackStore()
const { text, status, typeName, annotationSourceLabel } = useAnnotationText()

const jobId = computed(() => String(route.params.jobId))
const job = ref<api.AnnotationJob | null>(null)
const samples = ref<api.AnnotationSample[]>([])
const error = ref('')
const loading = ref(false)
const busy = ref(false)

const filter = ref('')
const sourceFilter = ref('')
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

function resolveTab(raw: unknown): JobTab {
  if (raw === 'auto' || raw === 'versions') return raw
  return 'samples'
}

const tab = ref<JobTab>(resolveTab(route.query.tab))
watch(
  () => route.query.tab,
  next => {
    tab.value = resolveTab(next)
  },
)

const rulesDrawerOpen = ref(false)
const appendOpen = ref(false)
const saveDialogOpen = ref(false)
const qualityOpen = ref(false)
const convertSemanticOpen = ref(false)
const description = ref('')
const restoreTarget = ref<api.AnnotationVersion | null>(null)
const versionsRefresh = ref(0)
const renameOpen = ref(false)
const renameInput = ref('')
const deleteOpen = ref(false)
const batchConfirmAction = ref<'skip' | 'clear' | null>(null)

const selectedSamples = ref<string[]>([])

const writable = computed(() => session.hasScopes(['annotations:write']))
const manageable = computed(() => session.hasScopes(['annotations:manage']))
const canRun = computed(
  () =>
    session.hasScopes(['annotations:read', 'annotations:run']) &&
    (session.hasScopes(['models:read']) || session.hasScopes(['workflows:read'])),
)

const totalSamplesCount = computed(() =>
  job.value ? Object.values(job.value.counts).reduce((a, b) => a + b, 0) : 0,
)

const tabs = computed(() => [
  { id: 'samples', label: text('图片样本', 'Samples'), count: totalSamplesCount.value || undefined },
  {
    id: 'auto',
    label: text('完全自动标注', 'Batch Auto-Label'),
    disabled:
      job.value?.state !== 'available' ||
      !['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(job.value.task_type),
  },
  { id: 'versions', label: text('数据集版本', 'Dataset Releases') },
])

const statusTabs = computed(() => [
  { id: '', label: text('全部', 'All'), count: totalSamplesCount.value },
  ...(['unannotated', 'annotated', 'skipped'] as const).map(s => ({
    id: s,
    label: status(s),
    count: job.value?.counts[s] ?? 0,
  })),
])

const sourceFilterOptions = computed(() => [
  { value: '', label: text('全部来源', 'All sources') },
  { value: 'manual', label: text('手动标注', 'Manual') },
  { value: 'interactive', label: text('交互标注', 'Interactive') },
  { value: 'auto', label: text('自动标注', 'Auto') },
])

const sortOptions = computed(() => [
  { value: 'ordinal_asc', label: text('按序号正序', 'Order ascending') },
  { value: 'ordinal_desc', label: text('按序号倒序', 'Order descending') },
  { value: 'name_asc', label: text('按文件名 A–Z', 'Filename A–Z') },
  { value: 'name_desc', label: text('按文件名 Z–A', 'Filename Z–A') },
  { value: 'status', label: text('按标注状态', 'By status') },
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
        annotation_source: sourceFilter.value || undefined,
      })
      if (ticket === epoch) {
        samples.value = page.items
        total.value = page.total
      }
    }
    if (tab.value === 'versions') versionsRefresh.value++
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

watch([jobId, tab, filter, sourceFilter, appliedSampleQuery, sampleSort, offset, limit], () => void load(), { immediate: true })
watch([saveDialogOpen, restoreTarget, description], () => {
  dialogRequestId = crypto.randomUUID()
})
watch([filter, sourceFilter, appliedSampleQuery, sampleSort, jobId], () => {
  offset.value = 0
  selectedSamples.value = []
})
watch(sampleQuery, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    appliedSampleQuery.value = sampleQuery.value.trim()
  }, 240)
})

if (typeof route.query.task === 'string') void poll(route.query.task)
onBeforeUnmount(() => {
  epoch++
  clearTimeout(timer)
  clearTimeout(searchTimer)
})

function switchTab(nextTab: string) {
  const target = resolveTab(nextTab)
  tab.value = target
  const nextQuery = { ...route.query }
  if (target === 'samples') delete nextQuery.tab
  else nextQuery.tab = target
  void router.replace({
    path: `/annotations/${encodeURIComponent(jobId.value)}`,
    query: nextQuery,
  })
}

function selectPageSamples() {
  const next = new Set(selectedSamples.value)
  for (const s of samples.value) {
    if (next.size >= 100) break
    next.add(s.id)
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
}

async function enterEditor() {
  if (!job.value || openingEditor.value) return
  openingEditor.value = true
  try {
    const remembered = filter.value ? '' : lastSample(session.currentUser?.principal_id, job.value.project_id, job.value.id)
    const sampleId =
      remembered ||
      samples.value[0]?.id ||
      (await api.listSamples(job.value.id, filter.value || ((job.value.counts.unannotated ?? 0) > 0 ? 'unannotated' : ''), 0, { limit: 1 })).items[0]?.id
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
    path: `/annotations/${encodeURIComponent(jobId.value)}/editor/${encodeURIComponent(sampleId)}`,
    ...(filter.value ? { query: { status: filter.value } } : {}),
  })
}

function sourceSummary(current: api.AnnotationJob & { source: { source_job_name?: string } }) {
  if (current.source.kind === 'image_batch') return text('本地图片 / 视频抽帧', 'Uploaded / Extracted')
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
  if (sampleStatus === 'annotated') return 'success'
  if (sampleStatus === 'unannotated') return 'warning'
  return 'neutral'
}

const headerMenuItems = computed(() => [
  ...(job.value?.state === 'available'
    ? [{ id: 'quality', label: text('质量预检', 'Quality check'), icon: ShieldCheck }]
    : []),
  ...(writable.value &&
  job.value?.state === 'available' &&
  job.value.task_type === 'segmentation'
    ? [{ id: 'convert-semantic', label: text('转为语义分割作业', 'Convert to semantic job'), icon: Layers }]
    : []),
  ...(manageable.value && job.value
    ? [
        { id: 'rename', label: text('重命名作业', 'Rename job'), icon: Pencil },
        { id: 'delete', label: text('删除作业', 'Delete job'), icon: Trash2, tone: 'danger' as const },
      ]
    : []),
])

function handleHeaderMenu(action: string) {
  if (action === 'quality') qualityOpen.value = true
  if (action === 'convert-semantic') convertSemanticOpen.value = true
  if (action === 'rename' && job.value) {
    renameInput.value = job.value.name
    renameOpen.value = true
  }
  if (action === 'delete') deleteOpen.value = true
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
    feedback.success(text('已开始保存标注快照', 'Saving annotation snapshot'))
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
    feedback.success(text('已开始恢复快照内容', 'Restoring snapshot'))
    void poll(result.task_id)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function confirmBatchSampleAction() {
  const action = batchConfirmAction.value
  if (!job.value || !action || !selectedSamples.value.length) return
  busy.value = true
  error.value = ''
  try {
    const res = await api.batchSampleAction(job.value.id, {
      expected_rules_revision: job.value.rules_revision,
      action,
      sample_ids: selectedSamples.value,
    })
    batchConfirmAction.value = null
    clearSelection()
    feedback.success(
      action === 'skip'
        ? text(`已批量跳过 ${res.updated_count} 张样本`, `Skipped ${res.updated_count} samples`)
        : text(`已清空 ${res.updated_count} 张样本标注`, `Cleared ${res.updated_count} samples`),
    )
    await load()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function confirmRename() {
  if (!job.value || !renameInput.value.trim()) return
  busy.value = true
  error.value = ''
  try {
    await api.updateJob(job.value.id, job.value.revision, renameInput.value.trim())
    renameOpen.value = false
    feedback.success(text('作业名称已更新', 'Job renamed'))
    await load()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function confirmDelete() {
  if (!job.value) return
  busy.value = true
  error.value = ''
  try {
    await api.deleteJob(job.value.id)
    deleteOpen.value = false
    feedback.success(text('标注作业已删除', 'Job deleted'))
    void router.push('/annotations')
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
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
        <Button v-if="job" variant="secondary" @click="rulesDrawerOpen = true">
          <SlidersHorizontal :size="15" />
          {{ text('类别与规则', 'Classes & Rules') }}
          <span class="annotation-badge">{{ job.rules.categories.length }}</span>
        </Button>
        <Button
          v-if="writable && job?.state === 'available'"
          variant="primary"
          :loading="openingEditor"
          :disabled="!totalSamplesCount"
          @click="void enterEditor()"
        >
          <Play :size="15" />
          {{ text('进入标注', 'Enter Annotator') }}
        </Button>
        <ResourceMenu
          v-if="job && headerMenuItems.length"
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
        <strong>{{ job.counts.unannotated ?? 0 }}</strong>
        <span>{{ text('未标注', 'Unannotated') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong>{{ job.counts.annotated ?? 0 }}</strong>
        <span>{{ text('已标注', 'Annotated') }}</span>
      </div>
      <div class="ann-stats-strip__item">
        <strong>{{ job.counts.skipped ?? 0 }}</strong>
        <span>{{ text('已跳过', 'Skipped') }}</span>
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

    <!-- Tab 1: 图片样本 -->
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
          style="min-width: 200px; max-width: 280px"
          :placeholder="text('搜索文件名', 'Search filename')"
          :aria-label="text('搜索文件名', 'Search filename')"
          :clear-label="text('清除搜索', 'Clear search')"
        />
        <Select
          v-model="sourceFilter"
          fit-options
          floating
          :aria-label="text('标注来源筛选', 'Annotation source filter')"
          :options="sourceFilterOptions"
        />
        <Select
          v-model="sampleSort"
          fit-options
          floating
          :aria-label="text('排序方式', 'Sort by')"
          :options="sortOptions"
        />
        <Button
          v-if="(writable || canRun) && samples.length"
          size="sm"
          variant="secondary"
          @click="toggleSelectPage"
        >
          {{ allPageSelected ? text('取消本页', 'Unselect page') : text('选择本页', 'Select page') }}
        </Button>
        <Button
          v-if="writable && job.state === 'available'"
          size="sm"
          variant="secondary"
          :disabled="!!activeTask"
          @click="appendOpen = true"
        >
          <Plus :size="15" />
          {{ text('追加图片 / 视频抽帧', 'Append / Extract Video') }}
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
        v-if="(writable || canRun) && selectedSamples.length > 0"
        class="ann-selection-strip has-selection"
      >
        <div class="ann-selection-strip__summary">
          <span>{{ text('已选', 'Selected') }} <strong>{{ selectedSamples.length }}</strong> {{ text('张', 'items') }}</span>
          <Button size="sm" variant="ghost" @click="clearSelection">
            {{ text('取消选择', 'Clear') }}
          </Button>
        </div>

        <div class="ann-selection-strip__actions">
          <Button
            v-if="writable"
            size="sm"
            variant="secondary"
            :disabled="busy"
            @click="batchConfirmAction = 'skip'"
          >
            {{ text('批量跳过', 'Skip selected') }}
          </Button>
          <Button
            v-if="writable"
            size="sm"
            variant="secondary"
            :disabled="busy"
            @click="batchConfirmAction = 'clear'"
          >
            {{ text('批量清空标注', 'Clear selected') }}
          </Button>
          <Button
            v-if="canRun && ['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(job.task_type)"
            size="sm"
            variant="primary"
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
              v-if="canRun || writable"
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
                <span v-if="sample.annotation_source && sample.annotation_source !== 'none'" class="annotation-badge">
                  {{ annotationSourceLabel(sample.annotation_source) }}
                </span>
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
              <th v-if="canRun || writable" style="width: 38px">
                <input
                  type="checkbox"
                  :checked="allPageSelected"
                  :aria-label="text('全选本页样本', 'Select all samples on page')"
                  @change="toggleSelectPage"
                />
              </th>
              <th style="width: 64px">{{ text('序号', '#') }}</th>
              <th>{{ text('文件名', 'File name') }}</th>
              <th style="width: 112px">{{ text('分辨率', 'Resolution') }}</th>
              <th style="width: 96px">{{ text('状态', 'Status') }}</th>
              <th style="width: 96px">{{ text('来源', 'Source') }}</th>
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
              <td v-if="canRun || writable" @click.stop>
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
              <td>
                <span class="annotation-muted">{{ annotationSourceLabel(sample.annotation_source) }}</span>
              </td>
              <td class="ann-num" style="text-align: right">{{ sample.draft.objects.length }}</td>
              <td @click.stop>
                <div class="ann-row-actions">
                  <Button size="sm" variant="secondary" @click="openSampleEditor(sample.id)">
                    {{ text('标注', 'Edit') }}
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

    <!-- Tab 2: 完全自动标注 -->
    <AutoAnnotationPanel
      v-if="job && tab === 'auto'"
      :key="job.id"
      :job="job"
      :selected-samples="selectedSamples"
      :can-run="canRun"
      :can-write="writable"
      @changed="load"
    />

    <!-- Tab 3: 数据集版本 -->
    <AnnotationVersionsPanel
      v-if="tab === 'versions' && job?.id === jobId"
      :key="jobId"
      :job="job"
      :refresh="versionsRefresh"
      :blocked="job.state !== 'available' || !!activeTask"
      @save="description = ''; error = ''; saveDialogOpen = true"
      @restore="restoreTarget = $event"
      @published="poll($event)"
    />

    <!-- 类别与规则抽屉 -->
    <SideDrawer
      v-if="job"
      :open="rulesDrawerOpen"
      :title="text('类别与标注规则', 'Classes & Annotation Rules')"
      :close-label="text('关闭', 'Close')"
      size="default"
      plain
      @close="rulesDrawerOpen = false"
    >
      <AnnotationRulesPanel :job="job" @updated="load" />
    </SideDrawer>

    <!-- 追加样本 / 视频抽帧抽屉 -->
    <AppendSamplesDrawer
      v-if="job"
      :open="appendOpen"
      :job="job"
      @close="appendOpen = false"
      @appended="poll($event)"
    />

    <ConfirmDialog
      v-if="saveDialogOpen"
      :title="text('保存标注快照', 'Save annotation snapshot')"
      :confirm-label="text('确认保存', 'Save')"
      :cancel-label="text('取消', 'Cancel')"
      :busy="busy"
      confirm-variant="primary"
      @cancel="saveDialogOpen = false"
      @confirm="confirmSaveVersion"
    >
      <InlineError v-if="error" :message="error" />
      <label class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('快照说明', 'Snapshot description') }}</span>
        <textarea v-model="description" maxlength="2000" :placeholder="text('可选说明', 'Optional notes')" />
      </label>
    </ConfirmDialog>

    <ConfirmDialog
      v-if="restoreTarget"
      :title="text('恢复快照内容', 'Restore snapshot')"
      :message="text(`恢复前会先保留当前状态快照，再将 v${restoreTarget.number} 恢复为当前作业内容。`, `A safety snapshot is saved before restoring v${restoreTarget.number} as current working labels.`)"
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
      v-if="batchConfirmAction"
      :title="batchConfirmAction === 'skip' ? text('确认批量跳过样本', 'Skip Selected Samples') : text('确认批量清空标注', 'Clear Selected Annotations')"
      :message="
        batchConfirmAction === 'skip'
          ? text(`将把选中的 ${selectedSamples.length} 张样本标记为「已跳过」；自动标注与发布数据集时将忽略这些样本。`, `Mark ${selectedSamples.length} selected samples as skipped?`)
          : text(`将清空选中的 ${selectedSamples.length} 张样本的全部标注对象，并恢复为「未标注」状态。`, `Clear all annotations on ${selectedSamples.length} selected samples?`)
      "
      :confirm-label="batchConfirmAction === 'skip' ? text('确认跳过', 'Skip') : text('确认清空', 'Clear')"
      :cancel-label="text('取消', 'Cancel')"
      :confirm-variant="batchConfirmAction === 'clear' ? 'danger' : 'primary'"
      :busy="busy"
      @confirm="void confirmBatchSampleAction()"
      @cancel="batchConfirmAction = null"
    />

    <ConfirmDialog
      v-if="renameOpen"
      :title="text('重命名标注作业', 'Rename Annotation Job')"
      :confirm-label="text('保存名称', 'Save')"
      :cancel-label="text('取消', 'Cancel')"
      :confirm-disabled="!renameInput.trim()"
      :busy="busy"
      confirm-variant="primary"
      @confirm="void confirmRename()"
      @cancel="renameOpen = false"
    >
      <label class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('作业名称', 'Job name') }}</span>
        <input v-model="renameInput" maxlength="255" />
      </label>
    </ConfirmDialog>

    <ConfirmDialog
      v-if="deleteOpen"
      :title="text('删除标注作业', 'Delete Annotation Job')"
      :message="text(`确认删除作业「${job?.name ?? ''}」及其全部标注草稿？已发布到数据集的版本不受影响。`, `Delete '${job?.name ?? ''}'? Published dataset versions remain intact.`)"
      :confirm-label="text('确认删除', 'Delete')"
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="danger"
      :busy="busy"
      @confirm="void confirmDelete()"
      @cancel="deleteOpen = false"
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
.ann-num {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
</style>
