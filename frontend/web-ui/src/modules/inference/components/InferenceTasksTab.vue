<template>
  <section class="inf-tasks-panel paged-workbench__region">
    <ListToolbar class="inf-tasks-toolbar">
      <template #search>
        <SearchField v-model="searchQuery" placeholder="搜索任务名称" aria-label="搜索任务名称" clear-label="清空搜索" @update:model-value="offset = 0" />
      </template>

      <SelectField
        fit-options
        :model-value="typeFilter"
        :options="typeFilterOptions"
        aria-label="任务来源类型"
        floating
        @update:model-value="selectTypeFilter"
      />

      <SelectField
        fit-options
        :model-value="statusFilter"
        :options="statusFilterOptions"
        aria-label="任务状态"
        floating
        @update:model-value="selectStatusFilter"
      />

      <Button variant="secondary" :loading="loading" @click="loadAll()">
        <RefreshCw v-if="!loading" :size="14" />
        刷新
      </Button>
    </ListToolbar>

    <InlineError :message="errorMessage" />

    <PageLoading v-if="loading && !loaded" />
    <div v-else class="paged-list">
      <div class="inf-tasks-table-wrap paginated-table">
        <table class="inf-tasks-table">
          <colgroup>
            <col /><col style="width:9%" /><col style="width:21%" />
            <col style="width:12%" /><col style="width:13%" /><col style="width:17%" /><col class="inf-actions-column" />
          </colgroup>
          <thead>
            <tr>
              <th>任务名称</th>
              <th>类型</th>
              <th>部署</th>
              <th>进度</th>
              <th>结果</th>
              <th>创建时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody v-if="pagedRows.length > 0">
            <tr v-for="row in pagedRows" :key="`${row.kind}-${row.id}`">
              <td>
                <button type="button" class="resource-table__row-action" :title="row.title" @click="inspectRow(row)">{{ row.title }}</button>
              </td>
              <td class="col-kind">{{ row.kindLabel }}</td>
              <td class="col-deploy">
                <span :title="row.deploymentName">{{ row.deploymentName }}</span>
              </td>
              <td class="col-progress">
                <div class="inf-progress-cell">
                  <span>{{ row.completedItems }} / {{ row.totalItems }}</span>
                  <div class="inf-progress-track">
                    <div class="inf-progress-fill" :style="{ width: `${row.progressPercent}%` }" />
                  </div>
                </div>
              </td>
              <td class="col-result">
                <div class="inf-result-cell">
                  <span class="inf-dot-status">
                    <span class="inf-dot" :class="`is-${statusTone(row.status)}`" />
                    <span :title="formatStatusLabel(row.status)">{{ formatStatusLabel(row.status) }}</span>
                  </span>
                  <small v-if="row.subSummary" :title="row.subSummary">{{ row.subSummary }}</small>
                </div>
              </td>
              <td class="col-time"><span :title="formatSystemDateTime(row.createdAt)">{{ formatSystemDateTime(row.createdAt) }}</span></td>
              <td class="col-actions">
                <div class="inf-row-actions">
                  <Button size="sm" variant="ghost" class="ui-button--row-view" @click="inspectRow(row)">
                    查看
                  </Button>
                  <Button
                    v-if="row.canCancel"
                    size="sm"
                    variant="ghost"
                    @click="pendingCancelRow = row"
                  >
                    取消
                  </Button>
                  <Button
                    v-if="row.canDelete"
                    size="sm"
                    variant="ghost"
                    class="ui-button--row-danger"
                    @click="pendingDeleteRow = row"
                  >
                    删除
                  </Button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>

        <div v-if="!loading && filteredRows.length === 0" class="inf-tasks-empty">
          <FileText :size="36" class="inf-tasks-empty__icon" />
          <p>{{ allRows.length === 0 ? '暂无推理任务' : '无匹配的推理任务' }}</p>
          <Button v-if="allRows.length === 0" size="sm" variant="secondary" @click="emit('back-workbench')">
            返回工作台
          </Button>
          <Button v-else size="sm" variant="secondary" @click="resetFilters">
            清空筛选
          </Button>
        </div>
      </div>

      <PaginationControls
        v-if="filteredRows.length > 0"
        :offset="offset"
        :limit="pageSize"
        :item-count="pagedRows.length"
        :total-count="filteredRows.length"
        :disabled="loading"
        @previous="offset = Math.max(0, offset - pageSize)"
        @next="offset = offset + pageSize"
        @go="offset = $event"
        @update:limit="changePageSize"
      />
    </div>

    <Teleport to="body">
      <div
        v-if="pendingCancelRow"
        class="inf-modal-backdrop"
        role="dialog"
        aria-modal="true"
        aria-label="取消推理任务"
        @click.self="pendingCancelRow = null"
      >
        <div class="inf-confirm-modal">
          <header class="inf-confirm-modal__head">
            <div class="inf-confirm-modal__title">
              <AlertCircle :size="18" class="is-warn" />
              <h3>取消推理任务?</h3>
            </div>
            <button type="button" class="inf-modal-x" aria-label="关闭" @click="pendingCancelRow = null">
              <X :size="16" />
            </button>
          </header>
          <div class="inf-confirm-modal__body">
            <p class="inf-confirm-modal__target">任务：{{ pendingCancelRow.title }}</p>
            <div class="inf-confirm-stats">
              <div>
                <small>已完成</small>
                <strong>{{ pendingCancelRow.completedItems }} / {{ pendingCancelRow.totalItems }}</strong>
              </div>
              <div>
                <small>未执行</small>
                <strong>{{ Math.max(0, pendingCancelRow.totalItems - pendingCancelRow.completedItems) }}</strong>
              </div>
            </div>
            <p class="inf-confirm-modal__hint">取消后将保留已完成的结果，正在执行的样本可能完成。</p>
          </div>
          <footer class="inf-confirm-modal__foot">
            <Button variant="secondary" @click="pendingCancelRow = null">继续执行</Button>
            <Button
              variant="primary"
              class="inf-btn-warn"
              :loading="actionBusy"
              @click="confirmCancelTask"
            >
              确认取消
            </Button>
          </footer>
        </div>
      </div>

      <div
        v-if="pendingDeleteRow"
        class="inf-modal-backdrop"
        role="dialog"
        aria-modal="true"
        aria-label="删除任务记录"
        @click.self="pendingDeleteRow = null"
      >
        <div class="inf-confirm-modal">
          <header class="inf-confirm-modal__head">
            <div class="inf-confirm-modal__title">
              <AlertTriangle :size="18" class="is-danger" />
              <h3>{{ pendingDeleteRow.kind === 'batch' ? '删除批量任务?' : '删除推理记录?' }}</h3>
            </div>
            <button type="button" class="inf-modal-x" aria-label="关闭" @click="pendingDeleteRow = null">
              <X :size="16" />
            </button>
          </header>
          <div class="inf-confirm-modal__body">
            <p class="inf-confirm-modal__target">确认删除 “{{ pendingDeleteRow.title }}” 及其关联产物文件？</p>
            <p class="inf-confirm-modal__hint">若结果文件清理失败，记录将被保留以便重试删除。</p>
          </div>
          <footer class="inf-confirm-modal__foot">
            <Button variant="secondary" @click="pendingDeleteRow = null">取消</Button>
            <Button variant="danger" :loading="actionBusy" @click="confirmDeleteTask">
              确认删除
            </Button>
          </footer>
        </div>
      </div>
    </Teleport>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { anomalySummary } from '../anomaly-result'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { revalidateWorkbenchList } from '@/shared/api/workbench-snapshot'
import { AlertCircle, AlertTriangle, FileText, RefreshCw, X } from '@lucide/vue'

import { getTaskDeployment, type ModelTaskType, type TaskDeploymentInstance } from '@/modules/deployments/services/deployment.service'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { getErrorMessage } from '@/shared/api/error'
import Button from '@/shared/ui/components/Button.vue'
import ListToolbar from '@/shared/ui/components/ListToolbar.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import {
  cancelBatchInferenceTask,
  deleteBatchInferenceTask,
  deleteDirectInferenceRecord,
  listBatchInferenceTasks,
  listDirectInferenceRecords,
  listTaskInferenceTasks,
  SUPPORTED_INFERENCE_TASK_TYPES,
  type BatchInferenceTask,
  type DirectInferenceRecordSummary,
  type TaskInferenceTaskSummary,
} from '../services/inference.service'

interface UnifiedTaskRow {
  kind: 'batch' | 'async' | 'direct'
  id: string
  title: string
  kindLabel: string
  deploymentName: string
  taskType: ModelTaskType
  totalItems: number
  completedItems: number
  progressPercent: number
  status: string
  subSummary: string
  createdAt: string
  canCancel: boolean
  canDelete: boolean
  rawAsync?: TaskInferenceTaskSummary
}

const props = withDefaults(
  defineProps<{
    projectId: string
    deployments: TaskDeploymentInstance[]
    canWriteTasks?: boolean
  }>(),
  {
    canWriteTasks: true,
  },
)

const emit = defineEmits<{
  'open-create': []
  'open-batch': [batchTaskId: string]
  'open-direct-record': [recordId: string]
  'open-async-task': [task: TaskInferenceTaskSummary & { task_type: ModelTaskType }]
  'back-workbench': []
}>()

const loading = ref(false)
const loaded = ref(false)
let listRequest = 0
let listController: AbortController | undefined
let disposed = false
let projectRevision = 0
const actionBusy = ref(false)
const errorMessage = ref<string | null>(null)
const searchQuery = ref('')
const typeFilter = ref<'all' | 'batch' | 'async' | 'direct'>('all')
const statusFilter = ref('')
const offset = ref(0)
const pageSize = ref(20)

const batchTasks = ref<BatchInferenceTask[]>([])
const asyncTasks = ref<Array<TaskInferenceTaskSummary & { task_type: ModelTaskType }>>([])
const directRecords = ref<DirectInferenceRecordSummary[]>([])
const resolvedNames = ref(new Map<string, string>())

const pendingCancelRow = ref<UnifiedTaskRow | null>(null)
const pendingDeleteRow = ref<UnifiedTaskRow | null>(null)
let pollTimer: number | undefined

const typeFilterOptions = [
  { label: '全部类型', value: 'all' },
  { label: '批量', value: 'batch' },
  { label: '异步', value: 'async' },
  { label: '同步保存', value: 'direct' },
]

const statusFilterOptions = [
  { label: '全部状态', value: '' },
  { label: '排队中', value: 'queued' },
  { label: '执行中', value: 'running' },
  { label: '已完成', value: 'succeeded' },
  { label: '部分失败', value: 'partial_failed' },
  { label: '失败', value: 'failed' },
  { label: '已取消', value: 'cancelled' },
]



const deploymentNameMap = computed(() => {
  const map = new Map(resolvedNames.value)
  for (const dep of props.deployments) {
    map.set(dep.deployment_instance_id, dep.display_name || dep.deployment_instance_id)
  }
  return map
})

const allRows = computed<UnifiedTaskRow[]>(() => {
  const rows: UnifiedTaskRow[] = []

  for (const b of batchTasks.value) {
    const parts: string[] = []
    if (b.succeeded_items > 0) parts.push(`成功 ${b.succeeded_items}`)
    if (b.failed_items > 0) parts.push(`失败 ${b.failed_items}`)
    if (b.skipped_items > 0) parts.push(`未执行 ${b.skipped_items}`)
    rows.push({
      kind: 'batch',
      id: b.batch_task_id,
      title: b.display_name || b.batch_task_id,
      kindLabel: '批量',
      deploymentName:
        b.deployment_display_name ||
        deploymentNameMap.value.get(b.deployment_instance_id) ||
        b.deployment_instance_id,
      taskType: (b.task_type as ModelTaskType) || 'detection',
      totalItems: Math.max(1, b.total_items),
      completedItems: b.completed_items,
      progressPercent: Math.min(100, Math.round((b.completed_items / Math.max(1, b.total_items)) * 100)),
      status: b.state,
      subSummary: parts.join(' ') || `共 ${b.total_items} 项`,
      createdAt: b.created_at,
      canCancel: props.canWriteTasks && (b.state === 'queued' || b.state === 'running'),
      canDelete: props.canWriteTasks && !['queued', 'running'].includes(b.state),
    })
  }

  for (const a of asyncTasks.value) {
    const terminal = ['succeeded', 'failed', 'cancelled'].includes(a.state)
    const countText = a.task_type === 'anomaly' && a.state === 'succeeded'
      ? anomalySummary(a.result_summary)
      : typeof a.item_count === 'number' ? `目标 ${a.item_count}` : a.error_message || ''
    rows.push({
      kind: 'async',
      id: a.task_id,
      title: a.display_name || a.task_id,
      kindLabel: '异步',
      deploymentName: deploymentNameMap.value.get(a.deployment_instance_id) || a.deployment_instance_id,
      taskType: a.task_type,
      totalItems: 1,
      completedItems: terminal ? 1 : 0,
      progressPercent: terminal ? 100 : a.state === 'running' ? 50 : 0,
      status: a.state,
      subSummary: countText,
      createdAt: a.created_at,
      canCancel: false,
      canDelete: false,
      rawAsync: a,
    })
  }

  for (const r of directRecords.value) {
    const latencyText =
      typeof r.latency_ms === 'number' ? `${r.latency_ms.toFixed(1)} ms` : ''
    rows.push({
      kind: 'direct',
      id: r.record_id,
      title: r.input_label || r.record_id,
      kindLabel: '同步保存',
      deploymentName:
        r.deployment_display_name ||
        deploymentNameMap.value.get(r.deployment_instance_id) ||
        r.deployment_instance_id,
      taskType: r.task_type,
      totalItems: 1,
      completedItems: 1,
      progressPercent: 100,
      status: 'succeeded',
      subSummary: [r.task_type === 'anomaly' ? anomalySummary(r.result_summary) : `目标 ${r.item_count}`, latencyText].filter(Boolean).join(' · '),
      createdAt: r.created_at,
      canCancel: false,
      canDelete: props.canWriteTasks,
    })
  }

  rows.sort((a, b) => (a.createdAt < b.createdAt ? 1 : a.createdAt > b.createdAt ? -1 : 0))
  return rows
})

const filteredRows = computed(() => {
  const kw = searchQuery.value.trim().toLowerCase()
  return allRows.value.filter((row) => {
    if (typeFilter.value !== 'all' && row.kind !== typeFilter.value) return false
    if (statusFilter.value && row.status !== statusFilter.value) return false
    if (!kw) return true
    return (
      row.title.toLowerCase().includes(kw) ||
      row.deploymentName.toLowerCase().includes(kw) ||
      row.id.toLowerCase().includes(kw)
    )
  })
})

const pagedRows = computed(() =>
  filteredRows.value.slice(offset.value, offset.value + pageSize.value),
)

const hasActiveTasks = computed(() =>
  allRows.value.some((r) => r.status === 'queued' || r.status === 'running'),
)

watch(
  () => props.projectId,
  () => {
    projectRevision++
    listRequest++
    listController?.abort()
    listController = undefined
    syncPolling(false)
    loading.value = false
    pendingCancelRow.value = null
    pendingDeleteRow.value = null
    actionBusy.value = false
    errorMessage.value = null
    offset.value = 0
    loaded.value = false
    resolvedNames.value = new Map()
    batchTasks.value = []
    directRecords.value = []
    asyncTasks.value = []
    void loadAll()
  },
  { flush: 'sync' },
)

watch([batchTasks, directRecords, asyncTasks], async (_, __, onCleanup) => {
  const request = new AbortController()
  onCleanup(() => request.abort())
  const candidates = [
    ...asyncTasks.value,
    ...batchTasks.value.filter(task => !task.deployment_display_name),
    ...directRecords.value.filter(record => !record.deployment_display_name),
  ]
  const missing = new Map(candidates.map(item => [item.deployment_instance_id, item.task_type]))
  for (const [id, taskType] of missing) {
    if (request.signal.aborted) return
    if (deploymentNameMap.value.has(id)) continue
    const deployment = await getTaskDeployment(taskType, id, request.signal).catch(() => null)
    if (request.signal.aborted) return
    if (deployment) resolvedNames.value.set(id, deployment.display_name || id)
  }
})

watch(hasActiveTasks, (active) => {
  syncPolling(active)
})

onMounted(() => {
  void loadAll()
})

onBeforeUnmount(() => {
  disposed = true
  projectRevision++
  listRequest++
  listController?.abort()
  listController = undefined
  syncPolling(false)
})

function syncPolling(active: boolean): void {
  if (pollTimer) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
  if (active && !disposed) {
    pollTimer = window.setInterval(() => {
      void loadAll(true)
    }, 3000)
  }
}

async function loadAll(silent = false): Promise<void> {
  const projectId = props.projectId
  if (disposed || !projectId) return
  if (silent && listController) return
  listController?.abort()
  const controller = new AbortController()
  listController = controller
  const request = ++listRequest
  const isCurrent = () => !disposed && !controller.signal.aborted
    && props.projectId === projectId && request === listRequest
  if (!silent) loading.value = true
  errorMessage.value = null
  const fetchLists = (signal: AbortSignal) => Promise.all([
    listBatchInferenceTasks({ projectId, limit: 100, signal }),
    listDirectInferenceRecords({ projectId, limit: 100, signal }),
    Promise.allSettled(SUPPORTED_INFERENCE_TASK_TYPES.map(async taskType => {
      const items = await listTaskInferenceTasks({ taskType, projectId, limit: 40, signal })
      return items.map(item => ({ ...item, task_type: taskType }))
    })),
  ])
  const apply = ([batches, direct, asyncGroups]: Awaited<ReturnType<typeof fetchLists>>) => {
    batchTasks.value = batches
    directRecords.value = direct
    asyncTasks.value = asyncGroups.flatMap(group => group.status === 'fulfilled' ? group.value : [])
    loaded.value = true
  }
  try {
    const data = await revalidateWorkbenchList(
      ['inference-tasks', projectId],
      fetchLists,
      cached => { if (!silent && !loaded.value) apply(cached) },
      isCurrent,
      ([, , groups]) => groups.every(group => group.status === 'fulfilled'),
      { share: true, signal: controller.signal },
    )
    if (isCurrent()) apply(data)
  } catch (err) {
    if (!silent && isCurrent()) errorMessage.value = getErrorMessage(err)
  } finally {
    if (!silent && isCurrent()) loading.value = false
    if (listController === controller) listController = undefined
  }
}

function selectTypeFilter(val: string | number | boolean | null): void {
  if (val === 'all' || val === 'batch' || val === 'async' || val === 'direct') {
    typeFilter.value = val
    offset.value = 0
  }
}

function selectStatusFilter(val: string | number | boolean | null): void {
  statusFilter.value = typeof val === 'string' ? val : ''
  offset.value = 0
}

function changePageSize(val: string | number | boolean | null): void {
  const num = Number(val)
  if (!Number.isFinite(num) || num <= 0) return
  pageSize.value = num
  offset.value = 0
}

function resetFilters(): void {
  searchQuery.value = ''
  typeFilter.value = 'all'
  statusFilter.value = ''
  offset.value = 0
}

function inspectRow(row: UnifiedTaskRow): void {
  if (row.kind === 'batch') {
    emit('open-batch', row.id)
  } else if (row.kind === 'direct') {
    emit('open-direct-record', row.id)
  } else if (row.rawAsync) {
    emit('open-async-task', { ...row.rawAsync, task_type: row.taskType })
  }
}

async function confirmCancelTask(): Promise<void> {
  if (!pendingCancelRow.value) return
  const revision = projectRevision
  const isCurrent = () => !disposed && revision === projectRevision
  actionBusy.value = true
  errorMessage.value = null
  try {
    await cancelBatchInferenceTask(pendingCancelRow.value.id)
    if (!isCurrent()) return
    pendingCancelRow.value = null
    await loadAll()
  } catch (err) {
    if (isCurrent()) errorMessage.value = getErrorMessage(err)
  } finally {
    if (isCurrent()) actionBusy.value = false
  }
}

async function confirmDeleteTask(): Promise<void> {
  if (!pendingDeleteRow.value) return
  const revision = projectRevision
  const isCurrent = () => !disposed && revision === projectRevision
  actionBusy.value = true
  errorMessage.value = null
  const target = pendingDeleteRow.value
  try {
    if (target.kind === 'batch') {
      await deleteBatchInferenceTask(target.id)
      if (!isCurrent()) return
      batchTasks.value = batchTasks.value.filter((item) => item.batch_task_id !== target.id)
    } else if (target.kind === 'direct') {
      await deleteDirectInferenceRecord(target.id)
      if (!isCurrent()) return
      directRecords.value = directRecords.value.filter((item) => item.record_id !== target.id)
    }
    pendingDeleteRow.value = null
  } catch (err) {
    if (isCurrent()) errorMessage.value = getErrorMessage(err)
  } finally {
    if (isCurrent()) actionBusy.value = false
  }
}

function formatStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    queued: '排队中',
    running: '执行中',
    succeeded: '已完成',
    partial_failed: '部分失败',
    failed: '失败',
    cancelled: '已取消',
  }
  return labels[status] || status
}

function statusTone(status: string): 'ok' | 'warn' | 'danger' | 'neutral' {
  if (status === 'succeeded' || status === 'running') return 'ok'
  if (status === 'partial_failed' || status === 'queued') return 'warn'
  if (status === 'failed') return 'danger'
  return 'neutral'
}

defineExpose({ loadAll })
</script>

<style scoped>
.inf-tasks-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.inf-tasks-table-wrap {
  width: 100%;
  border: 1px solid var(--am-border);
  border-radius: 8px;
  background: var(--am-surface-raised);
}

.inf-tasks-table {
  width: 100%;
  table-layout: fixed;
  border-collapse: collapse;
  background: var(--am-surface-raised);
}

.inf-tasks-table th {
  padding: 12px clamp(6px, 1vw, 14px);
  text-align: left;
  font-size: 14px;
  font-weight: 600;
  color: var(--am-text);
  background: var(--am-surface);
  border-bottom: 1px solid var(--am-border);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.inf-tasks-table td {
  padding: 12px clamp(6px, 1vw, 14px);
  font-size: 14px;
  color: var(--am-text);
  border-bottom: 1px solid var(--am-border);
  vertical-align: middle;
}

.inf-tasks-table tbody tr:last-child td {
  border-bottom: 0;
}

.inf-tasks-table tbody tr:hover {
  background: var(--am-row-hover);
}

.col-deploy span,
.col-time span,
.col-kind,
.inf-result-cell small,
.inf-dot-status > span:last-child,
.inf-progress-cell > span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.col-deploy span, .col-time span { display: block; }

.inf-progress-cell {
  display: grid;
  gap: 6px;
  min-width: 0;
  font-variant-numeric: tabular-nums;
}

.inf-progress-track {
  height: 6px;
  border-radius: 999px;
  background: var(--am-progress-track);
  overflow: hidden;
}

.inf-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--am-action-primary);
}

.inf-result-cell {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 2px;
}

.inf-result-cell small {
  font-size: 12px;
  color: var(--am-text-muted);
}

.inf-dot-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
  white-space: nowrap;
}

.inf-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
}

.inf-dot.is-ok {
  background: var(--am-action-primary);
}

.inf-dot.is-warn {
  background: #f59e0b;
}

.inf-dot.is-danger {
  background: #dc2626;
}

.inf-dot.is-neutral {
  background: #98a2b3;
}

.col-time {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  color: var(--am-text-muted);
}

.inf-actions-column {
  width: 124px;
}

.inf-row-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}

.inf-tasks-empty {
  min-height: 240px;
  display: grid;
  place-content: center;
  justify-items: center;
  gap: 10px;
  padding: 36px 20px;
  color: var(--am-text-muted);
  text-align: center;
}

.inf-tasks-empty__icon {
  opacity: 0.45;
}

.inf-tasks-empty p {
  margin: 0;
  font-size: 14px;
}





.inf-modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 95;
  background: var(--am-overlay);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}

.inf-confirm-modal {
  width: min(440px, 92vw);
  background: var(--am-surface);
  border: 1px solid var(--am-border);
  border-radius: var(--am-radius-md);
  box-shadow: var(--am-shadow-modal);
  overflow: hidden;
}

.inf-confirm-modal__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 20px 12px;
  border-bottom: 1px solid var(--am-border);
}

.inf-confirm-modal__title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.inf-confirm-modal__title h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--am-text-strong);
}

.inf-confirm-modal__title .is-warn {
  color: #f59e0b;
}

.inf-confirm-modal__title .is-danger {
  color: #dc2626;
}

.inf-modal-x {
  border: none;
  background: transparent;
  color: var(--am-text-muted);
  cursor: pointer;
  padding: 4px;
}

.inf-confirm-modal__body {
  padding: 16px 20px;
  display: grid;
  gap: 12px;
}

.inf-confirm-modal__target {
  margin: 0;
  font-size: 14px;
  color: var(--am-text-strong);
}

.inf-confirm-stats {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--am-border);
  border-radius: 8px;
  background: var(--am-surface-soft);
}

.inf-confirm-stats small {
  display: block;
  font-size: 12px;
  color: var(--am-text-muted);
}

.inf-confirm-stats strong {
  font-size: 16px;
  color: var(--am-text-strong);
}

.inf-confirm-modal__hint {
  margin: 0;
  font-size: 12px;
  color: var(--am-text-muted);
}

.inf-confirm-modal__foot {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 12px 20px;
  border-top: 1px solid var(--am-border);
}

.inf-btn-warn {
  background: #f59e0b !important;
  border-color: #f59e0b !important;
  color: #ffffff !important;
}
</style>
