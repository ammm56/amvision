<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  ExternalLink,
  LayoutGrid,
  List,
  RefreshCw,
  RotateCcw,
  Square,
  Undo2,
} from '@lucide/vue'
import { useSessionStore } from '@/app/stores/session.store'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import Select from '@/shared/ui/components/Select.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import InlineMessage from '@/shared/ui/feedback/InlineMessage.vue'
import TaskProgress from '@/modules/tasks/components/TaskProgress.vue'
import { useTaskEvents } from '@/modules/tasks/composables/useTaskEvents'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { useAnnotationText } from '../composables/useAnnotationText'
import AnnotationImage from '../components/AnnotationImage.vue'
import AutoAnnotationMetricsCard from '../components/AutoAnnotationMetricsCard.vue'
import * as baseApi from '../services/annotation.service'
import * as api from '../services/auto-annotation.service'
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
const applications = ref<api.AutoAnnotationApplication[]>([])
const undoTarget = ref<api.AutoAnnotationApplication | null>(null)
const total = ref(0)
const offset = ref(0)
const limit = 20
const filter = ref<string>('')
const sort = ref<api.AutoAnnotationSampleSort>('ordinal')
const iouThreshold = ref<number>(0.5)
const metrics = ref<api.AutoAnnotationReferenceMetrics | null>(null)
const viewMode = ref<'list' | 'grid'>('list')
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const cancelConfirmOpen = ref(false)

let pollTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let epoch = 0

const canWrite = computed(() => session.hasScopes(['annotations:write']))
const taskEvents = useTaskEvents(
  () => run.value?.task_id ?? '',
  () => {
    void load()
  },
)

const canRun = computed(
  () =>
    session.hasScopes(['annotations:run']) &&
    (session.hasScopes(['models:read']) || session.hasScopes(['workflows:read'])),
)
const active = computed(() => Boolean(run.value && isWorking(run.value.state)))
const failedRows = computed(() => rows.value.filter(row => row.state === 'failed'))
const progressPercent = computed(() => {
  if (!run.value) return 0
  if (typeof run.value.percent === 'number') return run.value.percent
  const done = run.value.counts.succeeded + run.value.counts.failed
  return Math.round((100 * done) / Math.max(1, run.value.counts.total))
})

const filterChips = computed(() => {
  const r = run.value
  return [
    { id: '', label: text('全部', 'All'), count: r?.counts.total ?? 0 },
    { id: 'succeeded', label: text('成功', 'Succeeded'), count: r?.counts.succeeded ?? 0 },
    { id: 'failed', label: text('失败', 'Failed'), count: r?.counts.failed ?? 0 },
    { id: 'unfinished', label: text('待处理', 'Unfinished'), count: (r?.counts.unfinished ?? 0) + (r?.counts.cancelled ?? 0) },
    { id: 'zero_candidates', label: text('零候选', 'Zero'), count: r?.zero_candidates ?? 0 },
    { id: 'pending', label: text('待审阅', 'Pending'), count: r?.candidate_counts?.pending ?? 0 },
  ]
})

const sortOptions = computed(() => [
  { value: 'ordinal', label: text('按样本序号', 'Sample order') },
  { value: 'lowest_confidence', label: text('低置信度优先（难例）', 'Lowest confidence first') },
  { value: 'most_candidates', label: text('候选数最多优先', 'Most candidates first') },
])

const mappingRows = computed(() => {
  if (!run.value || !job.value) return []
  const labels = run.value.source.labels ?? []
  const isWorkflow = run.value.source.kind === 'workflow-app'
  const categories = new Map(job.value.rules.categories.map(c => [c.id, c.name]))
  return Object.entries(run.value.category_mapping).map(([modelId, targetId]) => ({
    modelId,
    modelLabel: isWorkflow ? modelId : labels[Number(modelId)] ?? `#${modelId}`,
    targetLabel:
      targetId === null
        ? text('忽略', 'Ignore')
        : categories.get(targetId) ?? `#${targetId}`,
  }))
})

const workflowPromptEntries = computed(() =>
  Object.entries(run.value?.text_inputs ?? {}).filter(([, val]) => String(val).trim().length > 0),
)

function isWorking(state: string) {
  return ['queued', 'running', 'waiting', 'paused'].includes(state)
}

function runStateLabel(state: string) {
  const names: Record<string, string> = {
    partial: text('部分成功', 'Partial'),
    waiting: text('等待推理空闲', 'Waiting for inference'),
    queued: text('排队中', 'Queued'),
    running: text('运行中', 'Running'),
    paused: text('已暂停', 'Paused'),
    succeeded: text('已完成', 'Succeeded'),
    cancelled: text('已取消', 'Cancelled'),
    failed: text('失败', 'Failed'),
  }
  return names[state] ?? status(state)
}

function stateTone(state: string): StatusBadgeTone {
  if (state === 'succeeded') return 'success'
  if (state === 'partial' || state === 'waiting' || state === 'cancelled') return 'warning'
  if (state === 'failed') return 'danger'
  return 'info'
}

function pendingObjects(row: api.AutoAnnotationSample) {
  return row.candidates.filter(item => item.state === 'pending').map(item => item.object)
}

async function load() {
  clearTimeout(pollTimer)
  if (!jobId.value || !runId.value) return
  const currentEpoch = ++epoch
  loading.value = true
  error.value = ''
  try {
    const [jobRes, runRes, pageRes, appRes, metricsRes] = await Promise.all([
      job.value?.id === jobId.value ? Promise.resolve(job.value) : baseApi.getJob(jobId.value),
      api.getRun(jobId.value, runId.value),
      api.runSamples(jobId.value, runId.value, offset.value, limit, filter.value, sort.value),
      api.listApplications ? api.listApplications(jobId.value, runId.value, 0, 40) : Promise.resolve({ items: [], total: 0 }),
      api.getRunMetrics
        ? api.getRunMetrics(jobId.value, runId.value, iouThreshold.value).catch(() => null)
        : Promise.resolve(null),
    ])
    if (disposed || currentEpoch !== epoch) return
    job.value = jobRes
    run.value = runRes
    rows.value = pageRes.items
    applications.value = appRes.items
    metrics.value = metricsRes
    total.value = pageRes.total
    if (isWorking(runRes.state)) {
      taskEvents.start()
      pollTimer = setTimeout(() => void load(), taskEvents.streamState.value?.connected ? 5000 : 1500)
    } else {
      taskEvents.stop()
    }
  } catch (cause) {
    if (!disposed && currentEpoch === epoch) error.value = (cause as Error).message
  } finally {
    if (!disposed && currentEpoch === epoch) loading.value = false
  }
}

function setFilter(next: string) {
  filter.value = next
  offset.value = 0
}

async function confirmCancel() {
  if (!run.value || busy.value) return
  busy.value = true
  error.value = ''
  cancelConfirmOpen.value = false
  try {
    await api.cancelRun(jobId.value, run.value.id)
    await load()
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}

async function handleRetry(scope: 'failed' | 'unfinished') {
  if (!run.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const nextRun = await api.retryRun(jobId.value, run.value.id, scope)
    await router.push(
      `/annotations/${encodeURIComponent(jobId.value)}/auto-label/runs/${encodeURIComponent(nextRun.id)}`,
    )
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}

function openReview(sampleId?: string) {
  const path = `/annotations/${encodeURIComponent(jobId.value)}/auto-label/runs/${encodeURIComponent(runId.value)}/review`
  void router.push(sampleId ? { path, query: { sample: sampleId } } : path)
}

async function confirmUndoApplication() {
  const target = undoTarget.value
  if (!target || busy.value || !api.undoApplication) return
  busy.value = true
  error.value = ''
  undoTarget.value = null
  try {
    await api.undoApplication(jobId.value, runId.value, target.id)
    await load()
  } catch (cause) {
    error.value = (cause as Error).message
  } finally {
    busy.value = false
  }
}

async function reloadMetrics() {
  if (!jobId.value || !runId.value || !api.getRunMetrics) return
  try {
    metrics.value = await api.getRunMetrics(jobId.value, runId.value, iouThreshold.value)
  } catch (cause) {
    error.value = (cause as Error).message
  }
}

watch([jobId, runId], () => {
  offset.value = 0
  filter.value = ''
  sort.value = 'ordinal'
  void load()
})
watch([offset, filter, sort], () => void load())
watch(iouThreshold, () => void reloadMetrics())
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(pollTimer)
})
void load()
</script>

<template>
  <section class="annotation-page ann-run-page">
    <header class="annotation-header">
      <div class="ann-row-actions">
        <Button
          size="sm"
          variant="ghost"
          @click="router.push(`/annotations/${encodeURIComponent(jobId)}/auto-label`)"
        >
          <ArrowLeft :size="15" />
          {{ text('返回自动标注', 'Back to auto-label') }}
        </Button>
        <h1>{{ job?.name || text('自动标注运行', 'Auto-label run') }}</h1>
        <span v-if="run" class="annotation-badge">
          {{ run.mode === 'trial' ? text('试跑', 'Trial') : text('批量', 'Batch') }}
        </span>
        <StatusBadge
          v-if="run"
          :tone="stateTone(run.state)"
          with-dot
          :label="runStateLabel(run.state)"
        />
      </div>

      <div class="ann-row-actions">
        <Button size="sm" variant="secondary" :disabled="loading" @click="load">
          <RefreshCw :size="14" />
          {{ text('刷新', 'Refresh') }}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          @click="router.push(run?.source.kind === 'workflow-app' ? '/workflows/apps' : '/deployments')"
        >
          <ExternalLink :size="14" />
          {{ run?.source.kind === 'workflow-app' ? text('前往应用', 'Workflow Apps') : text('查看部署', 'Deployments') }}
        </Button>
        <Button
          v-if="active && canRun"
          size="sm"
          variant="danger"
          :disabled="busy"
          @click="cancelConfirmOpen = true"
        >
          <Square :size="13" />
          {{ text('取消运行', 'Cancel run') }}
        </Button>
        <Button
          v-if="run && !active && canRun && run.counts.failed > 0"
          size="sm"
          variant="secondary"
          :disabled="busy"
          @click="handleRetry('failed')"
        >
          <RotateCcw :size="14" />
          {{ text(`重试失败项 (${run.counts.failed})`, `Retry failed (${run.counts.failed})`) }}
        </Button>
        <Button
          v-if="run && !active && canRun && (run.counts.unfinished > 0 || run.counts.cancelled > 0)"
          size="sm"
          variant="secondary"
          :disabled="busy"
          @click="handleRetry('unfinished')"
        >
          {{
            text(
              `继续剩余 (${run.counts.unfinished + run.counts.cancelled})`,
              `Resume remaining (${run.counts.unfinished + run.counts.cancelled})`,
            )
          }}
        </Button>
        <Button
          v-if="run && run.counts.succeeded > 0"
          size="sm"
          variant="primary"
          @click="openReview()"
        >
          {{ text('审阅候选', 'Review candidates') }}
        </Button>
      </div>
    </header>

    <InlineError :message="error || null" />

    <!-- 进度与状态摘要卡（10px 单色进度条 + 独立计数器） -->
    <section v-if="run" class="annotation-panel ann-run-summary">
      <div class="ann-run-progress">
        <TaskProgress
          :percent="progressPercent"
          :failed="run.state === 'failed'"
          :label="text(`整体进度 ${run.counts.succeeded + run.counts.failed} / ${run.counts.total}`, `Progress ${run.counts.succeeded + run.counts.failed} / ${run.counts.total}`)"
        />
      </div>

      <div class="ann-run-stats-grid">
        <div class="ann-stat-cell">
          <small>{{ text('成功样本', 'Succeeded') }}</small>
          <strong>{{ run.counts.succeeded }} / {{ run.counts.total }}</strong>
        </div>
        <div class="ann-stat-cell">
          <small>{{ text('零候选', 'Zero candidates') }}</small>
          <strong>{{ run.zero_candidates ?? 0 }}</strong>
        </div>
        <div class="ann-stat-cell">
          <small>{{ text('失败样本', 'Failed') }}</small>
          <strong>{{ run.counts.failed }}</strong>
        </div>
        <div class="ann-stat-cell">
          <small>{{ text('未完成 / 已取消', 'Unfinished / Cancelled') }}</small>
          <strong>{{ run.counts.unfinished + run.counts.cancelled }}</strong>
        </div>
        <div v-if="run.candidate_counts" class="ann-stat-cell">
          <small>{{ text('候选（待审 / 已转草稿）', 'Candidates (Pending / Accepted)') }}</small>
          <strong>{{ run.candidate_counts.pending }} / {{ run.candidate_counts.accepted }}</strong>
        </div>
      </div>

      <InlineMessage
        v-if="run.state === 'waiting'"
        tone="warning"
        :message="text('目标实例当前繁忙，正在退避等待可用槽位；已完成样本可先进入审阅。', 'Target busy, backing off before retry. Completed samples can be reviewed already.')"
      >
        <template #actions>
          <Button size="sm" variant="secondary" @click="router.push(`/annotations/${encodeURIComponent(jobId)}/auto-label`)">
            {{ text('更换来源并新建', 'Switch source') }}
          </Button>
        </template>
      </InlineMessage>
      <InlineMessage
        v-else-if="run.state === 'partial'"
        tone="warning"
        :message="text('本次运行存在部分样本失败；已成功样本与候选已安全持久化，可先审阅，或点击“重试失败项”。', 'Partial failure: completed samples are saved safely; review them or retry failed samples.')"
      />
      <InlineMessage
        v-else-if="run.state === 'cancelled'"
        tone="info"
        :message="text('已停止后续样本派发，并完整保留已完成样本结果；可随时点击“继续剩余”从断点创建续跑任务。', 'Dispatch stopped cleanly with completed results preserved; use Resume remaining to continue.')"
      />
      <InlineMessage
        v-if="run.error"
        tone="danger"
        :message="run.error"
      >
        <template
          v-if="run.error.includes('版本') || run.error.includes('停止') || run.error.includes('不可用')"
          #actions
        >
          <Button
            size="sm"
            variant="secondary"
            @click="router.push(`/annotations/${encodeURIComponent(jobId)}/auto-label`)"
          >
            {{ text('重新选择来源并试跑', 'Reselect source & trial') }}
          </Button>
        </template>
      </InlineMessage>
    </section>

    <AutoAnnotationMetricsCard
      v-if="run"
      :metrics="metrics"
      :loading="loading"
      :iou-threshold="iouThreshold"
      @update:iou-threshold="iouThreshold = $event"
    />

    <!-- 主内容区：左侧样本处理明细，右侧固定来源与失败概览 -->
    <div v-if="run" class="ann-run-layout">
      <section class="annotation-panel ann-run-main">
        <div class="ann-filter-row">
          <div class="ann-count-tabs" role="tablist" :aria-label="text('样本结果筛选', 'Result filter')">
            <button
              v-for="chip in filterChips"
              :key="chip.id"
              type="button"
              role="tab"
              :aria-selected="filter === chip.id"
              class="ann-count-pill"
              :class="{ 'is-active': filter === chip.id }"
              @click="setFilter(chip.id)"
            >
              {{ chip.label }} <span>{{ chip.count }}</span>
            </button>
          </div>
          <div class="ann-filter-tools">
            <div class="ann-sort-select">
              <Select
                :model-value="sort"
                floating
                :options="sortOptions"
                :aria-label="text('样本排序方式', 'Sample sort order')"
                @update:model-value="sort = $event as api.AutoAnnotationSampleSort; offset = 0"
              />
            </div>
            <div class="ann-view-toggle">
              <button type="button" :class="{ 'is-active': viewMode === 'list' }" :aria-label="text('列表视图', 'List view')" @click="viewMode = 'list'">
                <List :size="15" />
              </button>
              <button type="button" :class="{ 'is-active': viewMode === 'grid' }" :aria-label="text('网格视图', 'Grid view')" @click="viewMode = 'grid'">
                <LayoutGrid :size="15" />
              </button>
            </div>
          </div>
        </div>

        <EmptyState
          v-if="!rows.length"
          :title="text('当前筛选下没有运行样本记录', 'No samples match this filter')"
        />

        <ResourceTable
          v-else-if="viewMode === 'list'"
          class="ann-table-wrap ann-table"
          :label="text('样本处理明细', 'Run sample details')"
        >
          <colgroup>
            <col style="width: 72px" />
            <col />
            <col style="width: 112px" />
            <col style="width: 80px" />
            <col style="width: 96px" />
            <col style="width: 136px" />
          </colgroup>
          <thead>
            <tr>
              <th>{{ text('序号', '#') }}</th>
              <th>{{ text('样本文件', 'Sample') }}</th>
              <th>{{ text('状态', 'Status') }}</th>
              <th>{{ text('耗时', 'Latency') }}</th>
              <th>{{ text('候选数', 'Candidates') }}</th>
              <th>{{ text('操作', 'Actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in rows" :key="row.sample_id">
              <td class="ann-num">#{{ (row.ordinal ?? 0) + 1 }}</td>
              <td :title="row.error ? `${row.file_name} · ${row.error}` : row.file_name">
                <strong class="ann-ellipsis">{{ row.file_name }}</strong>
                <div v-if="row.error" class="annotation-muted ann-ellipsis" style="color: var(--am-danger-text, #dc2626); font-size: 12px">
                  {{ row.error }}
                </div>
              </td>
              <td>
                <StatusBadge :tone="stateTone(row.state)" with-dot :label="runStateLabel(row.state)" />
              </td>
              <td class="ann-num">{{ row.elapsed_ms !== null ? `${row.elapsed_ms} ms` : '—' }}</td>
              <td class="ann-num">
                {{ row.candidates.length }}
                <div
                  v-if="row.min_score !== null && row.min_score !== undefined"
                  class="annotation-muted"
                  style="font-size: 11px"
                >
                  {{ text('最低', 'min') }} {{ Math.round(row.min_score * 100) }}%
                </div>
              </td>
              <td class="ann-actions-cell">
                <div class="ann-row-actions">
                  <Button v-if="row.state === 'succeeded'" size="sm" variant="ghost" @click="openReview(row.sample_id)">
                    {{ text('审阅', 'Review') }}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    @click="router.push(`/annotations/${encodeURIComponent(jobId)}/samples/${encodeURIComponent(row.sample_id)}`)"
                  >
                    {{ text('编辑', 'Edit') }}
                  </Button>
                </div>
              </td>
            </tr>
          </tbody>
        </ResourceTable>

        <div v-else class="ann-sample-grid">
          <article v-for="row in rows" :key="row.sample_id" class="ann-sample-card">
            <button type="button" class="ann-sample-card__media" @click="openReview(row.sample_id)">
              <AnnotationImage
                :job="jobId"
                :sample="row.sample_id"
                :alt="row.file_name"
                :preview="row"
                :categories="job?.rules.categories"
                :classification="job?.task_type === 'classification'"
                :candidates="pendingObjects(row)"
              />
            </button>
            <div class="ann-sample-card__footer">
              <div class="ann-sample-card__info">
                <strong class="ann-sample-card__name" :title="row.file_name">{{ row.file_name }}</strong>
                <span class="ann-sample-card__meta">
                  <span>#{{ (row.ordinal ?? 0) + 1 }}</span>
                  <span>{{ row.candidates.length }} {{ text('候选', 'cand') }}</span>
                  <span v-if="row.min_score !== null && row.min_score !== undefined">
                    {{ text('最低', 'min') }} {{ Math.round(row.min_score * 100) }}%
                  </span>
                  <StatusBadge :tone="stateTone(row.state)" with-dot :label="runStateLabel(row.state)" />
                </span>
              </div>
            </div>
          </article>
        </div>

        <PaginationControls
          v-if="total > limit"
          :offset="offset"
          :limit="limit"
          :item-count="rows.length"
          :total-count="total"
          :page-sizes="[]"
          :disabled="loading"
          @previous="offset = Math.max(0, offset - limit)"
          @next="offset += limit"
          @go="offset = $event"
        />
      </section>

      <aside class="ann-run-aside">
        <section class="annotation-panel ann-aside-card">
          <strong>{{ text('固定配置快照', 'Run snapshot') }}</strong>
          <dl class="ann-kv-list">
            <template v-if="run.source.kind === 'workflow-app'">
              <div><dt>{{ text('应用名称', 'Workflow App') }}</dt><dd>{{ run.source.name }}</dd></div>
              <div><dt>{{ text('应用版本', 'Version') }}</dt><dd>{{ run.source.display_version || run.source.workflow_app_version_id || '—' }}</dd></div>
              <div><dt>{{ text('图像输入', 'Image input') }}</dt><dd>{{ run.image_input || '—' }}</dd></div>
              <div><dt>{{ text('输出结果', 'Output') }}</dt><dd>{{ run.output_binding || '—' }}</dd></div>
              <div><dt>{{ text('类别字段', 'Category field') }}</dt><dd>{{ run.category_field || 'class_name' }}</dd></div>
              <div v-for="[key, val] in workflowPromptEntries" :key="key">
                <dt>{{ key }}</dt>
                <dd>{{ val }}</dd>
              </div>
              <div><dt>{{ text('分数阈值', 'Threshold') }}</dt><dd>{{ run.score_threshold ?? text('未限制', 'None') }}</dd></div>
            </template>
            <template v-else>
              <div><dt>{{ text('部署实例', 'Deployment') }}</dt><dd>{{ run.source.name }}</dd></div>
              <div><dt>{{ text('模型版本', 'Version') }}</dt><dd>{{ run.source.model_version_id }}</dd></div>
              <div><dt>{{ text('推理后端', 'Backend') }}</dt><dd>{{ run.source.backend }}</dd></div>
              <div><dt>{{ text('执行设备', 'Device') }}</dt><dd>{{ run.source.device }}</dd></div>
              <div><dt>{{ text('分数阈值', 'Threshold') }}</dt><dd>{{ run.score_threshold ?? text('未限制', 'None') }}</dd></div>
            </template>
            <div>
              <dt>{{ text('应用模式', 'Apply mode') }}</dt>
              <dd>{{ run.apply_mode === 'auto_write_draft' ? text('自动写入草稿（需复核）', 'Auto-write draft') : text('生成待审候选', 'Review candidates') }}</dd>
            </div>
            <div><dt>{{ text('创建时间', 'Created') }}</dt><dd>{{ formatSystemDateTime(run.created_at, 'minutes') }}</dd></div>
          </dl>

          <strong style="margin-top: 6px">{{ text('类别映射', 'Class mapping') }}</strong>
          <ul class="ann-mapping-list">
            <li v-for="item in mappingRows" :key="item.modelId">
              <span>{{ item.modelLabel }}</span>
              <span>→ {{ item.targetLabel }}</span>
            </li>
          </ul>
        </section>

        <section v-if="applications.length" class="annotation-panel ann-aside-card">
          <strong>{{ text('草稿写入与撤销记录', 'Draft applications') }} ({{ applications.length }})</strong>
          <ul class="ann-failed-list">
            <li v-for="app in applications" :key="app.id">
              <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px">
                <strong>{{ app.file_name }}</strong>
                <span class="annotation-badge">
                  {{
                    app.mode === 'undo'
                      ? text('已撤销', 'Undone')
                      : app.mode === 'auto_write'
                        ? text('自动写草稿', 'Auto-written')
                        : text('审阅接受', 'Accepted')
                  }}
                </span>
              </div>
              <small>
                r{{ app.before_revision }} → r{{ app.after_revision }} · {{ app.object_ids.length }} {{ text('对象', 'objects') }}
                <template v-if="app.reverted_by_application_id"> · {{ text('已补偿撤回', 'Reverted') }}</template>
              </small>
              <Button
                v-if="canWrite && app.mode !== 'undo' && !app.reverted_by_application_id"
                size="sm"
                variant="ghost"
                :disabled="busy"
                style="justify-self: start; margin-top: 2px"
                @click="undoTarget = app"
              >
                <Undo2 :size="13" />
                {{ text('撤销此次写入', 'Undo application') }}
              </Button>
            </li>
          </ul>
        </section>

        <section v-if="failedRows.length" class="annotation-panel ann-aside-card">
          <strong>{{ text('本页失败样本', 'Failed samples') }} ({{ failedRows.length }})</strong>
          <ul class="ann-failed-list">
            <li v-for="item in failedRows" :key="item.sample_id">
              <strong>{{ item.file_name }}</strong>
              <small>{{ item.error || text('执行失败', 'Failed') }}</small>
            </li>
          </ul>
        </section>
      </aside>
    </div>

    <ConfirmDialog
      v-if="cancelConfirmOpen"
      :title="text('取消自动标注运行', 'Cancel auto-label run')"
      :message="text('将停止后续尚未派发样本；已经完成的样本结果与候选会继续保留。', 'Remaining queued samples will stop; completed results will stay intact.')"
      :confirm-label="text('确认取消运行', 'Confirm cancel')"
      :cancel-label="text('继续运行', 'Keep running')"
      confirm-variant="danger"
      @confirm="confirmCancel"
      @cancel="cancelConfirmOpen = false"
    />

    <ConfirmDialog
      v-if="undoTarget"
      :title="text('撤销此次草稿写入', 'Undo draft application')"
      :message="text(`将从样本「${undoTarget.file_name}」的当前草稿中移除本次写入的 ${undoTarget.object_ids.length} 个对象（不改动历史版本）；若对象已被人工修改则安全拒绝。`, `Remove ${undoTarget.object_ids.length} objects added to ${undoTarget.file_name} without affecting history.`)"
      :confirm-label="text('确认撤销写入', 'Confirm undo')"
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="danger"
      @confirm="confirmUndoApplication"
      @cancel="undoTarget = null"
    />
  </section>
</template>

<style scoped>
.ann-run-summary {
  display: grid;
  gap: 12px;
}
.ann-run-progress :deep(.task-progress__track) {
  height: 10px;
}
.ann-run-stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
}
.ann-stat-cell {
  display: grid;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-soft);
}
.ann-stat-cell small {
  font-size: 12px;
  color: var(--am-text-muted);
}
.ann-stat-cell strong {
  font-size: 16px;
  color: var(--am-text-strong);
  font-variant-numeric: tabular-nums;
}
.ann-run-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 310px;
  gap: 14px;
  align-items: start;
}
.ann-run-main {
  display: grid;
  gap: 12px;
  min-width: 0;
}
.ann-filter-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.ann-filter-tools {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.ann-sort-select {
  min-width: 184px;
}
.ann-view-toggle {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-sm);
  background: var(--am-surface-muted);
}
.ann-view-toggle button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 28px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--am-text-muted);
  cursor: pointer;
}
.ann-view-toggle button.is-active {
  background: var(--am-surface);
  color: var(--am-brand-primary);
}
.ann-run-aside {
  display: grid;
  gap: 12px;
}
.ann-aside-card {
  display: grid;
  gap: 10px;
}
.ann-aside-card strong {
  font-size: 13px;
  color: var(--am-text-strong);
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
.ann-kv-list dt {
  color: var(--am-text-muted);
}
.ann-kv-list dd {
  margin: 0;
  color: var(--am-text-strong);
  font-weight: 500;
  text-align: right;
  word-break: break-all;
}
.ann-mapping-list,
.ann-failed-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 6px;
  font-size: 12px;
}
.ann-mapping-list li {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px;
  border-radius: 6px;
  background: var(--am-surface-muted);
}
.ann-failed-list li {
  display: grid;
  gap: 2px;
  padding: 6px 8px;
  border-radius: 6px;
  border: 1px solid color-mix(in srgb, #ef4444 28%, var(--am-border));
  background: color-mix(in srgb, #ef4444 8%, var(--am-surface));
}
.ann-failed-list small {
  color: var(--am-danger-text, #dc2626);
}
@media (max-width: 1120px) {
  .ann-run-layout {
    grid-template-columns: 1fr;
  }
}
</style>
