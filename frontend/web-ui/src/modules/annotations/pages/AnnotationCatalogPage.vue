<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  FolderOpen,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
} from '@lucide/vue'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import Button from '@/shared/ui/components/Button.vue'
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import ListToolbar from '@/shared/ui/components/ListToolbar.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import Select from '@/shared/ui/components/Select.vue'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import ResourceTable from '@/shared/ui/data-display/ResourceTable.vue'
import StatusBadge, { type StatusBadgeTone } from '@/shared/ui/data-display/StatusBadge.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import {
  deleteJob,
  retryPreparation,
  listJobs,
  listSamples,
  updateJob,
  type AnnotationJob,
} from '../services/annotation.service'
import { lastSample } from '../services/last-sample'
import { useAnnotationText } from '../composables/useAnnotationText'
import '../annotations.css'

const projects = useProjectStore()
const session = useSessionStore()
const feedback = useFeedbackStore()
const router = useRouter()
const { text, status, typeName } = useAnnotationText()

const rows = ref<AnnotationJob[]>([])
const query = ref('')
const appliedQuery = ref('')
const error = ref('')
const loading = ref(false)
const hasLoaded = ref(false)
const offset = ref(0)
const limit = ref(20)
const total = ref(0)
const state = ref('')
const taskType = ref('')
const retrying = ref('')
const opening = ref('')
const selectedId = ref('')

// 重命名抽屉与删除确认框状态
const editTarget = ref<AnnotationJob | null>(null)
const editName = ref('')
const editBusy = ref(false)
const editError = ref('')

const deleteTarget = ref<AnnotationJob | null>(null)
const deleteBusy = ref(false)
const deleteError = ref('')

const filtered = computed(() => !!(state.value || taskType.value || appliedQuery.value))
const canWrite = computed(() => session.hasScopes(['annotations:write']))
const canManage = computed(() => session.hasScopes(['annotations:manage']))

const states = ['available', 'preparing', 'preparation_failed', 'preparation_cancelled', 'preparation_timed_out']
const types = ['detection', 'classification', 'segmentation', 'semantic-segmentation', 'obb', 'pose', 'anomaly']

const stateOptions = computed(() => [
  { value: '', label: text('全部状态', 'All statuses') },
  ...states.map(value => ({ value, label: status(value) })),
])

const typeOptions = computed(() => [
  { value: '', label: text('全部类型', 'All types') },
  ...types.map(value => ({ value, label: typeName(value) })),
])

const savedFilters = () => 'annotations.catalog.' + JSON.stringify([session.currentUser?.principal_id, projects.selectedProjectId])
let epoch = 0
let searchTimer: ReturnType<typeof setTimeout> | undefined

let pollTimer: ReturnType<typeof setTimeout> | undefined
async function load() {
  clearTimeout(pollTimer)
  const current = ++epoch
  if (projects.selectedProjectId) {
    try {
      sessionStorage.setItem(savedFilters(), JSON.stringify({ query: appliedQuery.value, state: state.value, type: taskType.value, offset: offset.value, limit: limit.value }))
    } catch { /* Storage is optional. */ }
  }
  error.value = ''
  loading.value = true
  try {
    if (!projects.selectedProjectId) {
      rows.value = []
      total.value = 0
      hasLoaded.value = true
      return
    }
    const response = await listJobs(
      projects.selectedProjectId,
      appliedQuery.value,
      offset.value,
      state.value || undefined,
      taskType.value || undefined,
      limit.value,
    )
    if (current === epoch) {
      if (!response.items.length && offset.value > 0 && offset.value >= response.total) {
        offset.value = Math.max(0, Math.ceil(response.total / limit.value) - 1) * limit.value
        await load()
        return
      }
      rows.value = response.items
      if (response.items.some(row => row.state === 'preparing')) pollTimer = setTimeout(load, 2000)
      total.value = response.total
      hasLoaded.value = true
    }
  } catch (e) {
    if (current === epoch) {
      error.value = String(e instanceof Error ? e.message : e)
      hasLoaded.value = true
    }
  } finally {
    if (current === epoch) loading.value = false
  }
}

let restoring = false
watch([() => projects.selectedProjectId, () => session.currentUser?.principal_id], () => {
  clearTimeout(searchTimer)
  restoring = true
  let saved: Record<string, unknown> = {}
  try { saved = JSON.parse(sessionStorage.getItem(savedFilters()) || '{}') || {} } catch { /* Start on page one. */ }
  query.value = appliedQuery.value = typeof saved.query === 'string' ? saved.query : ''
  state.value = states.includes(String(saved.state)) ? String(saved.state) : ''
  taskType.value = types.includes(String(saved.type)) ? String(saved.type) : ''
  offset.value = Number.isSafeInteger(saved.offset) ? Math.max(0, Number(saved.offset)) : 0
  limit.value = [20, 50, 100].includes(Number(saved.limit)) ? Number(saved.limit) : 20
  restoring = false
  void load()
}, { immediate: true })
watch([state, taskType], () => {
  if (restoring) return
  offset.value = 0
  void load()
}, { flush: 'sync' })
onBeforeUnmount(() => { ++epoch; clearTimeout(pollTimer); clearTimeout(searchTimer) })

watch(query, () => {
  if (restoring) return
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    appliedQuery.value = query.value.trim()
    offset.value = 0
    void load()
  }, 260)
}, { flush: 'sync' })

function searchNow() {
  clearTimeout(searchTimer)
  appliedQuery.value = query.value.trim()
  offset.value = 0
  void load()
}

function clearFilters() {
  clearTimeout(searchTimer)
  restoring = true
  query.value = ''
  appliedQuery.value = ''
  state.value = ''
  taskType.value = ''
  offset.value = 0
  restoring = false
  void load()
}

function changeLimit(nextLimit: number) {
  limit.value = nextLimit
  offset.value = 0
  void load()
}

function goOffset(nextOffset: number) {
  offset.value = nextOffset
  void load()
}

async function startAnnotating(job: AnnotationJob) {
  if (opening.value) return
  opening.value = job.id
  const project = projects.selectedProjectId
  const user = session.currentUser?.principal_id
  try {
    const remembered = lastSample(user, project, job.id)
    const targetStatus = (job.counts.unannotated ?? 0) > 0 ? 'unannotated' : ''
    const sample = remembered || (await listSamples(job.id, targetStatus, 0, { limit: 1 })).items[0]?.id
    if (project !== projects.selectedProjectId || user !== session.currentUser?.principal_id) return
    await router.push('/annotations/' + encodeURIComponent(job.id) + '/editor' + (sample ? '/' + encodeURIComponent(sample) : ''))
  } catch (cause) {
    if (project === projects.selectedProjectId) error.value = (cause as Error).message
  } finally {
    opening.value = ''
  }
}

function totalCount(job: AnnotationJob) {
  return (job.counts.unannotated ?? 0) + (job.counts.annotated ?? 0) + (job.counts.skipped ?? 0)
}

function annotatedCount(job: AnnotationJob) {
  return job.counts.annotated ?? 0
}

function annotatedPercent(job: AnnotationJob) {
  const totalSamples = totalCount(job)
  if (!totalSamples) return 0
  return Math.round((annotatedCount(job) / totalSamples) * 100)
}

function statusTone(jobState: string): StatusBadgeTone {
  if (jobState === 'available') return 'success'
  if (jobState === 'preparing') return 'info'
  if (jobState.startsWith('preparation_')) return 'danger'
  return 'neutral'
}

function sourceLabel(job: AnnotationJob) {
  if (job.source.kind === 'image_batch') return text('图片 / 视频抽帧', 'Images / Video frames')
  if (job.source.kind === 'instance_segmentation_conversion') return text('实例分割转换', 'Instance -> semantic')
  const name = job.source.dataset_id || text('数据集', 'Dataset')
  return job.source.version_number ? `${name} v${job.source.version_number}` : name
}

function menuItems(_job: AnnotationJob) {
  return [
    { id: 'detail', label: text('作业工作台', 'Open workspace'), icon: FolderOpen },
    ...(canWrite.value
      ? [{ id: 'edit', label: text('重命名', 'Rename job'), icon: Pencil }]
      : []),
    ...(canManage.value
      ? [{ id: 'delete', label: text('删除作业', 'Delete job'), icon: Trash2, danger: true }]
      : []),
  ]
}

function handleRowAction(actionId: string, job: AnnotationJob) {
  if (actionId === 'detail') {
    void router.push(`/annotations/${encodeURIComponent(job.id)}`)
    return
  }
  if (actionId === 'edit') {
    editTarget.value = job
    editName.value = job.name
    editError.value = ''
    return
  }
  if (actionId === 'delete') {
    deleteTarget.value = job
    deleteError.value = ''
  }
}

async function retry(job: AnnotationJob) {
  if (retrying.value) return
  retrying.value = job.id
  try { await retryPreparation(job.id, job.revision); await load() }
  catch (cause) { error.value = (cause as Error).message }
  finally { retrying.value = '' }
}

async function submitEditName() {
  const target = editTarget.value
  const trimmed = editName.value.trim()
  if (!target || !trimmed || editBusy.value) return
  editBusy.value = true
  editError.value = ''
  try {
    await updateJob(target.id, target.revision, trimmed)
    editTarget.value = null
    feedback.success(text('作业名称已更新', 'Job renamed'))
    await load()
  } catch (e) {
    editError.value = String(e instanceof Error ? e.message : e)
  } finally {
    editBusy.value = false
  }
}

async function confirmDelete() {
  const target = deleteTarget.value
  if (!target || deleteBusy.value) return
  deleteBusy.value = true
  deleteError.value = ''
  try {
    await deleteJob(target.id)
    deleteTarget.value = null
    feedback.success(text('标注作业已删除', 'Annotation job deleted'))
    await load()
  } catch (e) {
    deleteError.value = String(e instanceof Error ? e.message : e)
  } finally {
    deleteBusy.value = false
  }
}
</script>

<template>
  <section class="annotation-page paged-workbench">
    <header class="ann-page-header">
      <div class="ann-page-header__left">
        <h1 class="ann-page-header__title">{{ text('标注作业', 'Annotation jobs') }}</h1>
      </div>
      <div v-if="projects.selectedProjectId" class="ann-page-header__actions">

        <Button
          v-if="canWrite"
          variant="primary"
          :disabled="!projects.selectedProjectId"
          @click="router.push('/annotations/new')"
        >
          <Plus :size="15" />
          {{ text('新建标注作业', 'New annotation job') }}
        </Button>
      </div>
    </header>
    <ListToolbar v-if="projects.selectedProjectId">
      <template #search>
        <SearchField
          v-model="query"
          :placeholder="text('搜索作业名称', 'Search annotation jobs')"
          :aria-label="text('搜索作业名称', 'Search annotation jobs')"
          :clear-label="text('清除搜索', 'Clear search')"
          @keydown.enter="searchNow"
        />
      </template>

      <div class="ann-filter-group">
        <span class="ann-filter-label">{{ text('类型', 'Type') }}</span>
        <Select
          v-model="taskType"
          fit-options
          floating
          :aria-label="text('标注类型', 'Annotation type')"
          :options="typeOptions"
        />
      </div>

      <div class="ann-filter-group">
        <span class="ann-filter-label">{{ text('状态', 'Status') }}</span>
        <Select
          v-model="state"
          fit-options
          floating
          :aria-label="text('作业状态', 'Job status')"
          :options="stateOptions"
        />
      </div>

        <Button variant="secondary" :disabled="loading" :loading="loading" @click="load">
          <RefreshCw v-if="!loading" :size="15" />
          {{ text('刷新', 'Refresh') }}
        </Button>
    </ListToolbar>

    <InlineError v-if="error" :message="error" />

    <PageLoading v-if="loading && !hasLoaded" />

    <EmptyState
      v-else-if="!projects.selectedProjectId"
      :title="text('请先选择项目', 'Select a project first')"
      :description="text('标注作业按项目隔离管理。', 'Annotation jobs are organized per project.')"
    >
      <Button variant="secondary" @click="router.push('/projects')">
        {{ text('选择项目', 'Choose project') }}
      </Button>
    </EmptyState>

    <div v-else-if="rows.length" class="paged-list">
      <ResourceTable
        class="ann-table-wrap ann-table ann-catalog-table paginated-table"
        :label="text('标注作业', 'Annotation jobs')"
        :aria-busy="loading"
      >
        <colgroup>
          <col class="col-name" />
          <col class="col-type" />
          <col class="col-source" />
          <col class="col-progress" />
          <col class="col-status" />
          <col class="col-date" />
          <col class="col-actions" />
        </colgroup>
        <thead>
          <tr>
            <th>{{ text('作业名称', 'Job name') }}</th>
            <th>{{ text('标注类型', 'Task type') }}</th>
            <th>{{ text('数据来源', 'Data source') }}</th>
            <th>{{ text('标注进度', 'Progress') }}</th>
            <th>{{ text('状态', 'Status') }}</th>
            <th>{{ text('更新时间', 'Updated') }}</th>
            <th>{{ text('操作', 'Actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="job in rows" :key="job.id">
            <tr
              class="is-clickable"
              :class="{ 'is-selected': selectedId === job.id }"
              @click="selectedId = job.id"
            >
              <td :title="job.name">
                <button
                  type="button"
                  class="resource-table__row-action"
                  :title="job.name"
                  @click.stop="router.push(`/annotations/${encodeURIComponent(job.id)}`)"
                >
                  <strong>{{ job.name }}</strong>
                </button>
                <div class="ann-job-sub">
                  <span>{{ totalCount(job) }} {{ text('张图片', 'images') }}</span>
                  <span>· {{ text(`未标 ${job.counts.unannotated ?? 0}`, `${job.counts.unannotated ?? 0} remaining`) }}</span>
                </div>
              </td>
              <td>
                <span class="ann-type-pill">{{ typeName(job.task_type) }}</span>
              </td>
              <td :title="sourceLabel(job)">
                <span class="ann-ellipsis">{{ sourceLabel(job) }}</span>
              </td>
              <td>
                <div class="ann-progress-stack">
                  <div class="ann-progress-cell">
                    <div class="ann-progress-bar">
                      <div class="ann-progress-bar__fill" :style="{ width: `${annotatedPercent(job)}%` }" />
                    </div>
                    <span class="ann-num">{{ annotatedCount(job) }} / {{ totalCount(job) }}</span>
                  </div>
                  <span v-if="(job.counts.skipped ?? 0) > 0" class="ann-skip-chip">
                    {{ text(`跳过 ${job.counts.skipped}`, `Skipped ${job.counts.skipped}`) }}
                  </span>
                </div>
              </td>
              <td>
                <StatusBadge class="ann-badge-clean" with-dot :tone="statusTone(job.state)" :label="status(job.state)" />
                <small v-if="job.state === 'preparing' && job.preparation?.progress?.percent != null">{{ job.preparation.progress.percent }}%</small>
                <small v-if="job.state.startsWith('preparation_') && job.preparation?.error">{{ job.preparation.error }}</small>
                <Button v-if="canWrite && job.state.startsWith('preparation_')" size="sm" variant="ghost" :disabled="!!retrying" :loading="retrying === job.id" @click.stop="retry(job)">{{ text('重试', 'Retry') }}</Button>
              </td>
              <td class="ann-num" :title="formatSystemDateTime(job.updated_at, 'minutes')">
                <span class="ann-ellipsis">{{ formatSystemDateTime(job.updated_at, 'minutes') }}</span>
              </td>
              <td class="ann-actions-cell" @click.stop>
                <div class="ann-row-actions">
                  <Button
                    v-if="job.state === 'available'"
                    size="sm"
                    variant="primary"
                    :loading="opening === job.id"
                    @click="startAnnotating(job)"
                  >
                    {{ text('开始标注', 'Annotate') }}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    class="ui-button--row-view"
                    @click="router.push(`/annotations/${encodeURIComponent(job.id)}`)"
                  >
                    {{ text('工作台', 'Open') }}
                  </Button>
                  <ResourceMenu
                    v-if="menuItems(job).length"
                    :label="text('更多操作', 'More actions') + ' ' + job.name"
                    :items="menuItems(job)"
                    @action="handleRowAction($event, job)"
                  />
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </ResourceTable>

      <PaginationControls
        :offset="offset"
        :limit="limit"
        :item-count="rows.length"
        :total-count="total"
        :page-sizes="[20, 50, 100]"
        :disabled="loading"
        @previous="goOffset(Math.max(0, offset - limit))"
        @next="goOffset(offset + limit)"
        @go="goOffset"
        @update:limit="changeLimit"
      />
    </div>

    <EmptyState
      v-else
      :title="filtered ? text('未找到匹配的标注作业', 'No matching jobs') : text('暂无标注作业', 'No annotation jobs')"
      :description="filtered ? text('请尝试调整搜索词或状态筛选条件。', 'Try clearing or adjusting your filters.') : text('可从图片压缩包、视频抽帧或已有数据集创建标注作业。', 'Start from an image ZIP, video frame extraction, or dataset version.')"
    >
      <Button v-if="filtered" variant="secondary" @click="clearFilters">
        {{ text('清空筛选', 'Clear filters') }}
      </Button>
      <Button
        v-if="!filtered && canWrite"
        variant="primary"
        :disabled="!projects.selectedProjectId"
        @click="router.push('/annotations/new')"
      >
        <Plus :size="15" />
        {{ text('新建标注作业', 'New annotation job') }}
      </Button>
    </EmptyState>

    <SideDrawer
      :open="!!editTarget"
      :title="text('重命名作业', 'Rename job')"
      :close-label="text('关闭', 'Close')"
      size="compact"
      plain
      :busy="editBusy"
      @close="editTarget = null"
    >
      <div v-if="editTarget" class="ann-drawer-form">
        <InlineError v-if="editError" :message="editError" />
        <label class="field">
          <span>{{ text('作业名称', 'Job name') }}</span>
          <input v-model="editName" maxlength="255" :disabled="editBusy" />
        </label>
        <div class="ann-meta-bar">
          <div class="ann-meta-item">
            <small>{{ text('任务类型', 'Task type') }}</small>
            <strong>{{ typeName(editTarget.task_type) }}</strong>
          </div>
          <div class="ann-meta-item">
            <small>{{ text('数据来源', 'Source') }}</small>
            <strong>{{ sourceLabel(editTarget) }}</strong>
          </div>
        </div>
      </div>
      <template #footer>
        <Button variant="secondary" :disabled="editBusy" @click="editTarget = null">
          {{ text('取消', 'Cancel') }}
        </Button>
        <Button
          variant="primary"
          :loading="editBusy"
          :disabled="!editName.trim()"
          @click="submitEditName"
        >
          {{ text('保存', 'Save') }}
        </Button>
      </template>
    </SideDrawer>

    <ConfirmDialog
      v-if="deleteTarget"
      :title="text('确认删除作业', 'Delete annotation job')"
      :message="text(`确认删除标注作业「${deleteTarget.name}」吗？该作业内未发布的草稿和历史快照将被清理，已发布数据集版本不受影响。`, `Delete job '${deleteTarget.name}'? Unpublished drafts and versions inside this job will be removed. Published dataset versions remain intact.`)"
      :confirm-label="text('确认删除', 'Delete')"
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="danger"
      :busy="deleteBusy"
      @cancel="deleteTarget = null"
      @confirm="confirmDelete"
    >
      <InlineError v-if="deleteError" :message="deleteError" />
    </ConfirmDialog>
  </section>
</template>

<style scoped>
.paged-list { gap: 10px; }
.ann-expand-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  background: transparent;
  color: var(--am-text-muted);
  padding: 4px;
  border-radius: 4px;
  cursor: pointer;
}
.ann-expand-btn:hover {
  background: var(--am-hover-surface);
  color: var(--am-text-strong);
}
.ann-catalog-table :deep(table) {
  min-width: 960px;
}
.ann-catalog-table .col-expand { width: 32px; }
.ann-catalog-table .col-name { width: 220px; min-width: 190px; }
.ann-catalog-table .col-type { width: 100px; }
.ann-catalog-table .col-source { width: 136px; }
.ann-catalog-table .col-progress { width: 164px; }
.ann-catalog-table .col-status { width: 92px; }
.ann-catalog-table .col-date { width: 136px; }
.ann-catalog-table .col-actions { width: 184px; }

.ann-job-sub {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 3px;
  font-size: 12px;
  color: var(--am-text-muted);
  white-space: nowrap;
  overflow: hidden;
}
.ann-num {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.ann-progress-stack {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.ann-skip-chip {
  display: inline-flex;
  align-self: flex-start;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--am-surface-subtle);
  color: var(--am-text-muted);
}

@media (max-width: 1200px) {
  .ann-catalog-table .col-expand { width: 28px; }
  .ann-catalog-table .col-type { width: 88px; }
  .ann-catalog-table .col-source { width: 118px; }
  .ann-catalog-table .col-progress { width: 142px; }
  .ann-catalog-table .col-date { width: 128px; }
  .ann-catalog-table .col-actions { width: 170px; }
}
</style>
