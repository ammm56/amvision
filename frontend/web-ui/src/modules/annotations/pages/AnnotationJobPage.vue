<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  Database,
  Layers,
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
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import Select from '@/shared/ui/components/Select.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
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
const limit = 40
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

const viewOptions = computed(() => [
  { value: 'grid', label: text('网格', 'Grid') },
  { value: 'list', label: text('列表', 'List') },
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
        limit,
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

watch([jobId, tab, filter, appliedSampleQuery, sampleSort, offset], () => void load(), { immediate: true })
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

function clearSelection() {
  selectedSamples.value = []
  selectedTargets.clear()
}

async function continueAnnotation() {
  if (!job.value || openingEditor.value) return
  openingEditor.value = true
  try {
    const pendingStatus = ['returned', 'draft', 'unannotated'].find(s => job.value!.counts[s])
    const remembered = lastSample(session.currentUser?.principal_id, job.value.project_id, job.value.id)
    const sampleId =
      remembered ||
      samples.value[0]?.id ||
      (await api.listSamples(job.value.id, pendingStatus, 0, { limit: 1 })).items[0]?.id
    if (sampleId) {
      await router.push(`/annotations/${encodeURIComponent(jobId.value)}/samples/${encodeURIComponent(sampleId)}`)
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    openingEditor.value = false
  }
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

function jobStatusTone(stateValue: string) {
  if (stateValue === 'available') return 'is-ok'
  if (stateValue === 'preparing') return 'is-info'
  if (stateValue.startsWith('preparation_')) return 'is-bad'
  return 'is-neutral'
}

const headerMenuItems = computed(() => [
  ...(job.value?.state === 'available'
    ? [{ id: 'quality', label: text('质量预检', 'Quality check'), icon: ShieldCheck }]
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
  ['detection', 'segmentation', 'pose'].includes(job.value.task_type)
    ? [{ id: 'handoff', label: text('外部 COCO 交接', 'External COCO handoff'), icon: Database }]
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
  <main class="annotation-page">
    <header class="ann-page-header">
      <div class="ann-page-header__left">
        <Button variant="secondary" @click="router.push('/annotations')">
          <ArrowLeft :size="15" />
          {{ text('返回工作台', 'Back to jobs') }}
        </Button>
        <h1 class="ann-page-header__title">{{ job?.name || text('标注作业', 'Annotation job') }}</h1>
        <span v-if="job" class="ann-type-pill">{{ typeName(job.task_type) }}</span>
        <span v-if="job" class="ann-status-pill" :class="jobStatusTone(job.state)">
          <i class="ann-dot" />
          {{ status(job.state) }}
        </span>
      </div>

      <div class="ann-page-header__actions">
        <Button variant="secondary" :disabled="loading" :loading="loading" @click="load">
          <RefreshCw v-if="!loading" :size="15" />
          {{ text('刷新', 'Refresh') }}
        </Button>
        <Button
          variant="secondary"
          :disabled="!job || job.state !== 'available'"
          @click="qualityOpen = true"
        >
          <ShieldCheck :size="15" />
          {{ text('质量预检', 'Quality check') }}
        </Button>
        <Button
          v-if="writable"
          variant="secondary"
          :disabled="!job || job.state !== 'available' || !!activeTask"
          @click="description = ''; saveDialogOpen = true"
        >
          <Save :size="15" />
          {{ text('保存标注版本', 'Save version') }}
        </Button>
        <Button
          v-if="publishable"
          variant="secondary"
          :disabled="!job || job.state !== 'available' || !(job.counts.approved ?? 0)"
          @click="router.push(`/annotations/${encodeURIComponent(jobId)}/publish`)"
        >
          <Database :size="15" />
          {{ text('生成数据集版本', 'Publish dataset') }}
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

    <div v-if="job" class="ann-meta-bar">
      <div class="ann-meta-item">
        <small>{{ text('数据来源', 'Source') }}</small>
        <strong>{{ sourceSummary(job) }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('样本总计', 'Total samples') }}</small>
        <strong>{{ totalSamplesCount }} {{ text('张', 'images') }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('已通过 / 含无目标', 'Approved / negatives') }}</small>
        <strong>{{ job.counts.approved ?? 0 }} / {{ job.approved_negative_count ?? 0 }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('当前修订', 'Draft revision') }}</small>
        <strong>r{{ job.revision }}</strong>
      </div>
      <div class="ann-meta-item">
        <small>{{ text('更新时间', 'Updated') }}</small>
        <strong>{{ formatSystemDateTime(job.updated_at, 'minutes') }}</strong>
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

    <section v-if="job?.state.startsWith('preparation_')" class="annotation-error" role="alert">
      <span>{{ job.preparation?.error || text('样本准备未完成', 'Preparation did not finish') }}</span>
      <Button v-if="writable" size="sm" :disabled="!!activeTask" @click="retryPreparation">
        {{ text('重新准备样本', 'Retry preparation') }}
      </Button>
    </section>

    <PageLoading v-if="loading && !job" />

    <template v-else-if="job && tab === 'samples'">
      <div class="ann-count-tabs" role="tablist" :aria-label="text('样本状态筛选', 'Sample status filter')">
        <button
          v-for="item in statusTabs"
          :key="item.id || 'all'"
          type="button"
          class="ann-count-pill"
          :class="{ 'is-active': filter === item.id }"
          @click="filter = item.id"
        >
          <strong>{{ item.label }}</strong>
          <span>{{ item.count }}</span>
        </button>
      </div>

      <div class="ann-selection-bar annotation-panel">
        <div class="annotation-toolbar">
          <SearchField
            v-model="sampleQuery"
            style="min-width: 210px; max-width: 280px"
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
          <SegmentedButtonGroup
            v-model="viewMode"
            :label="text('显示视图', 'View mode')"
            :options="viewOptions"
          />
          <span class="grow" />
          <template v-if="writable || reviewable || canRun">
            <span class="annotation-muted">{{ text('已选', 'Selected') }} {{ selectedSamples.length }} {{ text('张', 'items') }}</span>
            <Button size="sm" variant="secondary" :disabled="!samples.length" @click="selectPageSamples">
              {{ text('选择本页', 'Select page') }}
            </Button>
            <Button v-if="selectedSamples.length" size="sm" variant="ghost" @click="clearSelection">
              {{ text('取消选择', 'Clear') }}
            </Button>
            <Select
              v-if="(writable || reviewable) && selectedSamples.length"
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
              v-if="selectedSamples.length && batchAction === 'return'"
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
              :disabled="!selectedSamples.length || (batchAction === 'return' && !batchReason.trim())"
              @click="previewBatch"
            >
              {{ text('检查资格并执行', 'Check & apply') }}
            </Button>
            <Button
              v-if="canRun && selectedSamples.length && ['classification', 'detection', 'segmentation', 'obb', 'pose'].includes(job.task_type)"
              size="sm"
              variant="secondary"
              @click="switchTab('auto')"
            >
              {{ text('自动标注所选', 'Auto-label selected') }}
            </Button>
          </template>
        </div>
      </div>

      <div v-if="samples.length && viewMode === 'grid'" class="ann-sample-grid">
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
            @click="router.push(`/annotations/${encodeURIComponent(jobId)}/samples/${encodeURIComponent(sample.id)}`)"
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
            <div class="ann-sample-card__info">
              <strong class="ann-sample-card__name" :title="sample.file_name">{{ sample.file_name }}</strong>
              <span class="ann-sample-card__meta">
                <span>#{{ sample.ordinal + 1 }}</span>
                <span>{{ sample.draft.objects.length }} {{ text('对象', 'obj') }}</span>
                <span class="annotation-state" :class="sample.status">{{ status(sample.status) }}</span>
              </span>
            </div>
            <div class="ann-sample-card__tail">
              <ResourceMenu
                :label="text('样本操作', 'Sample actions') + ' ' + sample.file_name"
                :items="[
                  { id: 'open', label: text('打开编辑', 'Open editor') },
                  ...(sample.status === 'pending_review' && reviewable
                    ? [{ id: 'review', label: text('进入复核', 'Review sample') }]
                    : []),
                ]"
                @action="router.push($event === 'review' ? `/annotations/${encodeURIComponent(jobId)}/review?sample=${encodeURIComponent(sample.id)}` : `/annotations/${encodeURIComponent(jobId)}/samples/${encodeURIComponent(sample.id)}`)"
              />
            </div>
          </div>
        </article>
      </div>

      <div v-else-if="samples.length && viewMode === 'list'" class="ann-table-wrap">
        <table class="ann-table" :aria-label="text('样本列表', 'Sample list')">
          <thead>
            <tr>
              <th v-if="canRun || writable || reviewable" style="width: 36px" />
              <th style="width: 60px">{{ text('序号', '#') }}</th>
              <th>{{ text('文件名', 'File name') }}</th>
              <th style="width: 108px">{{ text('分辨率', 'Resolution') }}</th>
              <th style="width: 96px">{{ text('状态', 'Status') }}</th>
              <th style="width: 80px">{{ text('对象数', 'Objects') }}</th>
              <th style="width: 88px">{{ text('操作', 'Action') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="sample in samples"
              :key="sample.id"
              :class="{ 'is-selected': selectedSamples.includes(sample.id) }"
            >
              <td v-if="canRun || writable || reviewable">
                <input
                  v-model="selectedSamples"
                  type="checkbox"
                  :value="sample.id"
                  :disabled="!selectedSamples.includes(sample.id) && selectedSamples.length >= 100"
                  :aria-label="text('选择样本', 'Select sample') + ' ' + sample.file_name"
                />
              </td>
              <td class="ann-num">#{{ sample.ordinal + 1 }}</td>
              <td>
                <button
                  type="button"
                  class="resource-table__row-action"
                  @click="router.push(`/annotations/${encodeURIComponent(jobId)}/samples/${encodeURIComponent(sample.id)}`)"
                >
                  <strong>{{ sample.file_name }}</strong>
                </button>
              </td>
              <td class="ann-num">{{ sample.width }} × {{ sample.height }}</td>
              <td><span class="annotation-state" :class="sample.status">{{ status(sample.status) }}</span></td>
              <td class="ann-num">{{ sample.draft.objects.length }}</td>
              <td>
                <div class="ann-row-actions">
                  <Button
                    size="sm"
                    variant="ghost"
                    class="ui-button--row-view"
                    @click="router.push(`/annotations/${encodeURIComponent(jobId)}/samples/${encodeURIComponent(sample.id)}`)"
                  >
                    {{ text('编辑', 'Edit') }}
                  </Button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-else class="annotation-panel annotation-empty">
        {{ job.state === 'preparing' ? text('正在准备样本…', 'Preparing samples…') : text('当前筛选下没有样本', 'No samples match this filter') }}
      </div>

      <PaginationControls
        v-if="total > limit"
        :offset="offset"
        :limit="limit"
        :item-count="samples.length"
        :total-count="total"
        :page-sizes="[]"
        :disabled="loading"
        @previous="offset = Math.max(0, offset - limit)"
        @next="offset += limit"
        @go="offset = $event"
      />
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

    <div v-if="tab === 'records'" class="ann-table-wrap">
      <table class="ann-table" :aria-label="text('操作记录', 'Activity records')">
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
      </table>
    </div>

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
  </main>
</template>

<style scoped>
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
