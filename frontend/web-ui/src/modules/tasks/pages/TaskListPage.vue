<template>
  <section class="page-stack paged-workbench task-list">
    <PageHeader :title="t('tasks.title')">
      <template #actions>
        <Button variant="secondary" :disabled="taskStore.loading" :loading="taskStore.loading" @click="refreshTasks">
          <RefreshCw :size="16" />
          {{ t('common.refresh') }}
        </Button>
      </template>
    </PageHeader>

    <InlineError :message="taskStore.error" />
    <ResourceCleanupPanel :project-id="projectStore.selectedProjectId" @settled="refreshTasks" />

    <PageLoading v-if="taskStore.loading && !taskStore.listLoaded" />
    <EmptyState
      v-else-if="taskStore.tasks.length === 0"
      :title="t('tasks.emptyTitle')"
      :description="t('tasks.emptyDescription')"
    />

    <div v-else class="paged-list">
      <div class="resource-table paginated-table">
        <table>
          <thead>
            <tr>
              <th>{{ t('tasks.columns.task') }}</th>
              <th>{{ t('tasks.columns.type') }}</th>
              <th>{{ t('tasks.columns.state') }}</th>
              <th>{{ t('tasks.columns.progress') }}</th>
              <th class="task-list__updated">{{ t('tasks.columns.updatedAt') }}</th>
              <th class="task-list__actions">{{ t('datasetOps.columns.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="task in taskStore.tasks" :key="task.task_id">
              <td>
                <RouterLink class="resource-table__row-action" :title="task.task_id" :to="taskDetailPath(task)">{{ task.task_id }}</RouterLink>
              </td>
              <td :title="task.task_kind || task.kind || undefined">{{ formatTaskKind(task.task_kind || task.kind, t) }}</td>
              <td><TaskStatusBadge :task="task" /></td>
              <td>
                <TaskProgress
                  compact
                  :percent="getTaskProgressPercent(task)"
                  :failed="isFailedTaskState(task.state || task.status)"
                  :aria-label="t('tasks.columns.progress')"
                />
              </td>
              <td><span class="task-list__line" :title="formatSystemDateTime(task.updated_at || task.created_at)">{{ formatSystemDateTime(task.updated_at || task.created_at) }}</span></td>
              <td class="task-list__actions"><ResourceDeleteButton kind="task" :resource-id="task.task_id" :project-id="task.project_id || projectStore.selectedProjectId" :disabled="!['succeeded', 'completed', 'failed', 'cancelled', 'canceled', 'timed_out', 'paused'].includes(task.state || '')" @accepted="refreshTasks" /></td>
            </tr>
          </tbody>
        </table>
      </div>

      <PaginationControls
        class="task-list__pagination"
        :offset="taskStore.pagination.offset"
        :limit="taskStore.pagination.limit"
        :item-count="taskStore.tasks.length"
        :total-count="taskStore.pagination.totalCount"
        :has-more="taskStore.pagination.hasMore"
        :disabled="taskStore.loading"
        @previous="loadPreviousPage"
        @next="loadNextPage"
        @go="updatePageQuery($event / pageSize + 1)"
        @update:limit="updatePageQuery(1, $event)"
      />
    </div>
  </section>
</template>

<script setup lang='ts'>
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { computed, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useRoute, useRouter } from 'vue-router'
import { RefreshCw } from '@lucide/vue'
import { useI18n } from 'vue-i18n'

import TaskStatusBadge from '../components/TaskStatusBadge.vue'
import TaskProgress from '../components/TaskProgress.vue'
import { DEFAULT_TASK_PAGE_SIZE, getTaskProgressPercent, useTaskStore } from '../stores/task.store'
import type { TaskRecord } from '@/shared/contracts'
import { useProjectStore } from '@/app/stores/project.store'
import ResourceCleanupPanel from '@/shared/ui/components/ResourceCleanupPanel.vue'
import ResourceDeleteButton from '@/shared/ui/components/ResourceDeleteButton.vue'
import Button from '@/shared/ui/components/Button.vue'
import PaginationControls from '@/shared/ui/components/PaginationControls.vue'
import EmptyState from '@/shared/ui/feedback/EmptyState.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import PageHeader from '@/shared/ui/layout/PageHeader.vue'
import { formatSystemDateTime } from '@/shared/formatters/date-time'
import { formatTaskKind } from '../task-kind'
import { isFailedTaskState } from '../task-state'

const taskStore = useTaskStore()
const projectStore = useProjectStore()
const route = useRoute()
const router = useRouter()
const { t } = useI18n()

const currentPage = computed(() => parsePositiveInteger(route.query.page, 1))
const pageSize = computed(() => {
  const size = Number(route.query.limit)
  return [10, 20, 50].includes(size) ? size : DEFAULT_TASK_PAGE_SIZE
})

watch(
  () => [projectStore.selectedProjectId, currentPage.value, pageSize.value] as const,
  (currentValue, previousValue) => {
    const [projectId, page, limit] = currentValue
    const previousProjectId = previousValue?.[0]
    if (projectId !== previousProjectId && page !== 1) {
      void updatePageQuery(1)
      return
    }
    void taskStore.loadTasks(projectId, {
      offset: Math.max(0, (page - 1) * limit),
      limit,
      reset: projectId !== previousProjectId,
      replaceVisible: previousValue === undefined,
    })
  },
  { immediate: true },
)

function refreshTasks(): void {
  void taskStore.loadTasks(projectStore.selectedProjectId, {
    offset: Math.max(0, (currentPage.value - 1) * pageSize.value),
    limit: pageSize.value,
  })
}

function loadPreviousPage(): void {
  void updatePageQuery(Math.max(1, currentPage.value - 1))
}

function loadNextPage(): void {
  void updatePageQuery(currentPage.value + 1)
}

function parsePositiveInteger(value: unknown, fallback: number): number {
  const normalizedValue = Array.isArray(value) ? value[0] : value
  const parsedValue = Number(normalizedValue)
  return Number.isInteger(parsedValue) && parsedValue > 0 ? parsedValue : fallback
}

function taskDetailPath(task: TaskRecord): string {
  const detailTargetPath = normalizeTaskTargetPath(task.detail_target?.path)
  if (detailTargetPath) {
    return detailTargetPath
  }

  const datasetImportId = readStringField(task, ['dataset_import_id', 'source_import_id'])
  if (datasetImportId) {
    return `/datasets/imports/${encodeURIComponent(datasetImportId)}`
  }

  const datasetExportId = readStringField(task, ['dataset_export_id', 'source_export_id'])
  if (datasetExportId) {
    return `/datasets/exports/${encodeURIComponent(datasetExportId)}`
  }

  const taskKind = String(task.task_kind || task.kind || '').toLowerCase()
  if (taskKind === 'annotation-workspace') {
    const jobId = readStringField(task, ['job_id'])
    const operation = readStringField(task, ['operation'])
    const runId = readStringField(task, ['run_id'])
    if ((operation === 'auto' || operation === 'auto_label') && jobId && runId) {
      return `/annotations/${encodeURIComponent(jobId)}?tab=auto&run=${encodeURIComponent(runId)}`
    }
    if (jobId) {
      return `/annotations/${encodeURIComponent(jobId)}`
    }
  }
  if (taskKind.includes('training')) {
    return `/models/${inferModelTaskType(task)}/training-tasks/${task.task_id}`
  }
  if (taskKind.includes('conversion')) {
    return `/models/${inferModelTaskType(task)}/conversion-tasks/${task.task_id}`
  }
  return `/tasks/${task.task_id}`
}

function normalizeTaskTargetPath(path: unknown): string | null {
  if (typeof path !== 'string') return null
  const normalizedPath = path.trim()
  return normalizedPath.startsWith('/') ? normalizedPath : null
}

function readStringField(task: TaskRecord, keys: string[]): string | null {
  const sources = [task.task_spec, task.metadata, task.result]
  for (const key of keys) {
    for (const source of sources) {
      const value = source?.[key]
      if (typeof value === 'string' && value.trim()) {
        return value.trim()
      }
    }
  }
  return null
}

function inferModelTaskType(task: TaskRecord): string {
  const candidates = [
    task.task_spec?.task_type,
    task.task_spec?.model_task_type,
    task.task_spec?.source_task_type,
    task.metadata?.task_type,
    task.metadata?.model_task_type,
    task.metadata?.source_task_type,
    task.result?.task_type,
    task.task_kind,
    task.kind,
  ]
    .map((value) => String(value ?? '').toLowerCase())
    .filter(Boolean)

  if (candidates.some((value) => value.includes('classification'))) return 'classification'
  if (candidates.some((value) => value.includes('segmentation') || value.includes('segment'))) return 'segmentation'
  if (candidates.some((value) => value.includes('pose'))) return 'pose'
  if (candidates.some((value) => value.includes('obb'))) return 'obb'
  if (candidates.some((value) => value.includes('anomaly'))) return 'anomaly'
  return 'detection'
}

async function updatePageQuery(page: number, limit = pageSize.value): Promise<void> {
  await router.replace({
    query: {
      ...route.query,
      page: page > 1 ? String(page) : undefined,
      limit: limit === DEFAULT_TASK_PAGE_SIZE ? undefined : String(limit),
    },
  })
}
</script>

<style scoped>
.task-list table { table-layout: fixed; }
.task-list__line {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.task-list__updated { width: 168px; }
.task-list__actions { width: 98px; white-space: nowrap; }
.task-list__actions :deep(.ui-button) { white-space: nowrap; }
.task-list th:nth-child(2) { width: 24%; }
.task-list th:nth-child(3) { width: 12%; }
.task-list th:nth-child(4) { width: 17%; }
</style>
