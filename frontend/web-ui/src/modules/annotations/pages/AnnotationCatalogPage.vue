<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  ChevronDown,
  ChevronRight,
  Database,
  Pencil,
  Plus,
  RefreshCw,
  Save,
  Tags,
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
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import AnnotationHelp from '../components/AnnotationHelp.vue'
import {
  deleteJob,
  listJobs,
  listSamples,
  saveVersion,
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
const expanded = ref('')
const opening = ref('')
const selectedId = ref('')

// 编辑名称抽屉、保存版本弹窗与删除确认框状态
const editTarget = ref<AnnotationJob | null>(null)
const editName = ref('')
const editBusy = ref(false)
const editError = ref('')

const saveVersionTarget = ref<AnnotationJob | null>(null)
const versionDescription = ref('')
const versionBusy = ref(false)
const versionError = ref('')

const deleteTarget = ref<AnnotationJob | null>(null)
const deleteBusy = ref(false)
const deleteError = ref('')

const filtered = computed(() => !!(state.value || taskType.value || appliedQuery.value))
const canWrite = computed(() => session.hasScopes(['annotations:write']))
const canPublish = computed(() => session.hasScopes(['annotations:publish', 'datasets:write']))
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

let epoch = 0
let searchTimer: ReturnType<typeof setTimeout> | undefined

async function load() {
  const current = ++epoch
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
      rows.value = response.items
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

watch(
  [() => projects.selectedProjectId, state, taskType],
  () => {
    offset.value = 0
    expanded.value = ''
    void load()
  },
  { immediate: true },
)

watch(query, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    appliedQuery.value = query.value.trim()
    offset.value = 0
    void load()
  }, 260)
})

function searchNow() {
  clearTimeout(searchTimer)
  appliedQuery.value = query.value.trim()
  offset.value = 0
  void load()
}

function clearFilters() {
  clearTimeout(searchTimer)
  query.value = ''
  appliedQuery.value = ''
  state.value = ''
  taskType.value = ''
  offset.value = 0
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

async function resume(job: AnnotationJob) {
  if (opening.value) return
  opening.value = job.id
  const project = projects.selectedProjectId
  const user = session.currentUser?.principal_id
  try {
    const pendingStatus = ['returned', 'draft', 'unannotated'].find(s => job.counts[s])
    const sample =
      lastSample(user, project, job.id) || (await listSamples(job.id, pendingStatus)).items[0]?.id
    if (project !== projects.selectedProjectId || user !== session.currentUser?.principal_id) return
    await router.push('/annotations/' + job.id + (sample ? '/samples/' + encodeURIComponent(sample) : ''))
  } catch (cause) {
    if (project === projects.selectedProjectId) error.value = (cause as Error).message
  } finally {
    opening.value = ''
  }
}

function totalCount(job: AnnotationJob) {
  return Object.values(job.counts).reduce((a, b) => a + b, 0)
}

function pendingCount(job: AnnotationJob) {
  return ['unannotated', 'draft', 'returned'].reduce((n, key) => n + (job.counts[key] ?? 0), 0)
}

function approvedPercent(job: AnnotationJob) {
  const totalSamples = totalCount(job)
  if (!totalSamples) return 0
  return Math.round(((job.counts.approved ?? 0) / totalSamples) * 100)
}

function statusTone(jobState: string) {
  if (jobState === 'available') return 'is-ok'
  if (jobState === 'preparing') return 'is-info'
  if (jobState.startsWith('preparation_')) return 'is-bad'
  return 'is-neutral'
}

function sourceLabel(job: AnnotationJob) {
  if (job.source.kind === 'image_batch') return text('未标注图片 ZIP', 'Image ZIP')
  if (job.source.kind === 'instance_segmentation_conversion') return text('实例分割转换', 'Instance -> semantic')
  const name = job.source.dataset_id || text('数据集', 'Dataset')
  return job.source.version_number ? `${name} v${job.source.version_number}` : name
}

function menuItems(job: AnnotationJob) {
  return [
    ...(canWrite.value
      ? [{ id: 'edit', label: text('编辑名称', 'Rename job'), icon: Pencil }]
      : []),
    ...(canWrite.value
      ? [{
          id: 'version',
          label: text('保存标注版本', 'Save version'),
          icon: Save,
          disabled: job.state !== 'available',
        }]
      : []),
    ...(canPublish.value
      ? [{
          id: 'publish',
          label: text('生成数据集版本', 'Publish dataset'),
          icon: Database,
          disabled: job.state !== 'available' || !(job.counts.approved ?? 0),
        }]
      : []),
    ...(canManage.value
      ? [{
          id: 'delete',
          label: text('删除作业', 'Delete job'),
          icon: Trash2,
          danger: true,
        }]
      : []),
  ]
}

function handleRowAction(actionId: string, job: AnnotationJob) {
  if (actionId === 'edit') {
    editTarget.value = job
    editName.value = job.name
    editError.value = ''
    return
  }
  if (actionId === 'version') {
    saveVersionTarget.value = job
    versionDescription.value = ''
    versionError.value = ''
    return
  }
  if (actionId === 'publish') {
    void router.push(`/annotations/${encodeURIComponent(job.id)}/publish`)
    return
  }
  if (actionId === 'delete') {
    deleteTarget.value = job
    deleteError.value = ''
  }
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

async function submitSaveVersion() {
  const target = saveVersionTarget.value
  if (!target || versionBusy.value) return
  versionBusy.value = true
  versionError.value = ''
  try {
    const result = await saveVersion(target.id, target.revision, versionDescription.value.trim())
    saveVersionTarget.value = null
    feedback.success(text('已提交版本保存任务', 'Version snapshot queued'))
    await router.push({ path: `/annotations/${encodeURIComponent(target.id)}`, query: { tab: 'versions', task: result.task_id } })
  } catch (e) {
    versionError.value = String(e instanceof Error ? e.message : e)
  } finally {
    versionBusy.value = false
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

      <Button
        v-if="canWrite"
        variant="primary"
        :disabled="!projects.selectedProjectId"
        @click="router.push('/annotations/new')"
      >
        <Plus :size="15" />
        {{ text('新建标注作业', 'New annotation job') }}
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
      <div class="ann-table-wrap paginated-table">
        <table class="ann-table ann-catalog-table" :aria-label="text('标注作业', 'Annotation jobs')" :aria-busy="loading">
          <colgroup>
            <col class="col-expand" />
            <col class="col-name" />
            <col class="col-type" />
            <col class="col-source" />
            <col class="col-pending" />
            <col class="col-review" />
            <col class="col-approved" />
            <col class="col-progress" />
            <col class="col-date" />
            <col class="col-actions" />
          </colgroup>
          <thead>
            <tr>
              <th :aria-label="text('展开明细', 'Expand details')" />
              <th>{{ text('作业名称', 'Job') }}</th>
              <th>{{ text('类型', 'Type') }}</th>
              <th>{{ text('来源', 'Source') }}</th>
              <th class="ann-th-pending">
                <span class="ann-th-with-help">
                  <span>{{ text('待标注', 'Pending') }}</span>
                  <AnnotationHelp
                    :label="text('待标注统计说明', 'Pending breakdown info')"
                    :content="text('待标注包含：未标注、草稿与退回三类样本。点击行首箭头可展开明细。', 'Pending includes unannotated, draft, and returned samples. Expand row for details.')"
                  />
                </span>
              </th>
              <th>{{ text('待复核', 'Review') }}</th>
              <th>{{ text('已通过', 'Approved') }}</th>
              <th>{{ text('进度', 'Progress') }}</th>
              <th>{{ text('更新时间', 'Updated') }}</th>
              <th>{{ text('操作', 'Actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="job in rows" :key="job.id">
              <tr
                :class="{ 'is-selected': selectedId === job.id }"
                @click="selectedId = job.id"
              >
                <td>
                  <button
                    type="button"
                    class="ann-expand-btn"
                    :aria-expanded="expanded === job.id"
                    :aria-label="text('样本统计', 'Sample breakdown') + ' ' + job.name"
                    @click.stop="expanded = expanded === job.id ? '' : job.id"
                  >
                    <component :is="expanded === job.id ? ChevronDown : ChevronRight" :size="16" />
                  </button>
                </td>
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
                    <span>{{ totalCount(job) }} {{ text('张', 'images') }}</span>
                    <span class="ann-status-pill" :class="statusTone(job.state)">
                      <i class="ann-dot" aria-hidden="true" />
                      {{ status(job.state) }}
                    </span>
                  </div>
                </td>
                <td>
                  <span class="ann-type-pill">{{ typeName(job.task_type) }}</span>
                </td>
                <td :title="sourceLabel(job)">
                  <span class="ann-ellipsis">{{ sourceLabel(job) }}</span>
                </td>
                <td class="ann-num">{{ pendingCount(job) }}</td>
                <td class="ann-num">
                  <span>{{ job.counts.pending_review ?? 0 }}</span>
                </td>
                <td class="ann-num">{{ job.counts.approved ?? 0 }}</td>
                <td>
                  <div class="ann-progress-cell">
                    <div class="ann-progress-bar">
                      <div class="ann-progress-bar__fill" :style="{ width: `${approvedPercent(job)}%` }" />
                    </div>
                    <span class="annotation-muted">{{ approvedPercent(job) }}%</span>
                  </div>
                </td>
                <td class="ann-num" :title="formatSystemDateTime(job.updated_at, 'minutes')">
                  <span class="ann-ellipsis">{{ formatSystemDateTime(job.updated_at, 'minutes') }}</span>
                </td>
                <td class="ann-actions-cell" @click.stop>
                  <div class="ann-row-actions">
                    <Button
                      v-if="job.state === 'available' && canWrite"
                      size="sm"
                      variant="ghost"
                      class="ui-button--row-view"
                      :loading="opening === job.id"
                      @click="resume(job)"
                    >
                      {{ text('继续标注', 'Continue') }}
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      class="ui-button--row-view"
                      @click="router.push(`/annotations/${encodeURIComponent(job.id)}`)"
                    >
                      {{ text('查看', 'View') }}
                    </Button>
                    <Button
                      v-if="(job.counts.pending_review ?? 0) > 0 && session.hasScopes(['annotations:review'])"
                      size="sm"
                      variant="ghost"
                      class="ui-button--row-view"
                      @click="router.push(`/annotations/${encodeURIComponent(job.id)}/review`)"
                    >
                      {{ text('复核', 'Review') }}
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
              <tr v-if="expanded === job.id" class="ann-expand-row">
                <td colspan="10">
                  <div class="ann-expand-strip">
                    <span class="ann-expand-strip__item">
                      {{ text('待标注明细：未标注', 'Pending breakdown: Unannotated') }}
                      <strong>{{ job.counts.unannotated ?? 0 }}</strong>
                    </span>
                    <span class="ann-expand-strip__item">
                      {{ text('草稿', 'Draft') }} <strong>{{ job.counts.draft ?? 0 }}</strong>
                    </span>
                    <span class="ann-expand-strip__item">
                      {{ text('已退回', 'Returned') }} <strong>{{ job.counts.returned ?? 0 }}</strong>
                    </span>
                    <span class="ann-expand-strip__item">
                      {{ text('已跳过', 'Skipped') }} <strong>{{ job.counts.skipped ?? 0 }}</strong>
                    </span>
                    <span class="ann-expand-strip__item">
                      {{ text('作业总数', 'Total samples') }} <strong>{{ totalCount(job) }}</strong>
                    </span>
                    <span class="ann-expand-strip__item">
                      {{ text('已通过中无目标', 'Approved negatives') }}
                      <strong>{{ job.approved_negative_count ?? 0 }}</strong>
                    </span>
                  </div>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>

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

    <div v-else class="annotation-panel annotation-empty" role="status">
      <Tags :size="40" aria-hidden="true" />
      <strong style="font-size: 15px; color: var(--am-text-strong)">
        {{ filtered ? text('未找到匹配的标注作业', 'No matching jobs') : text('暂无标注作业', 'No annotation jobs') }}
      </strong>
      <span v-if="filtered">
        {{ text('请尝试调整搜索词或状态筛选条件。', 'Try clearing or adjusting your filters.') }}
      </span>
      <span v-else>
        {{ text('可以从已有数据集版本或未标注图片包创建新的标注作业。', 'Start from a dataset version or an unannotated image ZIP.') }}
      </span>
      <div class="annotation-toolbar">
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
        <Button
          v-if="!filtered && session.hasScopes(['datasets:read'])"
          variant="ghost"
          @click="router.push('/datasets')"
        >
          {{ text('查看数据集 >', 'View datasets >') }}
        </Button>
      </div>
    </div>

    <SideDrawer
      :open="!!editTarget"
      :title="text('编辑作业信息', 'Edit job info')"
      :close-label="text('关闭', 'Close')"
      size="compact"
      plain
      :busy="editBusy"
      @close="editTarget = null"
    >
      <div v-if="editTarget" class="ann-drawer-form">
        <InlineError v-if="editError" :message="editError" />
        <label class="ann-drawer-field">
          <span class="ann-drawer-field__label">{{ text('作业名称', 'Job name') }}</span>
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
      v-if="saveVersionTarget"
      :title="text('保存标注版本', 'Save annotation version')"
      :confirm-label="text('保存版本', 'Save version')"
      :cancel-label="text('取消', 'Cancel')"
      confirm-variant="primary"
      :busy="versionBusy"
      @cancel="saveVersionTarget = null"
      @confirm="submitSaveVersion"
    >
      <InlineError v-if="versionError" :message="versionError" />
      <label class="ann-drawer-field">
        <span class="ann-drawer-field__label">{{ text('版本说明', 'Version description') }}</span>
        <textarea
          v-model="versionDescription"
          maxlength="2000"
          :placeholder="text('可选，记录本轮标注范围或复核情况', 'Optional notes for this version')"
        />
      </label>
    </ConfirmDialog>

    <ConfirmDialog
      v-if="deleteTarget"
      :title="text('确认删除作业', 'Delete annotation job')"
      :message="text(`确认删除标注作业「${deleteTarget.name}」吗？该作业未发布的草稿和历史版本快照将被移除，已发布到数据集的版本不受影响。`, `Delete job '${deleteTarget.name}'? Unpublished drafts and versions inside this job will be removed. Published dataset versions remain intact.`)"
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
.ann-catalog-table .col-expand { width: 32px; }
.ann-catalog-table .col-name { width: auto; }
.ann-catalog-table .col-type { width: 92px; }
.ann-catalog-table .col-source { width: 14%; }
.ann-catalog-table .col-pending { width: 90px; }
.ann-catalog-table .col-review { width: 68px; }
.ann-catalog-table .col-approved { width: 68px; }
.ann-catalog-table .col-progress { width: 100px; }
.ann-catalog-table .col-date { width: 138px; }
.ann-catalog-table .col-actions { width: 176px; }

.ann-catalog-table .ann-row-actions :deep(.ui-button) {
  padding-inline: 6px;
}

.ann-job-sub {
  display: flex;
  align-items: center;
  gap: 8px;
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

.ann-th-pending {
  overflow: visible !important;
  text-overflow: clip !important;
}
.ann-th-with-help {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  white-space: nowrap;
}

@media (max-width: 1200px) {
  .ann-catalog-table .col-expand { width: 26px; }
  .ann-catalog-table .col-name { width: auto; }
  .ann-catalog-table .col-type { width: 84px; }
  .ann-catalog-table .col-source { width: 64px; }
  .ann-catalog-table .col-pending { width: 84px; }
  .ann-catalog-table .col-review { width: 52px; }
  .ann-catalog-table .col-approved { width: 52px; }
  .ann-catalog-table .col-progress { width: 42px; }
  .ann-catalog-table .col-date { width: 96px; }
  .ann-catalog-table .col-actions { width: 148px; }

  .ann-catalog-table .ann-row-actions :deep(.ui-button) {
    padding-inline: 5px;
  }
}
</style>
